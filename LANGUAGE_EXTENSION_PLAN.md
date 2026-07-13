# Language Extension Plan

Extend code-indexer to support **Java**, **C++**, **Python** (already done), and **JSON**
so that any repo containing files in those languages can be indexed and queried via
`search_code` / `get_chunk` / `get_index_status`.

---

## Phases

| Phase | Scope | Languages touched |
|-------|-------|-------------------|
| 1 | Architectural groundwork | all |
| 2 | Java extractor | Java |
| 3 | C++ extractor | C++ |
| 4 | JSON extractor | JSON |
| 5 | Graph & chunker language-awareness | all |
| 6 | Wiring & integration | all |

---

## Phase 1 — Architectural groundwork

These changes are prerequisites for every new language. Do them first so later phases
have a clean base to build on.

### 1.1 New file: `indexer/languages.py`

Central registry. Every stage imports from here instead of duplicating logic.

```
EXTENSION_TO_LANG = {
    ".py":   "python",
    ".java": "java",
    ".cpp":  "cpp",  ".cc": "cpp",  ".cxx": "cpp",
    ".h":    "cpp",  ".hpp": "cpp", ".hxx": "cpp",
    ".json": "json",
}

def lang_for_file(path: str) -> str | None
    """Return language string for a file path, or None if unsupported."""

def get_parser(lang: str) -> tree_sitter.Parser
    """Lazily initialise and return the tree-sitter Parser for the given language."""
    # Backed by a module-level dict so each parser is created only once.

def file_to_module(file_rel: str, lang: str, package_hint: str | None = None) -> str
    """
    Derive the canonical module/namespace identifier for a file.

    python  : src/utils/helpers.py       -> src.utils.helpers
    java    : com/example/util/Foo.java  -> com.example.util.Foo
              (uses package_hint from AST when available)
    cpp     : src/utils/helpers.cpp      -> src::utils::helpers
    json    : config/settings.json       -> config.settings
    """
```

All three existing `_get_parser()` copies in `extractor.py`, `graph_builder.py`,
and `chunker.py` are deleted and replaced with `get_parser(lang)` from here.
The existing `_file_to_module()` in `graph_builder.py` is deleted and replaced
with `file_to_module()` from here.

### 1.2 Add `language` and `base_classes` fields to the unit dict

Every unit produced by any extractor must carry two new fields:

```python
{
    ...existing fields...,
    "language":    "python" | "java" | "cpp" | "json",
    "base_classes": ["BaseA", "InterfaceB"],   # empty list if none
}
```

`language` lets downstream stages branch without re-examining the file extension.
`base_classes` moves base-class detection into the extractor layer so
`graph_builder` no longer needs to re-parse body text with a language-specific parser.

### 1.3 Update `discovery.py`

```python
SOURCE_EXTENSIONS = {
    ".py",
    ".java",
    ".cpp", ".cc", ".cxx",
    ".h", ".hpp", ".hxx",
    ".json",
}
```

Add language-specific skip patterns:

```python
SKIP_FILE_PATTERNS = [
    # existing Python patterns ...

    # Java generated
    "*_pb2.java",
    "*/generated/*.java",
    "*/gen/*.java",

    # C++ build artifacts
    "*/CMakeFiles/*",

    # JSON noise
    "package-lock.json",
    "yarn.lock",              # not JSON but close enough to guard
    "*/.next/build-manifest.json",
]
```

### 1.4 Refactor `extractor.py` into a dispatcher

Current `extract_file()` becomes a thin router:

```python
def extract_file(file_path, repo_root):
    lang = lang_for_file(file_path)
    if lang == "python":
        return extract_file_python(file_path, repo_root)
    elif lang == "java":
        return extract_file_java(file_path, repo_root)
    elif lang == "cpp":
        return extract_file_cpp(file_path, repo_root)
    elif lang == "json":
        return extract_file_json(file_path, repo_root)
    else:
        raise ValueError(f"Unsupported language for {file_path}")
```

Move existing Python extraction logic into `indexer/extractor_python.py` (verbatim,
just update `_get_parser()` → `get_parser("python")`).
Create `indexer/extractor_java.py`, `indexer/extractor_cpp.py`,
`indexer/extractor_json.py` in later phases.

---

## Phase 2 — Java extractor (`indexer/extractor_java.py`)

### New pip dependency
```
tree-sitter-java
```
Add to `requirements.txt`.

