"""
Language-dispatching entry point for code extraction.

extract_file()  — routes to the correct language extractor based on file extension.
extract_repo()  — walks all discovered files and calls extract_file() for each.
save_extraction() — persists units + call_sites to disk (language-agnostic).

Language-specific logic lives in:
  indexer/extractor_python.py
  indexer/extractor_java.py    (Phase 2)
  indexer/extractor_cpp.py     (Phase 3)
  indexer/extractor_json.py    (Phase 4)
"""

import os
import json

from indexer.languages import lang_for_file
from indexer.extractor_python import extract_file_python


def extract_file(
    file_path: str,
    repo_root: str,
) -> tuple[list[dict], list[dict], list[dict]]:
    """
    Parse a single source file and return (units, call_sites, imports).

    Dispatches to the correct language extractor based on file extension.
    Raises ValueError for unsupported extensions (discovery should have filtered them).
    """
    lang = lang_for_file(file_path)

    if lang == "python":
        return extract_file_python(file_path, repo_root)

    # Placeholders — extractors added in Phases 2-4
    elif lang == "java":
        from indexer.extractor_java import extract_file_java
        return extract_file_java(file_path, repo_root)

    elif lang == "cpp":
        from indexer.extractor_cpp import extract_file_cpp
        return extract_file_cpp(file_path, repo_root)

    elif lang == "json":
        from indexer.extractor_json import extract_file_json
        return extract_file_json(file_path, repo_root)

    else:
        raise ValueError(
            f"No extractor available for file: {file_path!r} (language: {lang!r})"
        )


def extract_repo(
    repo_path: str,
    file_checksums: dict[str, str] | None = None,
) -> tuple[list[dict], list[dict], dict]:
    """
    Extract all code units from repo_path.

    Returns (units, call_sites, import_maps). Units carry the *raw* (non
    file-prefixed) qualified_name — call resolve_duplicate_qualified_names()
    on the full/merged unit set afterwards to assign final, file-prefixed
    identities and reconcile declaration/definition collisions.

    import_maps: {rel_path -> list[import dicts]}
    """
    from indexer.discovery import discover_repo

    if file_checksums is None:
        file_checksums = discover_repo(repo_path)

    all_units: list[dict] = []
    all_call_sites: list[dict] = []
    import_maps: dict[str, list] = {}

    for rel_path in file_checksums:
        abs_path = os.path.join(repo_path, rel_path.replace("/", os.sep))
        if not os.path.exists(abs_path):
            continue
        try:
            units, call_sites, imports = extract_file(abs_path, repo_path)
            all_units.extend(units)
            all_call_sites.extend(call_sites)
            import_maps[rel_path] = imports
        except Exception as e:
            print(f"Warning: failed to extract {rel_path}: {e}")

    all_units.sort(key=lambda u: (u["file"], u["start_line"]))
    return all_units, all_call_sites, import_maps


# ---------------------------------------------------------------------------
# Cross-file identity resolution
#
# A single logical entity (e.g. a C++ method) can be *described* in more than
# one physical location — a declaration in a header and its definition in a
# .cpp file. Before this pass, both get the exact same qualified_name, and
# whichever is written to storage last silently overwrites the other.
#
# This pass:
#   1. Gives every unit a globally-unique qualified_name by prefixing it with
#      the unit's own file path (its "logical_name" is preserved separately
#      for search/resolution purposes).
#   2. Detects declaration/definition pairs (same logical_name, one unit is a
#      bare declaration, the other has a real body) and reconciles them:
#      the definition inherits the declaration's docstring and correct
#      parent_class, and a DECLARED_BY/DEFINED_BY link is recorded so the
#      graph can connect them explicitly instead of merging them into one.
#   3. Leaves genuine multi-definition collisions (e.g. two `static` helpers
#      in different files) untouched — those are resolved at call-resolution
#      time in graph_builder.py, not here, since collapsing them would
#      silently discard a real, independent implementation.
# ---------------------------------------------------------------------------

def _has_real_body(unit: dict) -> bool:
    body = (unit.get("body_text") or "").rstrip()
    return body.endswith("}")


