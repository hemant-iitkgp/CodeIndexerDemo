"""
Python-specific AST extraction.

Public entry point: extract_file_python(file_path, repo_root)
Returns (units, call_sites, imports) — same contract as all language extractors.

Every unit dict carries:
  "language":    "python"
  "base_classes": list[str]   (extracted directly from the class AST node)
"""

import os
from tree_sitter import Node

from indexer.languages import get_parser, file_to_module

OPERATOR_OVERLOADS = {
    "__add__", "__sub__", "__mul__", "__truediv__", "__floordiv__", "__mod__",
    "__pow__", "__and__", "__or__", "__xor__", "__lshift__", "__rshift__",
    "__eq__", "__ne__", "__lt__", "__le__", "__gt__", "__ge__",
    "__radd__", "__rsub__", "__rmul__", "__rtruediv__", "__rfloordiv__",
    "__iadd__", "__isub__", "__imul__", "__itruediv__",
    "__neg__", "__pos__", "__invert__", "__abs__",
    "__getitem__", "__setitem__", "__delitem__", "__contains__",
    "__iter__", "__next__", "__len__",
    "__enter__", "__exit__",
    "__hash__", "__call__",
}

PROTOCOL_METHODS = {
    "__repr__", "__str__", "__bool__", "__format__",
    "__sizeof__", "__dir__", "__class__",
}


# ---------------------------------------------------------------------------
# Parser accessor
# ---------------------------------------------------------------------------

def _get_parser():
    return get_parser("python")


# ---------------------------------------------------------------------------
# Low-level AST helpers
# ---------------------------------------------------------------------------

def _node_text(node: Node, source: bytes) -> str:
    return source[node.start_byte: node.end_byte].decode("utf-8", errors="replace")


def _get_child_by_field(node: Node, field: str) -> Node | None:
    return node.child_by_field_name(field)


def _strip_quotes(s: str) -> str:
    for q in ('"""', "'''", '"', "'"):
        if s.startswith(q) and s.endswith(q) and len(s) >= 2 * len(q):
            return s[len(q): -len(q)]
    return s


# ---------------------------------------------------------------------------
# Module naming
# ---------------------------------------------------------------------------

def _get_module_name(file_path: str, repo_root: str) -> str:
    rel = os.path.relpath(file_path, repo_root).replace(os.sep, "/")
    return file_to_module(rel, "python")


# ---------------------------------------------------------------------------
# Test-file detection
# ---------------------------------------------------------------------------