### Module naming
Read the `package_declaration` node from the AST (e.g. `com.example.util`),
then append the class name declared in the file → `com.example.util.Foo`.
Pass as `package_hint` to `file_to_module()`.
Fall back to path-based naming if no package declaration is found.

### AST node types to extract

| tree-sitter node | unit `node_type` | notes |
|-----------------|-----------------|-------|
| `class_declaration` | `java_class` | |
| `interface_declaration` | `java_interface` | treat like abstract class |
| `enum_declaration` | `java_enum` | |
| `method_declaration` | `java_method` | |
| `constructor_declaration` | `java_constructor` | |
| `field_declaration` (class-level) | `java_field` | optional; useful for schema |

### Qualified names
`com.example.util.Foo.myMethod` — package + class + member, dot-separated.

### Docstrings
Javadoc comment (`/** ... */`) immediately preceding the declaration node.
tree-sitter keeps comments in the CST; scan previous siblings for
`block_comment` nodes starting with `/**`.

### Imports
`import_declaration` nodes → `{"type": "import", "module": "com.example.Foo", "alias": None}`
Keep the same dict format as Python imports so `graph_builder` can reuse
`_build_name_map()` without changes.

### Call sites
`method_invocation` nodes → same call_sites dict format:
`{"caller": qn, "callee_raw": "obj.method", "call_type": "attribute", ...}`

### Base classes
- `superclass` field on `class_declaration` → one entry in `base_classes`
- `super_interfaces` field on `class_declaration` → additional entries
- Record which are interfaces vs parent class (field `"is_interface_impl": True`)
  so Phase 5 can emit `IMPLEMENTS` vs `INHERITS` edges correctly.

### Test files
File in `src/test/`, `src/test/java/`, or filename ends with `Test.java` or `Tests.java`.

---

## Phase 3 — C++ extractor (`indexer/extractor_cpp.py`)

### New pip dependency
```
tree-sitter-cpp
```
Add to `requirements.txt`.

### Header / source pairing strategy

C++ splits declaration (`.h`/`.hpp`) from implementation (`.cpp`).
**Decision: index them as separate modules, not merged.**

Rationale: merging requires cross-file coordination during extraction, which breaks
the current single-file `extract_file()` interface. Separate indexing is simpler,
correct, and retrieval still works — callers get both the header and implementation
as results. A `DECLARES` edge (see Phase 5) links them.

Module naming for headers and their paired source:
```
src/utils/helpers.h   → src::utils::helpers   (declaration module)
src/utils/helpers.cpp → src::utils::helpers   (same name — same logical unit)
```
Same module name means both files' nodes share a namespace in the graph.
When a `.cpp` is extracted and a same-base `.h` exists, mark the `.cpp` units
with `"has_declaration": True` so Phase 5 can add `DECLARES` edges.

### AST node types to extract

| tree-sitter node | unit `node_type` | notes |
|-----------------|-----------------|-------|
| `function_definition` | `cpp_function` | top-level |
| `class_specifier` | `cpp_class` | |
| `struct_specifier` | `cpp_struct` | treated like a class |
| `function_definition` inside class | `cpp_method` | check parent node type |
| `namespace_definition` | `cpp_namespace` | optional; useful for containment |
| `template_declaration` wrapping any of the above | prepend `template_` to node_type | e.g. `template_cpp_class` |

### Qualified names
Use `::` separator: `MyNamespace::MyClass::myMethod`.
Walk ancestor nodes to build the full prefix.

### Docstrings
`/** ... */` or consecutive `//` line comments immediately before the declaration.

### Imports
`preproc_include` nodes → `{"type": "include", "path": "utils/helpers.h"}`.
Use `"type": "include"` (new value) so graph_builder can distinguish from Python/Java imports.

### Call sites
`call_expression` nodes → same call_sites dict format.
**Note**: C++ call resolution is hard (overloading, ADL, templates).
Accept a low resolution rate — unresolved calls mark `has_dynamic_dispatch = True`
on the caller, which is already how Python handles unresolvable calls.

### Base classes
`base_class_clause` on `class_specifier` or `struct_specifier`.
Each child that is a type name → entry in `base_classes`.
All are `INHERITS` in the graph (C++ has no `implements` concept).

### Test files
Filename starts with `test_` or ends with `_test` (before extension),
or lives under `test/`, `tests/`, `googletest/`.

---

## Phase 4 — JSON extractor (`indexer/extractor_json.py`)

**No new pip dependency.** Use Python's built-in `json` module.

### Strategy: document model, no graph edges