def resolve_duplicate_qualified_names(
    units: list[dict],
    call_sites: list[dict] | None = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    """
    Mutates `units` (and `call_sites`, if given) in place: assigns
    file-prefixed qualified_name / fixes parent_class, reconciles
    declaration/definition pairs, and remaps each call site's "caller"
    field from its old bare qualified_name to the new file-prefixed one
    (call sites are recorded during extraction, before this pass runs, so
    without this remap every "caller" lookup downstream would silently
    fail against the now file-prefixed unit identities).

    Idempotent — units that already have a "logical_name" field (i.e. were
    processed by a previous run and reloaded from disk) are left as-is except
    for re-deriving links, so this is safe to call on a merged
    existing+new unit list during incremental updates. Call sites that were
    already remapped by a previous run are left untouched for the same reason
    (their "caller" no longer matches any old bare-name/file pair).

    Returns (units, call_sites, links) where links is a list of
    {"declaration_qn": ..., "definition_qn": ...} for every reconciled pair.
    """
    call_sites = call_sites if call_sites is not None else []

    # Step 1: assign logical_name / file-prefixed qualified_name (idempotent),
    # while recording old-bare-name+file -> new-qualified-name so call sites
    # (which still reference the old bare name) can be remapped too.
    # `newly_transformed` tracks exactly which units this call is seeing for
    # the first time — parent_class resolution below (Step 2) must only run
    # on those. An already-processed unit's parent_class is already a
    # file-prefixed qualified_name, not a bare logical name; re-resolving it
    # against the bare-logical-name-keyed candidate map would find nothing
    # and silently null out a previously-correct value on every subsequent
    # incremental call.
    caller_remap: dict[tuple[str, str], str] = {}
    newly_transformed: list[dict] = []
    for unit in units:
        if "logical_name" not in unit:
            old_qn = unit["qualified_name"]
            unit["logical_name"] = old_qn
            unit["qualified_name"] = f'{unit["file"]}::{old_qn}'
            caller_remap[(old_qn, unit["file"])] = unit["qualified_name"]
            newly_transformed.append(unit)

    for site in call_sites:
        key = (site.get("caller"), site.get("file"))
        if key in caller_remap:
            site["caller"] = caller_remap[key]

    # Step 2: index every (non-module) unit's logical_name -> candidate files,
    # so parent_class (a bare logical name) can be resolved to the exact
    # unit that actually defines it.
    logical_to_units: dict[str, list[dict]] = {}
    for unit in units:
        if unit["node_type"] == "module":
            continue
        logical_to_units.setdefault(unit["logical_name"], []).append(unit)

    def _resolve_parent(unit: dict) -> str | None:
        parent = unit.get("parent_class")
        if not parent:
            return None
        candidates = logical_to_units.get(parent)
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]["qualified_name"]
        same_file = [c for c in candidates if c["file"] == unit["file"]]
        pool = same_file if same_file else candidates
        return sorted(pool, key=lambda c: c["qualified_name"])[0]["qualified_name"]

    for unit in newly_transformed:
        unit["parent_class"] = _resolve_parent(unit)
        unit["parent_qualified_name"] = unit["parent_class"] or unit.get("module")

    # Step 3: reconcile declaration/definition collisions.
    links: list[dict] = []
    for logical_name, group in logical_to_units.items():
        if len(group) < 2:
            continue
        definitions = [u for u in group if _has_real_body(u)]
        declarations = [u for u in group if not _has_real_body(u)]
        if len(definitions) != 1 or not declarations:
            continue  # ambiguous (0 or 2+ real bodies) — leave for call-time tie-break

        primary = definitions[0]
        for decl in declarations:
            if not primary.get("docstring") and decl.get("docstring"):
                primary["docstring"] = decl["docstring"]
            if decl.get("parent_class"):
                primary["parent_class"] = decl["parent_class"]
                primary["parent_qualified_name"] = decl["parent_class"]
            merged_mods = list(primary.get("decorators") or [])
            for m in (decl.get("decorators") or []):
                if m not in merged_mods:
                    merged_mods.append(m)
            primary["decorators"] = merged_mods

            links.append({
                "declaration_qn": decl["qualified_name"],
                "definition_qn": primary["qualified_name"],
            })

    return units, call_sites, links


def _atomic_write(path: str, content: str):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)


def save_extraction(
    data_dir: str,
    units: list[dict],
    call_sites: list[dict],
    import_maps: dict,
):
    os.makedirs(data_dir, exist_ok=True)
    payload = {"units": units, "import_maps": import_maps}
    _atomic_write(
        os.path.join(data_dir, "code_units.json"),
        json.dumps(payload, indent=2),
    )
    _atomic_write(
        os.path.join(data_dir, "call_sites.json"),
        json.dumps(call_sites, indent=2),
    )
