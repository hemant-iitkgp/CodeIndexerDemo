"""Java AST extractor using tree-sitter-java."""

from __future__ import annotations

import os
import re
from typing import Optional

from tree_sitter import Node

from indexer.languages import get_parser, file_to_module


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _node_text(node: Node, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _find_type(node: Node, type_name: str) -> list[Node]:
    results = []
    if node.type == type_name:
        results.append(node)
    for child in node.children:
        results.extend(_find_type(child, type_name))
    return results


def _walk(node: Node):
    yield node
    for child in node.children:
        yield from _walk(child)


def _extract_package(root: Node, source: bytes) -> str:
    for child in root.children:
        if child.type == "package_declaration":
            # tree-sitter-java doesn't expose a 'name' field on package_declaration;
            # the package name is the first named child (scoped_identifier or identifier).
            for c in child.children:
                if c.is_named:
                    return _node_text(c, source).strip()
    return ""


def _clean_javadoc(text: str) -> str:
    text = text.strip()
    if text.startswith("/**"):
        text = text[3:]
    if text.endswith("*/"):
        text = text[:-2]
    lines = []
    for line in text.split("\n"):
        line = line.strip()
        if line.startswith("*"):
            line = line[1:].strip()
        if line:
            lines.append(line)
    return "\n".join(lines).strip()


def _extract_javadoc(node: Node, source: bytes) -> Optional[str]:
    sib = node.prev_named_sibling
    if sib and sib.type == "block_comment":
        text = _node_text(sib, source).strip()
        if text.startswith("/**"):
            return _clean_javadoc(text)
    return None


def _extract_modifiers(node: Node, source: bytes) -> list[str]:
    mods = []
    for child in node.children:
        if child.type == "modifiers":
            for mc in child.children:
                if mc.type in ("marker_annotation", "annotation"):
                    name_node = mc.child_by_field_name("name")
                    ann = (f"@{_node_text(name_node, source)}"
                           if name_node else _node_text(mc, source).strip())
                    mods.append(ann)
                else:
                    t = _node_text(mc, source).strip()
                    if t:
                        mods.append(t)
            break
    return mods


def _is_test(name: str, modifiers: list[str]) -> bool:
    return (
        name.startswith("test")
        or "@Test" in modifiers
        or "@ParameterizedTest" in modifiers
        or "@RepeatedTest" in modifiers
    )


def _extract_throws(node: Node, source: bytes) -> list[str]:
    for child in node.children:
        if child.type == "throws":
            return [_node_text(t, source).strip()
                    for t in _find_type(child, "type_identifier")]
    return []


def _extract_base_classes(node: Node, source: bytes) -> list[str]:
    bases = []
    if node.type == "class_declaration":
        # superclass node wraps 'extends' keyword + type_identifier
        sc = node.child_by_field_name("superclass")
        if sc:
            for t in _find_type(sc, "type_identifier"):
                bases.append(_node_text(t, source).strip())
        # field name is "interfaces" (the AST node type is "super_interfaces")
        si = node.child_by_field_name("interfaces")
        if si:
            for t in _find_type(si, "type_identifier"):
                bases.append(_node_text(t, source).strip())
    elif node.type == "interface_declaration":
        ei = node.child_by_field_name("extends_interfaces")
        if ei:
            for t in _find_type(ei, "type_identifier"):
                bases.append(_node_text(t, source).strip())
    return bases


def _extract_calls(body_node: Node, source: bytes, file_rel: str,
                   caller_qn: str, call_sites: list):
    for n in _walk(body_node):
        if n.type == "method_invocation":
            name_node = n.child_by_field_name("name")
            obj_node = n.child_by_field_name("object")
            if name_node:
                callee = _node_text(name_node, source).strip()
                if obj_node:
                    callee = f"{_node_text(obj_node, source).strip()}.{callee}"
                call_sites.append({
                    "caller": caller_qn,
                    "callee": callee,
                    "file": file_rel,
                    "line": n.start_point[0] + 1,
                })
        elif n.type == "object_creation_expression":
            type_node = n.child_by_field_name("type")
            if type_node:
                call_sites.append({
                    "caller": caller_qn,
                    "callee": _node_text(type_node, source).strip(),
                    "file": file_rel,
                    "line": n.start_point[0] + 1,
                })


def _make_unit(*, qn, node_type, name, file_rel, node, module, parent_qn,
               signature, docstring, body_text, modifiers, is_test, is_async,
               has_dynamic_dispatch, base_classes) -> dict:
    return {
        "qualified_name": qn,
        "node_type": node_type,
        "name": name,
        "file": file_rel,
        "start_line": node.start_point[0] + 1,
        "end_line": node.end_point[0] + 1,
        "module": module,
        "parent_class": parent_qn,
        "parent_qualified_name": parent_qn,
        "signature": signature,
        "docstring": docstring,
        "body_text": body_text,
        "decorators": modifiers,
        "is_test": is_test,
        "is_async": is_async,
        "has_dynamic_dispatch": has_dynamic_dispatch,
        "language": "java",
        "base_classes": base_classes,
    }


# ---------------------------------------------------------------------------
# Per-member extractors
# ---------------------------------------------------------------------------

def _extract_field(node: Node, source: bytes, file_rel: str, module: str,
                   parent_qn: str, units: list, seen_qns: set):
    modifiers = _extract_modifiers(node, source)
    type_node = node.child_by_field_name("type")
    type_text = _node_text(type_node, source).strip() if type_node else ""

    # `field_declaration` may have multiple `variable_declarator` children
    for child in node.children:
        if child.type == "variable_declarator":
            name_node = child.child_by_field_name("name")
            if not name_node:
                continue
            name = _node_text(name_node, source).strip()
            qn = f"{parent_qn}.{name}"
            if qn in seen_qns:
                continue
            seen_qns.add(qn)
            units.append(_make_unit(
                qn=qn, node_type="field", name=name, file_rel=file_rel, node=node,
                module=module, parent_qn=parent_qn,
                signature=f"{type_text} {name}",
                docstring=_extract_javadoc(node, source),
                body_text=_node_text(node, source),
                modifiers=modifiers, is_test=False, is_async=False,
                has_dynamic_dispatch=False, base_classes=[],
            ))


def _extract_method(node: Node, source: bytes, file_rel: str, module: str,
                    parent_qn: str, units: list, call_sites: list, seen_names: dict):
    name_node = node.child_by_field_name("name")
    if not name_node:
        return
    name = _node_text(name_node, source).strip()

    # Overload disambiguation: append #N for 2nd+ occurrence of same name
    count = seen_names.get(name, 0)
    seen_names[name] = count + 1
    qn = f"{parent_qn}.{name}" if count == 0 else f"{parent_qn}.{name}#{count}"

    modifiers = _extract_modifiers(node, source)
    docstring = _extract_javadoc(node, source)
    throws = _extract_throws(node, source)

    params_node = node.child_by_field_name("parameters")
    params_text = _node_text(params_node, source) if params_node else "()"
    ret_node = node.child_by_field_name("type")
    ret_text = _node_text(ret_node, source).strip() if ret_node else "void"

    sig = f"{ret_text} {name}{params_text}"
    if throws:
        sig += f" throws {', '.join(throws)}"

    is_static = "static" in modifiers
    is_abstract = "abstract" in modifiers
    if is_static:
        nt = "static_method"
    elif is_abstract:
        nt = "abstract_method"
    else:
        nt = "method"

    units.append(_make_unit(
        qn=qn, node_type=nt, name=name, file_rel=file_rel, node=node,
        module=module, parent_qn=parent_qn, signature=sig,
        docstring=docstring, body_text=_node_text(node, source),
        modifiers=modifiers, is_test=_is_test(name, modifiers), is_async=False,
        has_dynamic_dispatch=not is_static, base_classes=[],
    ))

    body_node = node.child_by_field_name("body")
    if body_node:
        _extract_calls(body_node, source, file_rel, qn, call_sites)


def _extract_constructor(node: Node, source: bytes, file_rel: str, module: str,
                          parent_qn: str, units: list, call_sites: list, seen_names: dict):
    name_node = node.child_by_field_name("name")
    if not name_node:
        return
    name = _node_text(name_node, source).strip()

    ctor_key = f"<init>:{name}"
    count = seen_names.get(ctor_key, 0)
    seen_names[ctor_key] = count + 1
    qn = f"{parent_qn}.<init>" if count == 0 else f"{parent_qn}.<init>#{count}"

    modifiers = _extract_modifiers(node, source)
    docstring = _extract_javadoc(node, source)
    throws = _extract_throws(node, source)

    params_node = node.child_by_field_name("parameters")
    params_text = _node_text(params_node, source) if params_node else "()"
    sig = f"{name}{params_text}"
    if throws:
        sig += f" throws {', '.join(throws)}"

    units.append(_make_unit(
        qn=qn, node_type="constructor", name=name, file_rel=file_rel, node=node,
        module=module, parent_qn=parent_qn, signature=sig,
        docstring=docstring, body_text=_node_text(node, source),
        modifiers=modifiers, is_test=False, is_async=False,
        has_dynamic_dispatch=False, base_classes=[],
    ))

    body_node = node.child_by_field_name("body")
    if body_node:
        _extract_calls(body_node, source, file_rel, qn, call_sites)


def _extract_type(node: Node, source: bytes, file_rel: str, module: str,
                  package: str, parent_qn: Optional[str],
                  units: list, call_sites: list):
    type_map = {
        "class_declaration": "class",
        "interface_declaration": "interface",
        "enum_declaration": "enum",
        "annotation_type_declaration": "annotation_type",
        "record_declaration": "class",
    }
    nt = type_map.get(node.type, "class")

    name_node = node.child_by_field_name("name")
    if not name_node:
        return
    name = _node_text(name_node, source).strip()

    if parent_qn:
        qn = f"{parent_qn}.{name}"
    elif package:
        qn = f"{package}.{name}"
    else:
        qn = name

    modifiers = _extract_modifiers(node, source)
    docstring = _extract_javadoc(node, source)
    base_classes = _extract_base_classes(node, source)

    is_abstract = "abstract" in modifiers or nt == "interface"
    if is_abstract and nt == "class":
        nt = "abstract_class"
    if parent_qn and nt in ("class", "abstract_class"):
        nt = "nested_class"

    body_text = _node_text(node, source)
    first_line = body_text.split("\n")[0].strip()

    units.append(_make_unit(
        qn=qn, node_type=nt, name=name, file_rel=file_rel, node=node,
        module=module, parent_qn=parent_qn, signature=first_line,
        docstring=docstring, body_text=body_text,
        modifiers=modifiers, is_test=_is_test(name, modifiers), is_async=False,
        has_dynamic_dispatch=True, base_classes=base_classes,
    ))

    body_node = node.child_by_field_name("body")
    if not body_node:
        return

    seen_qns: set = set()
    seen_method_names: dict = {}

    for child in body_node.children:
        if child.type in ("class_declaration", "interface_declaration",
                          "enum_declaration", "record_declaration",
                          "annotation_type_declaration"):
            _extract_type(child, source, file_rel, module, package, qn,
                          units, call_sites)
        elif child.type == "method_declaration":
            _extract_method(child, source, file_rel, module, qn,
                            units, call_sites, seen_method_names)
        elif child.type == "constructor_declaration":
            _extract_constructor(child, source, file_rel, module, qn,
                                 units, call_sites, seen_method_names)
        elif child.type in ("field_declaration", "constant_declaration"):
            _extract_field(child, source, file_rel, module, qn, units, seen_qns)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def extract_file_java(file_path: str, repo_root: str):
    """Return (units, call_sites, imports) for a Java source file."""
    rel = os.path.relpath(file_path, repo_root).replace("\\", "/")

    with open(file_path, "rb") as f:
        source = f.read()

    parser = get_parser("java")
    tree = parser.parse(source)
    root = tree.root_node

    package = _extract_package(root, source)
    module = file_to_module(rel, "java", package_hint=package)

    units: list = []
    call_sites: list = []
    imports: list = []

    # Module unit (one per package, QN = package name)
    units.append(_make_unit(
        qn=module or rel.replace("/", "."),
        node_type="module",
        name=module or rel,
        file_rel=rel,
        node=root,
        module=module,
        parent_qn=None,
        signature=None,
        docstring=None,
        body_text="",
        modifiers=[],
        is_test=False,
        is_async=False,
        has_dynamic_dispatch=False,
        base_classes=[],
    ))

    # Import declarations
    for child in root.children:
        if child.type == "import_declaration":
            raw = _node_text(child, source).strip()
            clean = re.sub(r"^import\s+(static\s+)?", "", raw).rstrip(";").strip()
            parts = clean.rsplit(".", 1)
            imp_module = parts[0] if len(parts) > 1 else clean
            imp_name = parts[-1]
            imports.append({"file": rel, "module": imp_module, "name": imp_name})

    # Top-level type declarations
    for child in root.children:
        if child.type in ("class_declaration", "interface_declaration",
                          "enum_declaration", "annotation_type_declaration",
                          "record_declaration"):
            _extract_type(child, source, file_rel=rel, module=module,
                          package=package, parent_qn=None,
                          units=units, call_sites=call_sites)

    return units, call_sites, imports