JSON is data, not code. The extraction is minimal:
- One `json_document` unit per file covering the whole file.
- Optionally, one `json_field` unit per top-level key (useful for large config files).
- No call_sites. No imports. No inheritance.

### Module naming
Path-based: `config/database.json` → `config.database`.

### Unit structure

```python
# File-level unit (always emitted)
{
    "qualified_name": "config.database",
    "node_type":      "json_document",
    "name":           "database",
    "file":           "config/database.json",
    "start_line":     1,
    "end_line":       <total lines>,
    "module":         "config.database",
    "parent_class":   None,
    "parent_qualified_name": None,
    "signature":      None,
    "docstring":      None,       # or schema "description" if present
    "body_text":      <full raw JSON text>,
    "decorators":     [],
    "is_test":        False,
    "is_async":       False,
    "has_dynamic_dispatch": False,
    "language":       "json",
    "base_classes":   [],
}

# Per-key units (emitted for top-level keys when file > TOKEN_LIMIT tokens)
{
    "qualified_name": "config.database.host",
    "node_type":      "json_field",
    "name":           "host",
    "body_text":      '"host": "localhost"',
    ...
}
```

### Docstring heuristic
If the JSON file has a top-level `"description"` or `"$comment"` key, use its value
as the `docstring` for the `json_document` unit.

---

## Phase 5 — Graph & chunker language-awareness

### 5.1 `graph_builder.py` changes

**`_file_to_module()`** — delete. Replace all call sites with `file_to_module()` from `languages.py`.

**`_extract_base_classes()`** — delete. Read `unit["base_classes"]` instead.
The graph build step becomes:
```python
for unit in units:
    if unit["node_type"] in class_types:
        for base_name in unit["base_classes"]:
            # resolve and insert edge
            is_impl = unit.get("base_class_meta", {}).get(base_name, {}).get("is_interface")
            edge_type = "IMPLEMENTS" if is_impl else "INHERITS"
            insert_edge(conn, uid, known_units[resolved], edge_type)
```

**New `IMPLEMENTS` edge** — Java only. Inserted when `is_interface_impl=True` on a base class entry.

**New `THROWS` edge** — Java only. Read from unit field `"declared_throws": ["IOException"]` populated by the Java extractor.

**New `DECLARES` edge** — C++ only. After all units are inserted, for each `.cpp` unit
that has `has_declaration=True`, find the same `qualified_name` in a `.h`/`.hpp` unit
and add a `DECLARES` edge (header → implementation).

**`_extract_raises()`** — gate with `if unit.get("language") == "python"`.

**`_resolve_call()`** — gate `self`/`cls` logic with `if unit.get("language") == "python"`.
For Java, add `this` equivalent. For C++/JSON, skip.

**`_extract_type_references()`** — gate with `if unit.get("language") in ("python", "java")`.
C++ signatures have a different format; skip for now.

**JSON units** — skip all edge steps (CALLS, INHERITS, IMPORTS, RAISES, etc.).
JSON units get inserted as nodes but receive no edges. Only CONTAINS applies
(json_document → json_field).

### 5.2 `chunker.py` changes

**`_get_statement_boundaries()`**
Accept a `language` parameter. Use `get_parser(language)` from `languages.py`.
For each language, the block node type differs:
- Python: `block` / `module`
- Java: `block`
- C++: `compound_statement`
- JSON: not applicable — return empty list (force line-based splitting)

**`_replace_long_strings()`**
- Python: existing triple-quote logic
- Java / C++: replace `"..."` string literals over threshold with `"<string_literal>"`
- JSON: skip (the whole body_text is JSON, compressing strings inside it defeats the purpose)

**`_group_properties()`**
Gate with `if language == "python"`. Skip for all other languages.

**`_build_class_header()`**
Currently finds header boundary by scanning for `def `, `async def`, `class `, `@`.
Needs language-aware boundary detection:
- Python: existing logic
- Java: scan for `public`/`private`/`protected`/`static`/`@` at the start of lines
- C++: scan for `public:`/`private:`/`protected:` section markers and type keywords

**`_assemble_class_skeleton()`**
The method stub line format is language-specific:
- Python: `    def myMethod(self, x: int) -> None: ...`
- Java:   `    public void myMethod(int x) { ... }`
- C++:    `    ReturnType myMethod(ArgType arg);`
- JSON:   not applicable

Pass `language` into this function and branch on it.

---

## Phase 6 — Wiring & integration

### 6.1 `index_manager.py`