def _is_test_file(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    parts = norm.split("/")
    filename = parts[-1]
    if filename.startswith("test_") or filename.endswith("_test.py"):
        return True
    for part in parts[:-1]:
        if part in ("tests", "test", "testing"):
            return True
    return False


# ---------------------------------------------------------------------------
# Docstring / decorator / signature extraction
# ---------------------------------------------------------------------------

def _extract_docstring(node: Node, source: bytes) -> str | None:
    body = _get_child_by_field(node, "body")
    if body is None:
        return None
    for child in body.children:
        if child.type == "expression_statement":
            for sub in child.children:
                if sub.type in ("string", "concatenated_string"):
                    raw = _node_text(sub, source)
                    text = _strip_quotes(raw)
                    first_para = text.split("\n\n")[0].strip()
                    return first_para if first_para else None
        break
    return None


def _extract_decorators(node: Node, source: bytes) -> list[str]:
    decorators = []
    for child in node.children:
        if child.type == "decorator":
            text = _node_text(child, source).lstrip("@").strip()
            paren = text.find("(")
            if paren != -1:
                text = text[:paren]
            decorators.append(text)
    return decorators


def _extract_signature(node: Node, source: bytes) -> str | None:
    params = _get_child_by_field(node, "parameters")
    ret = _get_child_by_field(node, "return_type")
    if params is None:
        return None
    sig = _node_text(params, source)
    if ret is not None:
        sig += " -> " + _node_text(ret, source).lstrip("->").strip()
    return sig


def _has_yield(node: Node, source: bytes) -> bool:
    return "yield" in _node_text(node, source)


def _is_async(node: Node) -> bool:
    for child in node.children:
        if child.type == "async":
            return True
    return False


# ---------------------------------------------------------------------------
# Base class extraction (new in Phase 1 — populates unit["base_classes"])
# ---------------------------------------------------------------------------

def _extract_base_classes(node: Node, source: bytes) -> list[str]:
    """Return list of base class name strings from a class_definition node."""
    bases = []
    args_node = node.child_by_field_name("superclasses")
    if args_node is None:
        for child in node.children:
            if child.type == "argument_list":
                args_node = child
                break
    if args_node:
        for child in args_node.children:
            if child.type in ("identifier", "dotted_name", "attribute"):
                name = _node_text(child, source)
                if name not in (",", "(", ")", "object"):
                    bases.append(name)
    return bases


# ---------------------------------------------------------------------------
# Classification helpers
# ---------------------------------------------------------------------------

def _classify_function(
    node: Node,
    source: bytes,
    parent_class: str | None,
    in_function: bool,
    decorators: list[str],
) -> str:
    name_node = _get_child_by_field(node, "name")
    name = _node_text(name_node, source) if name_node else ""
    is_async = _is_async(node)

    if in_function:
        return "inner_function"

    if name.startswith("__") and name.endswith("__") and len(name) > 4:
        if name in ("__init__", "__new__"):
            return "constructor"
        if name == "__del__":
            return "destructor"
        if name in OPERATOR_OVERLOADS:
            return "operator_overload"

    if "abstractmethod" in decorators:
        return "abstract_method"
    if "staticmethod" in decorators:
        return "static_method"
    if "classmethod" in decorators:
        return "class_method"
    if "property" in decorators:
        return "property"
    if any(d.endswith(".setter") or d.endswith(".deleter") for d in decorators):
        return "property"
    if _has_yield(node, source):
        return "generator"
    if is_async:
        return "async_method" if parent_class else "async_function"
    if parent_class:
        return "method"
    return "function"


def _classify_class(
    node: Node,
    source: bytes,
    parent_class: str | None,
    decorators: list[str],
) -> str:
    if parent_class:
        return "nested_class"
    args = (
        _get_child_by_field(node, "argument_list")
        or node.child_by_field_name("superclasses")
    )
    if args:
        text = _node_text(args, source)
        if "ABC" in text or "ABCMeta" in text:
            return "abstract_class"
    body = _get_child_by_field(node, "body")
    if body:
        for child in _iter_body(body):
            if child.type == "decorated_definition":
                decs = _extract_decorators(child, source)
                if "abstractmethod" in decs:
                    return "abstract_class"
    return "class"


def _iter_body(body: Node):
    for child in body.children:
        yield child


# ---------------------------------------------------------------------------
# AST walker
# ---------------------------------------------------------------------------

def _walk_node(
    node: Node,
    source: bytes,
    module: str,
    file_rel: str,
    parent_class: str | None,
    in_function: bool,
    is_test: bool,
    units: list[dict],
    call_sites: list[dict],
):
    if node.type == "function_definition":
        decorators = _extract_decorators(node, source)
        normalized_decs = [d.split(".")[-1] for d in decorators]
        if "overload" in normalized_decs:
            return

        name_node = _get_child_by_field(node, "name")
        if name_node is None:
            return
        name = _node_text(name_node, source)
        node_type = _classify_function(node, source, parent_class, in_function, decorators)
        qualified_name = f"{parent_class}.{name}" if parent_class else f"{module}.{name}"

        unit = {
            "qualified_name": qualified_name,
            "node_type": node_type,
            "name": name,
            "file": file_rel,
            "start_line": node.start_point[0] + 1,
            "end_line": node.end_point[0] + 1,
            "module": module,
            "parent_class": parent_class,
            "parent_qualified_name": parent_class if parent_class else module,
            "signature": _extract_signature(node, source),
            "docstring": _extract_docstring(node, source),
            "body_text": _node_text(node, source),
            "decorators": decorators,
            "is_test": is_test,
            "is_async": _is_async(node),
            "has_dynamic_dispatch": False,
            "language": "python",
            "base_classes": [],
        }
        units.append(unit)

        _extract_call_sites(node, source, qualified_name, file_rel, call_sites)

        body = _get_child_by_field(node, "body")
        if body:
            for child in body.children:
                _walk_node(
                    child, source, module, file_rel,
                    parent_class, True, is_test, units, call_sites,
                )

    elif node.type == "class_definition":
        decorators = _extract_decorators(node, source)
        name_node = _get_child_by_field(node, "name")
        if name_node is None:
            return
        name = _node_text(name_node, source)
        node_type = _classify_class(node, source, parent_class, decorators)
        qualified_name = f"{parent_class}.{name}" if parent_class else f"{module}.{name}"
        base_classes = _extract_base_classes(node, source)

        unit = {
            "qualified_name": qualified_name,
            "node_type": node_type,
            "name": name,
            "file": file_rel,
            "start_line": node.start_point[0] + 1,
            "end_line": node.end_point[0] + 1,
            "module": module,
            "parent_class": parent_class,
            "parent_qualified_name": parent_class if parent_class else module,
            "signature": None,
            "docstring": _extract_docstring(node, source),
            "body_text": _node_text(node, source),
            "decorators": decorators,
            "is_test": is_test,
            "is_async": False,
            "has_dynamic_dispatch": False,
            "language": "python",
            "base_classes": base_classes,
        }
        units.append(unit)

        body = _get_child_by_field(node, "body")
        if body:
            for child in body.children:
                _walk_node(
                    child, source, module, file_rel,
                    qualified_name, False, is_test, units, call_sites,
                )

    elif node.type == "decorated_definition":
        for child in node.children:
            if child.type in ("function_definition", "class_definition"):
                _walk_node(
                    child, source, module, file_rel,
                    parent_class, in_function, is_test, units, call_sites,
                )

    elif node.type == "expression_statement" and not in_function:
        for child in node.children:
            if child.type == "assignment":
                _check_lambda_assignment(
                    child, source, module, file_rel,
                    parent_class, is_test, units,
                )

    else:
        for child in node.children:
            if child.type in (
                "function_definition", "class_definition",
                "decorated_definition", "expression_statement",
            ):
                _walk_node(
                    child, source, module, file_rel,
                    parent_class, in_function, is_test, units, call_sites,
                )


def _check_lambda_assignment(
    node: Node,
    source: bytes,
    module: str,
    file_rel: str,
    parent_class: str | None,
    is_test: bool,
    units: list[dict],
):
    left = _get_child_by_field(node, "left")
    right = _get_child_by_field(node, "right")
    if left is None or right is None:
        return
    if right.type != "lambda":
        return
    if left.type != "identifier":
        return
    name = _node_text(left, source)
    qualified_name = f"{parent_class}.{name}" if parent_class else f"{module}.{name}"
    units.append({
        "qualified_name": qualified_name,
        "node_type": "lambda_assignment",
        "name": name,
        "file": file_rel,
        "start_line": node.start_point[0] + 1,
        "end_line": node.end_point[0] + 1,
        "module": module,
        "parent_class": parent_class,
        "parent_qualified_name": parent_class if parent_class else module,
        "signature": None,
        "docstring": None,
        "body_text": _node_text(node, source),
        "decorators": [],
        "is_test": is_test,
        "is_async": False,
        "has_dynamic_dispatch": False,
        "language": "python",
        "base_classes": [],
    })


# ---------------------------------------------------------------------------
# Call-site extraction
# ---------------------------------------------------------------------------

def _extract_call_sites(
    func_node: Node,
    source: bytes,
    caller_qn: str,
    file_rel: str,
    call_sites: list[dict],
):
    body = _get_child_by_field(func_node, "body")
    if body is None:
        return
    _collect_calls(body, source, caller_qn, file_rel, call_sites)


def _collect_calls(
    node: Node,
    source: bytes,
    caller_qn: str,
    file_rel: str,
    call_sites: list[dict],
):
    if node.type == "call":
        func_child = _get_child_by_field(node, "function")
        if func_child is not None:
            callee_text = _node_text(func_child, source)
            if func_child.type == "attribute":
                call_type = "attribute"
            elif "." in callee_text and callee_text.count(".") >= 2:
                call_type = "qualified"
            elif "." in callee_text:
                call_type = "attribute"
            else:
                call_type = "direct"
            call_sites.append({
                "caller": caller_qn,
                "callee_raw": callee_text,
                "call_type": call_type,
                "file": file_rel,
                "line": node.start_point[0] + 1,
            })
    for child in node.children:
        _collect_calls(child, source, caller_qn, file_rel, call_sites)


# ---------------------------------------------------------------------------
# Import extraction
# ---------------------------------------------------------------------------

def _extract_imports(root: Node, source: bytes) -> list[dict]:
    imports = []
    for child in root.children:
        if child.type == "import_statement":
            for name_node in child.children:
                if name_node.type in ("dotted_name", "aliased_import"):
                    if name_node.type == "aliased_import":
                        module_node = name_node.children[0]
                        alias_node = name_node.children[-1]
                        imports.append({
                            "type": "import",
                            "module": _node_text(module_node, source),
                            "alias": _node_text(alias_node, source),
                        })
                    else:
                        imports.append({
                            "type": "import",
                            "module": _node_text(name_node, source),
                            "alias": None,
                        })
        elif child.type == "import_from_statement":
            module_node = _get_child_by_field(child, "module_name")
            if module_node is None:
                continue
            module_name = _node_text(module_node, source)
            names = []
            for sub in child.children:
                if sub.type == "aliased_import":
                    name_node2 = sub.children[0]
                    alias_node2 = sub.children[-1]
                    names.append({
                        "name": _node_text(name_node2, source),
                        "alias": _node_text(alias_node2, source),
                    })
                elif sub.type == "dotted_name" and sub != module_node:
                    names.append({"name": _node_text(sub, source), "alias": None})
                elif sub.type == "identifier":
                    names.append({"name": _node_text(sub, source), "alias": None})
            imports.append({"type": "from_import", "module": module_name, "names": names})
    return imports


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def extract_file_python(
    file_path: str,
    repo_root: str,
) -> tuple[list[dict], list[dict], list[dict]]:
    """
    Parse a single .py file and return (units, call_sites, imports).
    units[0] is always the module-level unit.
    """
    rel = os.path.relpath(file_path, repo_root).replace(os.sep, "/")
    module = _get_module_name(file_path, repo_root)
    is_test = _is_test_file(rel)

    with open(file_path, "rb") as f:
        source = f.read()

    total_lines = source.count(b"\n") + 1

    parser = _get_parser()
    tree = parser.parse(source)
    root = tree.root_node

    module_docstring: str | None = None
    for child in root.children:
        if child.type == "expression_statement":
            for sub in child.children:
                if sub.type in ("string", "concatenated_string"):
                    raw = _node_text(sub, source)
                    module_docstring = _strip_quotes(raw).split("\n\n")[0].strip()
        break

    module_unit = {
        "qualified_name": module,
        "node_type": "module",
        "name": module.split(".")[-1],
        "file": rel,
        "start_line": 1,
        "end_line": total_lines,
        "module": module,
        "parent_class": None,
        "parent_qualified_name": None,
        "signature": None,
        "docstring": module_docstring,
        "body_text": "",
        "decorators": [],
        "is_test": is_test,
        "is_async": False,
        "has_dynamic_dispatch": False,
        "language": "python",
        "base_classes": [],
    }

    units: list[dict] = [module_unit]
    call_sites: list[dict] = []

    for child in root.children:
        _walk_node(
            child, source, module, rel,
            None, False, is_test, units, call_sites,
        )

    imports = _extract_imports(root, source)
    return units, call_sites, imports
