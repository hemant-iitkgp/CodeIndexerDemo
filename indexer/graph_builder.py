import os
import re
import sqlite3
from collections import deque

from tree_sitter import Language, Parser, Node
import tree_sitter_python as tspython

_PARSER = None


def _get_parser() -> Parser:
    global _PARSER
    if _PARSER is None:
        _PARSER = Parser(Language(tspython.language()))
    return _PARSER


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
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS nodes (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            qualified_name TEXT UNIQUE NOT NULL,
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

        CREATE UNIQUE INDEX IF NOT EXISTS idx_node_name ON nodes(qualified_name);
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


# ---------------------------------------------------------------------------
# Name resolution helpers
# ---------------------------------------------------------------------------

def _file_to_module(file_rel: str) -> str:
    norm = file_rel.replace("\\", "/")
    if norm.endswith("/__init__.py"):
        return norm[: -len("/__init__.py")].replace("/", ".")
    if norm.endswith(".py"):
        return norm[:-3].replace("/", ".")
    return norm.replace("/", ".")


def _build_name_map(imports: list[dict], current_module: str) -> dict[str, str]:
    name_map: dict[str, str] = {}
    for imp in imports:
        if imp["type"] == "import":
            module_name = imp["module"]
            alias = imp.get("alias")
            if alias:
                name_map[alias] = module_name
            else:
                # bare import: add root and full dotted path
                parts = module_name.split(".")
                name_map[parts[0]] = parts[0]
                name_map[module_name] = module_name
        elif imp["type"] == "from_import":
            module_name = imp["module"]
            for name_entry in imp.get("names", []):
                name = name_entry["name"]
                alias = name_entry.get("alias")
                key = alias if alias else name
                # Could be a submodule or a name inside the module
                candidate_full = f"{module_name}.{name}"
                name_map[key] = candidate_full
                # Also map just the name to the full path in case it's a module
                if not alias:
                    name_map[name] = candidate_full
    return name_map


def _resolve_name(
    name: str,
    current_module: str,
    import_map: dict[str, str],
    known_units: dict[str, int],
) -> str | None:
    if not name:
        return None

    # Direct hit in known_units
    if name in known_units:
        return name

    # Try import map
    if name in import_map:
        candidate = import_map[name]
        if candidate in known_units:
            return candidate

    # Try as dotted: first segment in import_map
    parts = name.split(".")
    if parts[0] in import_map:
        prefix = import_map[parts[0]]
        rest = ".".join(parts[1:])
        candidate = f"{prefix}.{rest}" if rest else prefix
        if candidate in known_units:
            return candidate

    # Try current module prefix
    candidate = f"{current_module}.{name}"
    if candidate in known_units:
        return candidate

    return None


def _resolve_call(
    callee_raw: str,
    call_type: str,
    caller_unit: dict,
    import_map: dict[str, str],
    known_units: dict[str, int],
) -> str | None:
    # Dynamic dispatch detection
    if "getattr" in callee_raw or "eval" in callee_raw or "exec" in callee_raw:
        return None

    parent_class = caller_unit.get("parent_class")
    module = caller_unit.get("module", "")

    if call_type in ("attribute", "qualified"):
        parts = callee_raw.split(".")
        if not parts:
            return None
        obj = parts[0]
        method = ".".join(parts[1:])

        if obj in ("self", "cls") and parent_class and method:
            candidate = f"{parent_class}.{method}"
            if candidate in known_units:
                return candidate

        # Try resolving object via import map
        resolved_obj = import_map.get(obj, obj)
        if method:
            candidate = f"{resolved_obj}.{method}"
            if candidate in known_units:
                return candidate

        # Try full dotted name directly
        if callee_raw in known_units:
            return callee_raw

        resolved = _resolve_name(callee_raw, module, import_map, known_units)
        return resolved

    elif call_type == "direct":
        # Try in current module
        candidate = f"{module}.{callee_raw}"
        if candidate in known_units:
            return candidate
        # Try via import map
        if callee_raw in import_map:
            cand2 = import_map[callee_raw]
            if cand2 in known_units:
                return cand2
        # Direct hit
        if callee_raw in known_units:
            return callee_raw
        return None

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
    """class_id → [parent ids, grandparent ids, ...]  via BFS over INHERITS edges."""
    all_class_ids = [
        row["id"] for row in conn.execute(
            "SELECT id FROM nodes WHERE node_type IN ('class','abstract_class','nested_class')"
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
                    "SELECT to_id FROM edges WHERE from_id=? AND edge_type='INHERITS'",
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
) -> str:
    os.makedirs(data_dir, exist_ok=True)
    graph_db_path = os.path.join(data_dir, "graph.db")

    conn = get_connection(graph_db_path)
    _create_schema(conn)

    # ---- Step 1: Insert all nodes ----------------------------------------
    for unit in units:
        conn.execute("""
            INSERT OR REPLACE INTO nodes
            (qualified_name, node_type, file_path, start_line, end_line, module,
             parent_class, is_test, docstring, has_dynamic_dispatch)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        """, (
            unit["qualified_name"],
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

    unit_by_name: dict[str, dict] = {u["qualified_name"]: u for u in units}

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
        elif unit["module"] in known_units:
            insert_edge(conn, known_units[unit["module"]], uid, "CONTAINS")
    conn.commit()

    # ---- Step 3: IMPORTS edges -------------------------------------------
    for file_rel, imports in import_maps.items():
        module_name = _file_to_module(file_rel)
        if module_name not in known_units:
            continue
        from_id = known_units[module_name]
        for imp in imports:
            target_module = imp["module"]
            if target_module in known_units:
                insert_edge(conn, from_id, known_units[target_module], "IMPORTS")
            if imp.get("names"):
                for name_entry in imp["names"]:
                    candidate = f"{target_module}.{name_entry['name']}"
                    if candidate in known_units:
                        insert_edge(conn, from_id, known_units[candidate], "IMPORTS")
    conn.commit()

    # ---- Step 4: INHERITS edges ------------------------------------------
    for unit in units:
        if unit["node_type"] not in ("class", "abstract_class", "nested_class"):
            continue
        base_names = _extract_base_classes(unit["body_text"])
        if not base_names:
            continue
        file_imports = import_maps.get(unit["file"], [])
        import_map = _build_name_map(file_imports, unit["module"])
        uid = known_units.get(unit["qualified_name"])
        if uid is None:
            continue
        for base_name in base_names:
            resolved = _resolve_name(base_name, unit["module"], import_map, known_units)
            if resolved and resolved in known_units:
                insert_edge(conn, uid, known_units[resolved], "INHERITS")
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
        file_imports = import_maps.get(site["file"], [])
        import_map = _build_name_map(file_imports, caller_unit.get("module", ""))

        resolved = _resolve_call(
            callee_raw=site["callee_raw"],
            call_type=site["call_type"],
            caller_unit=caller_unit,
            import_map=import_map,
            known_units=known_units,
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
        if target_unit and target_unit["node_type"] in (
            "class", "abstract_class", "nested_class"
        ):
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
            resolved = _resolve_name(dec_name, unit["module"], import_map, known_units)
            if resolved and resolved in known_units:
                to_id = known_units[resolved]
                if uid != to_id:
                    insert_edge(conn, uid, to_id, "DECORATED_BY")
    conn.commit()

    # ---- Step 7: RAISES edges --------------------------------------------
    for unit in units:
        if unit["node_type"] in ("module", "class", "abstract_class", "nested_class"):
            continue
        if not unit.get("body_text"):
            continue
        uid = known_units.get(unit["qualified_name"])
        if uid is None:
            continue
        file_imports = import_maps.get(unit["file"], [])
        import_map = _build_name_map(file_imports, unit["module"])
        for exc_name in _extract_raises(unit["body_text"]):
            resolved = _resolve_name(exc_name, unit["module"], import_map, known_units)
            if resolved and resolved in known_units:
                to_id = known_units[resolved]
                if uid != to_id:
                    insert_edge(conn, uid, to_id, "RAISES")
    conn.commit()

    # ---- Step 8: USES_TYPE, RETURNS, PARAMETER_TYPE edges ----------------
    for unit in units:
        if unit["node_type"] in ("module", "class", "abstract_class", "nested_class"):
            continue
        uid = known_units.get(unit["qualified_name"])
        if uid is None:
            continue
        file_imports = import_maps.get(unit["file"], [])
        import_map = _build_name_map(file_imports, unit["module"])
        refs = _extract_type_references(unit.get("signature"), unit.get("body_text", ""))

        for type_name in refs.get("param_types", []):
            resolved = _resolve_name(type_name, unit["module"], import_map, known_units)
            if resolved and resolved in known_units and known_units[resolved] != uid:
                insert_edge(conn, uid, known_units[resolved], "PARAMETER_TYPE")

        for type_name in refs.get("returns", []):
            resolved = _resolve_name(type_name, unit["module"], import_map, known_units)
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
                   AND n.qualified_name LIKE ?""",
                (ancestor_id, f"%.{method_name}")
            ).fetchone()
            if row:
                ancestor_method_id = known_units.get(row["qualified_name"])
                if ancestor_method_id and ancestor_method_id != method_id:
                    insert_edge(conn, method_id, ancestor_method_id, "OVERRIDES")
                    break  # only nearest ancestor

    conn.commit()
    conn.close()

    return graph_db_path
