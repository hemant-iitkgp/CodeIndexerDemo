import os
import re
import sqlite3
from collections import deque

from tree_sitter import Node

from indexer.languages import get_parser, file_to_module as _lang_file_to_module


def _get_parser():
    return get_parser("python")


# ---------------------------------------------------------------------------
# Connection helpers
# ---------------------------------------------------------------------------

def get_connection(graph_db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(graph_db_path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    return conn


def _create_schema(conn: sqlite3.Connection):
    # Table creation only here — CREATE TABLE IF NOT EXISTS is a no-op on a
    # pre-existing table, so any index referencing a column added after that
    # table was first created (e.g. logical_name) must NOT be in this same
    # batch: it would fail immediately on an old DB, before the backfill
    # below ever gets a chance to add the column.
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS nodes (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            qualified_name TEXT UNIQUE NOT NULL,
            logical_name   TEXT,
            node_type      TEXT NOT NULL,
            file_path      TEXT NOT NULL,
            start_line     INTEGER NOT NULL,
            end_line       INTEGER NOT NULL,
            module         TEXT NOT NULL,
            parent_class   TEXT,
            is_test        INTEGER NOT NULL DEFAULT 0,
            docstring      TEXT,
            has_dynamic_dispatch INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS edges (
            from_id   INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
            to_id     INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
            edge_type TEXT NOT NULL
        );
    """)
    conn.commit()

    # Backfill logical_name for DBs created before this column existed —
    # must happen before any index on it is created.
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(nodes)")}
    if "logical_name" not in cols:
        conn.execute("ALTER TABLE nodes ADD COLUMN logical_name TEXT")
        conn.commit()

    conn.executescript("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_node_name ON nodes(qualified_name);
        CREATE INDEX IF NOT EXISTS idx_node_logical ON nodes(logical_name);
        CREATE INDEX IF NOT EXISTS idx_from ON edges(from_id, edge_type);
        CREATE INDEX IF NOT EXISTS idx_to   ON edges(to_id,   edge_type);
    """)
    conn.commit()


def get_node_id(conn: sqlite3.Connection, qualified_name: str) -> int | None:
    row = conn.execute(
        "SELECT id FROM nodes WHERE qualified_name = ?", (qualified_name,)
    ).fetchone()
    return row["id"] if row else None


def insert_edge(conn: sqlite3.Connection, from_id: int, to_id: int, edge_type: str):
    conn.execute(
        "INSERT OR IGNORE INTO edges (from_id, to_id, edge_type) VALUES (?,?,?)",
        (from_id, to_id, edge_type),
    )


def delete_module_nodes(conn: sqlite3.Connection, module_name: str):
    conn.execute("DELETE FROM nodes WHERE module = ?", (module_name,))
    conn.commit()


def delete_file_nodes(conn: sqlite3.Connection, file_path: str):
    """
    Delete all nodes belonging to a specific file. Unlike delete_module_nodes,
    this is safe for C++ header/source pairs, which share one module string
    (module names are extension-stripped) but must never be deleted together
    just because one of them changed.
    """
    conn.execute("DELETE FROM nodes WHERE file_path = ?", (file_path,))
    conn.commit()


# ---------------------------------------------------------------------------
# Name resolution helpers
# ---------------------------------------------------------------------------

def _file_to_module(file_rel: str) -> str:
    # Delegates to the central registry. Phase 6 will pass language dynamically;
    # for now Python is the only indexed language so "python" is always correct.
    # index_manager.py imports this name, so the wrapper must remain.
    from indexer.languages import lang_for_file
    lang = lang_for_file(file_rel) or "python"
    return _lang_file_to_module(file_rel, lang)


def _build_name_map(imports: list[dict], current_module: str) -> dict[str, str]:
    name_map: dict[str, str] = {}
    for imp in imports:
        imp_type = imp.get("type")
        if imp_type is None:
            # Java / C++ / JSON format: {"module": "java.util", "name": "List"}
            mod = imp.get("module", "")
            name = imp.get("name", "")
            if name:
                name_map[name] = f"{mod}.{name}" if mod else name
            if mod:
                name_map[mod] = mod
        elif imp_type == "import":
            module_name = imp["module"]
            alias = imp.get("alias")
            if alias:
                name_map[alias] = module_name
            else:
                parts = module_name.split(".")
                name_map[parts[0]] = parts[0]
                name_map[module_name] = module_name
        elif imp_type == "from_import":
            module_name = imp["module"]
            for name_entry in imp.get("names", []):
                name = name_entry["name"]
                alias = name_entry.get("alias")
                key = alias if alias else name
                candidate_full = f"{module_name}.{name}"
                name_map[key] = candidate_full
                if not alias:
                    name_map[name] = candidate_full
    return name_map


def _is_real_unit(qualified_name: str, unit_by_name: dict[str, dict]) -> bool:
    unit = unit_by_name.get(qualified_name)
    if unit is None:
        return True  # not present in this call's unit set (unchanged, incremental) — assume fine
    body = (unit.get("body_text") or "").rstrip()
    return body.endswith("}")


def _resolve_logical(
    candidate: str,
    known_units: dict[str, int],
    known_by_logical: dict[str, list[tuple[str, int, str]]],
    unit_by_name: dict[str, dict],
    caller_file: str | None = None,
) -> str | None:
    """
    Resolve a bare/logical candidate name to a single, file-prefixed
    qualified_name. Since names are now file-prefixed and non-unique at the
    logical level (a declaration and its definition, or two file-scoped
    `static` symbols, can share a logical_name), this applies a tie-break:
      1. exact hit on the (already file-prefixed) qualified_name
      2. exactly one logical match
      3. prefer a match with a real body over a bare declaration
      4. prefer a match in the same file as the caller (handles `static`
         / file-scoped symbols correctly)
      5. otherwise, deterministic first (sorted by qualified_name)
    """
    if not candidate:
        return None
    if candidate in known_units:
        return candidate

    matches = known_by_logical.get(candidate)
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0][0]

    real = [m for m in matches if _is_real_unit(m[0], unit_by_name)]
    pool = real if real else matches
    if len(pool) == 1:
        return pool[0][0]

    if caller_file:
        same_file = [m for m in pool if m[2] == caller_file]
        if same_file:
            pool = same_file
            if len(pool) == 1:
                return pool[0][0]

    return sorted(pool, key=lambda m: m[0])[0][0]


def _resolve_name(
    name: str,
    current_module: str,
    import_map: dict[str, str],
    known_units: dict[str, int],
    known_by_logical: dict[str, list[tuple[str, int, str]]],
    unit_by_name: dict[str, dict],
    caller_file: str | None = None,
) -> str | None:
    if not name:
        return None

    resolved = _resolve_logical(name, known_units, known_by_logical, unit_by_name, caller_file)
    if resolved:
        return resolved

    # Try import map
    if name in import_map:
        resolved = _resolve_logical(import_map[name], known_units, known_by_logical, unit_by_name, caller_file)
        if resolved:
            return resolved

    # Try as dotted: first segment in import_map
    parts = name.split(".")
    if parts[0] in import_map:
        prefix = import_map[parts[0]]
        rest = ".".join(parts[1:])
        candidate = f"{prefix}.{rest}" if rest else prefix
        resolved = _resolve_logical(candidate, known_units, known_by_logical, unit_by_name, caller_file)
        if resolved:
            return resolved

    # Try current module prefix — Python/Java use "."; C++ uses "::"
    for sep in (".", "::"):
        candidate = f"{current_module}{sep}{name}"
        resolved = _resolve_logical(candidate, known_units, known_by_logical, unit_by_name, caller_file)
        if resolved:
            return resolved

    return None


def _resolve_call(
    callee_raw: str,
    call_type: str,
    caller_unit: dict,
    import_map: dict[str, str],
    known_units: dict[str, int],
    known_by_logical: dict[str, list[tuple[str, int, str]]],
    unit_by_name: dict[str, dict],
) -> str | None:
    # Dynamic dispatch detection
    if "getattr" in callee_raw or "eval" in callee_raw or "exec" in callee_raw:
        return None

    parent_class = caller_unit.get("parent_class")
    module = caller_unit.get("module", "")
    caller_file = caller_unit.get("file")

    def resolve(candidate: str) -> str | None:
        return _resolve_logical(candidate, known_units, known_by_logical, unit_by_name, caller_file)

    if call_type in ("attribute", "qualified"):
        parts = callee_raw.split(".")
        if not parts:
            return None
        obj = parts[0]
        method = ".".join(parts[1:])

        if obj in ("self", "cls") and parent_class and method:
            # parent_class is a file-prefixed qualified_name; recover its
            # logical name so the candidate matches known_by_logical's keys.
            parent_logical = unit_by_name.get(parent_class, {}).get("logical_name", parent_class)
            resolved = resolve(f"{parent_logical}.{method}")
            if resolved:
                return resolved

        # Try resolving object via import map
        resolved_obj = import_map.get(obj, obj)
        if method:
            resolved = resolve(f"{resolved_obj}.{method}")
            if resolved:
                return resolved

        # Try full dotted name directly
        resolved = resolve(callee_raw)
        if resolved:
            return resolved

        return _resolve_name(callee_raw, module, import_map, known_units, known_by_logical, unit_by_name, caller_file)

    elif call_type == "direct":
        # Implicit same-class call (e.g. C++/Java calling a sibling method
        # with no `this->`/receiver at all — reads exactly like a free
        # function call syntactically, but resolves within the caller's own
        # class first).
        if parent_class:
            parent_logical = unit_by_name.get(parent_class, {}).get("logical_name", parent_class)
            resolved = resolve(f"{parent_logical}.{callee_raw}")
            if resolved:
                return resolved
            resolved = resolve(f"{parent_logical}::{callee_raw}")
            if resolved:
                return resolved
        # Try in current module
        resolved = resolve(f"{module}.{callee_raw}")
        if resolved:
            return resolved
        resolved = resolve(f"{module}::{callee_raw}")
        if resolved:
            return resolved
        # Try via import map
        if callee_raw in import_map:
            resolved = resolve(import_map[callee_raw])
            if resolved:
                return resolved
        # Direct hit
        return resolve(callee_raw)

    return None


# ---------------------------------------------------------------------------
# Base class extraction
# ---------------------------------------------------------------------------

def _extract_base_classes(body_text: str) -> list[str]:
    """Extract base class names from a class definition."""
    parser = _get_parser()
    source = body_text.encode("utf-8")
    tree = parser.parse(source)

    bases = []
    for node in tree.root_node.children:
        if node.type == "class_definition":
            args_node = node.child_by_field_name("superclasses")
            if args_node is None:
                # Try argument_list child
                for child in node.children:
                    if child.type == "argument_list":
                        args_node = child
                        break
            if args_node:
                for arg in args_node.children:
                    if arg.type in ("identifier", "dotted_name", "attribute"):
                        name = source[arg.start_byte:arg.end_byte].decode("utf-8", errors="replace")
                        if name not in ("object", ",", "(", ")"):
                            bases.append(name)
            break
        elif node.type == "decorated_definition":
            for child in node.children:
                if child.type == "class_definition":
                    args_node = child.child_by_field_name("superclasses")
                    if args_node is None:
                        for sub in child.children:
                            if sub.type == "argument_list":
                                args_node = sub
                                break
                    if args_node:
                        for arg in args_node.children:
                            if arg.type in ("identifier", "dotted_name", "attribute"):
                                name = source[arg.start_byte:arg.end_byte].decode("utf-8", errors="replace")
                                if name not in ("object", ",", "(", ")"):
                                    bases.append(name)
                    break
    return bases


# ---------------------------------------------------------------------------
# Type annotation extraction
# ---------------------------------------------------------------------------

_BUILTIN_TYPES = {
    "str", "int", "float", "bool", "None", "Any", "bytes", "object",
    "list", "dict", "set", "tuple", "type", "classmethod", "staticmethod",
    "property", "T", "V", "K", "Self", "Optional", "Union", "List",
    "Dict", "Set", "Tuple", "Type", "Callable", "Iterator", "Iterable",
    "Generator", "AsyncGenerator", "AsyncIterator", "Awaitable",
    "NamedTuple", "TypedDict", "Final", "ClassVar", "Literal",
    "overload", "abstractmethod", "dataclass",
}


def _extract_names_from_annotation(text: str) -> list[str]:
    """Extract type names from annotation string, stripping generics."""
    # Strip brackets: List[X] -> X, Dict[K, V] -> K, V
    names = re.findall(r"[A-Za-z_][A-Za-z0-9_.]*", text)
    result = []
    for name in names:
        root = name.split(".")[0]
        if root not in _BUILTIN_TYPES and name not in _BUILTIN_TYPES:
            result.append(name)
    return result


def _extract_type_references(signature: str | None, body_text: str) -> dict[str, list[str]]:
    param_types = []
    returns = []

    if signature:
        # Split on -> to get params and return
        if "->" in signature:
            params_part, ret_part = signature.rsplit("->", 1)
            returns.extend(_extract_names_from_annotation(ret_part))
        else:
            params_part = signature

        # Extract annotations from params: (self, x: TypeA, y: TypeB)
        for match in re.finditer(r":\s*([A-Za-z_][A-Za-z0-9_\[\], .]*?)(?=[,)])", params_part):
            param_types.extend(_extract_names_from_annotation(match.group(1)))

    return {"returns": returns, "param_types": param_types}


# ---------------------------------------------------------------------------
# RAISES extraction
# ---------------------------------------------------------------------------

def _extract_raises(body_text: str) -> list[str]:
    parser = _get_parser()
    source = body_text.encode("utf-8")
    tree = parser.parse(source)
    raises = []

    def walk(node):
        if node.type == "raise_statement":
            for child in node.children:
                if child.type == "call":
                    func_child = child.child_by_field_name("function")
                    if func_child:
                        raises.append(
                            source[func_child.start_byte:func_child.end_byte].decode("utf-8", errors="replace")
                        )
                elif child.type in ("identifier", "attribute"):
                    raises.append(
                        source[child.start_byte:child.end_byte].decode("utf-8", errors="replace")
                    )
        for c in node.children:
            walk(c)

    walk(tree.root_node)
    return raises


# ---------------------------------------------------------------------------
# OVERRIDES helper
# ---------------------------------------------------------------------------

def _build_ancestor_map(conn: sqlite3.Connection) -> dict[int, list[int]]:
    """class_id → [parent ids, grandparent ids, ...]  via BFS over INHERITS/IMPLEMENTS edges."""
    all_class_ids = [
        row["id"] for row in conn.execute(
            "SELECT id FROM nodes WHERE node_type IN "
            "('class','abstract_class','nested_class','interface','enum')"
        )
    ]
    ancestor_map: dict[int, list[int]] = {}
    for class_id in all_class_ids:
        visited: list[int] = []
        queue: deque[int] = deque([class_id])
        seen = {class_id}
        while queue:
            current = queue.popleft()
            parents = [
                row["to_id"] for row in conn.execute(
                    "SELECT to_id FROM edges WHERE from_id=? "
                    "AND edge_type IN ('INHERITS','IMPLEMENTS')",
                    (current,)
                )
            ]
            for p in parents:
                if p not in seen:
                    seen.add(p)
                    visited.append(p)
                    queue.append(p)
        ancestor_map[class_id] = visited
    return ancestor_map


# ---------------------------------------------------------------------------
# Main build_graph function
# ---------------------------------------------------------------------------

def build_graph(
    data_dir: str,
    units: list[dict],
    call_sites: list[dict],
    import_maps: dict,
    repo_root: str,
    links: list[dict] | None = None,
) -> str:
    os.makedirs(data_dir, exist_ok=True)
    graph_db_path = os.path.join(data_dir, "graph.db")

    conn = get_connection(graph_db_path)
    _create_schema(conn)

    # ---- Step 1: Insert all nodes ----------------------------------------
    for unit in units:
        conn.execute("""
            INSERT OR REPLACE INTO nodes
            (qualified_name, logical_name, node_type, file_path, start_line, end_line, module,
             parent_class, is_test, docstring, has_dynamic_dispatch)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """, (
            unit["qualified_name"],
            unit.get("logical_name", unit["qualified_name"]),
            unit["node_type"],
            unit["file"],
            unit["start_line"],
            unit["end_line"],
            unit["module"],
            unit.get("parent_class"),
            1 if unit.get("is_test") else 0,
            unit.get("docstring"),
            0,
        ))
    conn.commit()

    known_units: dict[str, int] = {}
    for row in conn.execute("SELECT qualified_name, id FROM nodes"):
        known_units[row["qualified_name"]] = row["id"]

    # Bare/logical name -> [(qualified_name, id, file), ...] — lets resolution
    # sites look things up without already knowing which file the target
    # lives in, then apply a tie-break (real body > declaration stub > same
    # file as caller > deterministic first) when more than one match exists.
    known_by_logical: dict[str, list[tuple[str, int, str]]] = {}
    for row in conn.execute("SELECT qualified_name, id, logical_name, file_path FROM nodes"):
        logical = row["logical_name"] or row["qualified_name"]
        known_by_logical.setdefault(logical, []).append(
            (row["qualified_name"], row["id"], row["file_path"])
        )

    unit_by_name: dict[str, dict] = {u["qualified_name"]: u for u in units}

    # ---- Step 1.5: DECLARED_BY / DEFINED_BY edges -------------------------
    # Links a declaration (e.g. a C++ header prototype) to its real
    # definition (e.g. the .cpp implementation) — recorded by the extractor's
    # reconciliation pass. Both nodes stay independently addressable; this
    # just makes the relationship explicit in the graph instead of merging
    # or silently overwriting one with the other.
    for link in (links or []):
        decl_id = known_units.get(link["declaration_qn"])
        defn_id = known_units.get(link["definition_qn"])
        if decl_id is not None and defn_id is not None and decl_id != defn_id:
            insert_edge(conn, decl_id, defn_id, "DEFINED_BY")
    conn.commit()

    # ---- Step 2: CONTAINS edges ------------------------------------------
    for unit in units:
        if unit["node_type"] == "module":
            continue
        uqn = unit["qualified_name"]
        uid = known_units.get(uqn)
        if uid is None:
            continue
        parent_class = unit.get("parent_class")
        if parent_class and parent_class in known_units:
            insert_edge(conn, known_units[parent_class], uid, "CONTAINS")
        else:
            resolved_module = _resolve_logical(
                unit["module"], known_units, known_by_logical, unit_by_name, caller_file=unit["file"]
            )
            if resolved_module:
                insert_edge(conn, known_units[resolved_module], uid, "CONTAINS")
    conn.commit()

    # ---- Step 3: IMPORTS edges -------------------------------------------
    for file_rel, imports in import_maps.items():
        module_name = _file_to_module(file_rel)
        resolved_from = _resolve_logical(
            module_name, known_units, known_by_logical, unit_by_name, caller_file=file_rel
        )
        if resolved_from is None:
            continue
        from_id = known_units[resolved_from]
        for imp in imports:
            if imp.get("type") is None:
                # Java / C++ format: {"module": "java.util", "name": "List", "file": ...}
                target_module = imp.get("module", "")
                target_name = imp.get("name", "")
                resolved_mod = _resolve_logical(target_module, known_units, known_by_logical, unit_by_name)
                if resolved_mod:
                    insert_edge(conn, from_id, known_units[resolved_mod], "IMPORTS")
                if target_name:
                    full = f"{target_module}.{target_name}" if target_module else target_name
                    resolved_full = _resolve_logical(full, known_units, known_by_logical, unit_by_name)
                    if resolved_full:
                        insert_edge(conn, from_id, known_units[resolved_full], "IMPORTS")
            else:
                # Python format: {"type": "import"/"from_import", "module": ..., "names": [...]}
                target_module = imp.get("module", "")
                resolved_mod = _resolve_logical(target_module, known_units, known_by_logical, unit_by_name)
                if resolved_mod:
                    insert_edge(conn, from_id, known_units[resolved_mod], "IMPORTS")
                if imp.get("names"):
                    for name_entry in imp["names"]:
                        candidate = f"{target_module}.{name_entry['name']}"
                        resolved_cand = _resolve_logical(candidate, known_units, known_by_logical, unit_by_name)
                        if resolved_cand:
                            insert_edge(conn, from_id, known_units[resolved_cand], "IMPORTS")
    conn.commit()

    # Node-type sets shared across steps
    _CLASS_TYPES = frozenset({
        "class", "abstract_class", "nested_class",  # Python / Java / C++
        "interface", "enum",                         # Java
    })

    # ---- Step 4: INHERITS / IMPLEMENTS edges --------------------------------
    for unit in units:
        lang = unit.get("language", "python")
        if lang == "json":
            continue
        if unit["node_type"] not in _CLASS_TYPES:
            continue
        base_names = unit.get("base_classes") or []
        if not base_names:
            continue
        file_imports = import_maps.get(unit["file"], [])
        import_map = _build_name_map(file_imports, unit["module"])
        uid = known_units.get(unit["qualified_name"])
        if uid is None:
            continue
        for base_name in base_names:
            resolved = _resolve_name(
                base_name, unit["module"], import_map, known_units,
                known_by_logical, unit_by_name, caller_file=unit["file"],
            )
            if resolved and resolved in known_units:
                base_unit = unit_by_name.get(resolved)
                # Java: if the base is an interface node, use IMPLEMENTS edge
                if lang == "java" and base_unit and base_unit.get("node_type") == "interface":
                    edge_type = "IMPLEMENTS"
                else:
                    edge_type = "INHERITS"
                insert_edge(conn, uid, known_units[resolved], edge_type)
    conn.commit()

    # ---- Step 5: CALLS and INSTANTIATES edges ----------------------------
    for site in call_sites:
        caller_qn = site["caller"]
        if caller_qn not in known_units:
            continue
        from_id = known_units[caller_qn]
        caller_unit = unit_by_name.get(caller_qn)
        if caller_unit is None:
            continue
        lang = caller_unit.get("language", "python")
        if lang == "json":
            continue

        file_imports = import_maps.get(site["file"], [])
        import_map = _build_name_map(file_imports, caller_unit.get("module", ""))

        # Java / C++ sites use "callee"; Python sites use "callee_raw" + "call_type"
        callee_raw = site.get("callee_raw") or site.get("callee", "")
        call_type = site.get("call_type")
        if call_type is None:
            # Infer call type for Java/C++
            call_type = "attribute" if ("." in callee_raw or "::" in callee_raw) else "direct"

        resolved = _resolve_call(
            callee_raw=callee_raw,
            call_type=call_type,
            caller_unit=caller_unit,
            import_map=import_map,
            known_units=known_units,
            known_by_logical=known_by_logical,
            unit_by_name=unit_by_name,
        )

        if resolved is None:
            conn.execute(
                "UPDATE nodes SET has_dynamic_dispatch = 1 WHERE qualified_name = ?",
                (caller_qn,)
            )
            continue

        if resolved not in known_units:
            continue

        to_id = known_units[resolved]
        if from_id == to_id:
            continue  # skip self-edges

        target_unit = unit_by_name.get(resolved)
        if target_unit and target_unit["node_type"] in _CLASS_TYPES:
            insert_edge(conn, from_id, to_id, "INSTANTIATES")
        else:
            insert_edge(conn, from_id, to_id, "CALLS")
    conn.commit()

    # ---- Step 6: DECORATED_BY edges --------------------------------------
    SKIP_DECORATORS = {
        "staticmethod", "classmethod", "property", "abstractmethod",
        "property.setter", "property.deleter", "overload",
        "dataclass", "dataclass_transform",
    }
    for unit in units:
        if unit.get("language") == "json":
            continue
        if not unit.get("decorators"):
            continue
        uid = known_units.get(unit["qualified_name"])
        if uid is None:
            continue
        file_imports = import_maps.get(unit["file"], [])
        import_map = _build_name_map(file_imports, unit["module"])
        for dec_name in unit["decorators"]:
            if dec_name in SKIP_DECORATORS:
                continue
            resolved = _resolve_name(
                dec_name, unit["module"], import_map, known_units,
                known_by_logical, unit_by_name, caller_file=unit["file"],
            )
            if resolved and resolved in known_units:
                to_id = known_units[resolved]
                if uid != to_id:
                    insert_edge(conn, uid, to_id, "DECORATED_BY")
    conn.commit()

    # ---- Step 7: RAISES edges (Python only) ------------------------------
    _CLASS_LIKE = frozenset({"module", "class", "abstract_class", "nested_class", "interface", "enum"})
    for unit in units:
        if unit.get("language", "python") != "python":
            continue
        if unit["node_type"] in _CLASS_LIKE:
            continue
        if not unit.get("body_text"):
            continue
        uid = known_units.get(unit["qualified_name"])
        if uid is None:
            continue
        file_imports = import_maps.get(unit["file"], [])
        import_map = _build_name_map(file_imports, unit["module"])
        for exc_name in _extract_raises(unit["body_text"]):
            resolved = _resolve_name(
                exc_name, unit["module"], import_map, known_units,
                known_by_logical, unit_by_name, caller_file=unit["file"],
            )
            if resolved and resolved in known_units:
                to_id = known_units[resolved]
                if uid != to_id:
                    insert_edge(conn, uid, to_id, "RAISES")
    conn.commit()

    # ---- Step 8: USES_TYPE, RETURNS, PARAMETER_TYPE edges (Python only) --
    # _extract_type_references uses Python "->" annotation format; skip other languages
    for unit in units:
        if unit.get("language", "python") != "python":
            continue
        if unit["node_type"] in _CLASS_LIKE:
            continue
        uid = known_units.get(unit["qualified_name"])
        if uid is None:
            continue
        file_imports = import_maps.get(unit["file"], [])
        import_map = _build_name_map(file_imports, unit["module"])
        refs = _extract_type_references(unit.get("signature"), unit.get("body_text", ""))

        for type_name in refs.get("param_types", []):
            resolved = _resolve_name(
                type_name, unit["module"], import_map, known_units,
                known_by_logical, unit_by_name, caller_file=unit["file"],
            )
            if resolved and resolved in known_units and known_units[resolved] != uid:
                insert_edge(conn, uid, known_units[resolved], "PARAMETER_TYPE")

        for type_name in refs.get("returns", []):
            resolved = _resolve_name(
                type_name, unit["module"], import_map, known_units,
                known_by_logical, unit_by_name, caller_file=unit["file"],
            )
            if resolved and resolved in known_units and known_units[resolved] != uid:
                insert_edge(conn, uid, known_units[resolved], "RETURNS")
    conn.commit()

    # ---- Step 9: OVERRIDES edges (requires INHERITS to be committed) -----
    ancestor_map = _build_ancestor_map(conn)

    METHOD_TYPES = {
        "method", "static_method", "class_method", "constructor", "destructor",
        "property", "abstract_method", "async_method", "operator_overload",
        "generator",
    }
    for unit in units:
        if unit["node_type"] not in METHOD_TYPES:
            continue
        if not unit.get("parent_class"):
            continue
        class_id = known_units.get(unit["parent_class"])
        if class_id is None:
            continue
        method_id = known_units.get(unit["qualified_name"])
        if method_id is None:
            continue
        method_name = unit["name"]

        for ancestor_id in ancestor_map.get(class_id, []):
            row = conn.execute(
                """SELECT n.qualified_name FROM edges e
                   JOIN nodes n ON e.to_id = n.id
                   WHERE e.from_id = ? AND e.edge_type = 'CONTAINS'
                   AND (n.qualified_name LIKE ? OR n.qualified_name LIKE ?)""",
                (ancestor_id, f"%.{method_name}", f"%::{method_name}")
            ).fetchone()
            if row:
                ancestor_method_id = known_units.get(row["qualified_name"])
                if ancestor_method_id and ancestor_method_id != method_id:
                    insert_edge(conn, method_id, ancestor_method_id, "OVERRIDES")
                    break  # only nearest ancestor

    conn.commit()

    # ---- Step 10: SCHEMA_OF edges (JSON type name → class in any language) ----
    # When a json_object unit's name (e.g. "CacheEntry") matches a class name
    # in Python/Java/C++, we know the JSON schema defines the contract for that class.
    _SCHEMA_MATCH_TYPES = frozenset({"json_object", "module"})
    _CODE_CLASS_TYPES   = frozenset({"class", "abstract_class", "nested_class", "interface", "enum"})

    # Index all code-language class units by their simple name
    classes_by_name: dict[str, list[dict]] = {}
    for unit in units:
        if unit.get("language") == "json":
            continue
        if unit["node_type"] not in _CODE_CLASS_TYPES:
            continue
        classes_by_name.setdefault(unit["name"], []).append(unit)

    # For every JSON object/key unit whose name is title-cased (likely a type),
    # link it to every class with the same name in any other language.
    for unit in units:
        if unit.get("language") != "json":
            continue
        if unit["node_type"] not in _SCHEMA_MATCH_TYPES:
            continue
        name = unit["name"]
        if not name or not name[0].isupper():
            continue  # skip lowercase JSON keys (config values, not type names)
        if name not in classes_by_name:
            continue
        json_id = known_units.get(unit["qualified_name"])
        if json_id is None:
            continue
        for cls_unit in classes_by_name[name]:
            cls_id = known_units.get(cls_unit["qualified_name"])
            if cls_id and cls_id != json_id:
                insert_edge(conn, json_id, cls_id, "SCHEMA_OF")

    conn.commit()

    # ---- Step 11: MIRRORS edges (same class name across different languages) ---
    # Collects all class-like units by name; for any name that appears in 2+
    # different languages, links every pair with a bidirectional MIRRORS edge.
    all_classes_by_name: dict[str, list[dict]] = {}
    for unit in units:
        if unit["node_type"] not in _CODE_CLASS_TYPES:
            continue
        all_classes_by_name.setdefault(unit["name"], []).append(unit)

    for name, same_name_units in all_classes_by_name.items():
        if len(same_name_units) < 2:
            continue
        if not name or not name[0].isupper():
            continue  # skip generic lowercase names
        langs = {u.get("language") for u in same_name_units}
        if len(langs) < 2:
            continue  # same language duplicates (e.g. header + source) — not MIRRORS
        for i, u1 in enumerate(same_name_units):
            for u2 in same_name_units[i + 1:]:
                if u1.get("language") == u2.get("language"):
                    continue  # same language, skip
                id1 = known_units.get(u1["qualified_name"])
                id2 = known_units.get(u2["qualified_name"])
                if id1 and id2:
                    insert_edge(conn, id1, id2, "MIRRORS")
                    insert_edge(conn, id2, id1, "MIRRORS")

    conn.commit()
    conn.close()

    return graph_db_path