`_file_to_module()` is called in the incremental update path (to identify which graph nodes
belong to a changed file). Replace with `file_to_module()` from `languages.py`.

Ensure `delete_module_nodes()` in `graph_builder.py` is called with the same module
name that the extractor produced — this is guaranteed if both use `file_to_module()`
from the same central function.

### 6.2 `requirements.txt`

```
tree-sitter==0.24.0
tree-sitter-python==0.23.6
tree-sitter-java>=0.21.0        # new
tree-sitter-cpp>=0.22.0         # new
tree-sitter-json>=0.21.0        # new (optional — only if used for boundary detection)
sentence-transformers>=2.7.0
chromadb>=0.5.0
mcp>=1.0.0
```

### 6.3 `eval/demo.py`

No changes needed. The demo CLI calls `search_code` / `get_chunk` which are already
language-agnostic.

### 6.4 `eval/run_eval.py` and `eval/prepare_repos.py`

No structural changes. The `--language` filter in `run_eval.py` already filters by
`instance["language"]` field from ContextBench. To evaluate Java repos, pass
`--language java`.

---

## File map — what changes where

```
indexer/
  languages.py              NEW   central registry, parsers, file_to_module
  extractor.py              MOD   becomes a thin dispatcher + imports sub-extractors
  extractor_python.py       NEW   existing Python logic moved here verbatim
  extractor_java.py         NEW   Java AST extraction
  extractor_cpp.py          NEW   C++ AST extraction
  extractor_json.py         NEW   JSON extraction (no AST, uses json.load)
  graph_builder.py          MOD   remove _file_to_module, _extract_base_classes,
                                  add IMPLEMENTS/THROWS/DECLARES edges,
                                  gate Python-specific logic by language field
  chunker.py                MOD   language param in boundary/assembly functions,
                                  gate property grouping to Python
  discovery.py              MOD   add extensions + skip patterns
  index_manager.py          MOD   use file_to_module from languages.py
requirements.txt            MOD   add tree-sitter-java, tree-sitter-cpp
```

---

## New edge types summary

| Edge | Direction | Languages | Meaning |
|------|-----------|-----------|---------|
| `IMPLEMENTS` | class → interface | Java | class implements interface |
| `THROWS` | method → exception class | Java | declared checked exception |
| `DECLARES` | header unit → source unit | C++ | .h declaration of .cpp definition |

Existing edges that work unchanged: `CONTAINS`, `CALLS`, `INHERITS`, `IMPORTS`,
`OVERRIDES`, `DECORATED_BY`, `RAISES`, `PARAMETER_TYPE`, `RETURNS`,
`PART_OF`, `NEXT`, `PREV`.

---

## Implementation order

```
Phase 1  (languages.py + discovery + extractor dispatcher + Python extractor move)
    → unblocks all later phases; no behaviour change for Python repos

Phase 2  (Java extractor)
    → can be tested independently on any Java repo

Phase 3  (C++ extractor)
    → can be tested independently on any C++ repo

Phase 4  (JSON extractor)
    → quickest phase; can be done in parallel with Phase 3

Phase 5  (graph_builder + chunker language-awareness)
    → depends on Phases 2-4 because it uses the language field on units

Phase 6  (wiring, requirements, integration test)
    → final integration; run demo.py against a Java or C++ repo to validate
```

Phases 3 and 4 can be worked in parallel since they are independent files.

---

## Known risks

**C++ call resolution accuracy is low.**
C++ has overloading, ADL, templates, and macros. Expect most C++ call sites to
remain unresolved (`has_dynamic_dispatch = True`). The graph will have CONTAINS and
INHERITS edges but sparse CALLS edges. Retrieval still works via embedding similarity —
the graph edges just add less structural signal for C++.

**C++ header/source duplication in retrieval.**
With the separate-file strategy, `search_code` may return both a `.h` declaration
and a `.cpp` implementation for the same function. The deduplication in
`RetrievalEngine.search_code()` currently deduplicates by `parent_qn` (best score
per parent). If both have the same `qualified_name`, only the higher-scoring one
is returned — this is the correct behaviour.

**Large JSON files.**
A `package-lock.json` can be 50 000 lines. The skip pattern in discovery handles
the known offenders. For unknown large JSON files, the chunker's token limit and
per-key sub-chunking cap the damage.

**Java inner classes.**
Deeply nested anonymous classes (`new Runnable() { ... }`) produce unwieldy
qualified names. The extractor should skip anonymous classes (those with no name
node) and only index named inner classes.
```
