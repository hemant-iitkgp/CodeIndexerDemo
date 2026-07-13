"""C++ AST extractor using tree-sitter-cpp."""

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


def _walk(node: Node):
    yield node
    for child in node.children:
        yield from _walk(child)


def _extract_doxygen(node: Node, source: bytes) -> Optional[str]:
    """Get Doxygen/block comment immediately preceding this node."""
    sib = node.prev_named_sibling
    if sib and sib.type == "comment":
        text = _node_text(sib, source).strip()
        if text.startswith("/**") or text.startswith("/*!"):
            return _clean_doxygen(text)
    return None


def _clean_doxygen(text: str) -> str:
    text = text.strip()
    # Strip /** ... */ or /*! ... */
    if text[:3] in ("/**", "/*!"):
        text = text[3:]
    if text.endswith("*/"):
        text = text[:-2]
    lines = []
    for line in text.split("\n"):
        line = line.strip().lstrip("* ")
        if line:
            lines.append(line)
    return "\n".join(lines).strip()


def _is_test(name: str) -> bool:
    n = name.lower()
    return n.startswith("test") or n.endswith("_test") or "test_" in n


def _find_function_declarator(node: Node) -> Optional[Node]:
    """Find a function_declarator anywhere in a declarator tree."""
    if node.type == "function_declarator":
        return node
    for c in node.children:
        result = _find_function_declarator(c)
        if result:
            return result
    return None


def _get_inner_declarator_name(node: Node, source: bytes) -> tuple[str, str]:
    """
    Extract (name_text, kind) from a declarator node.
    kind: 'name' | 'destructor' | 'qualified'
    """
    if node.type in ("identifier", "field_identifier"):
        return _node_text(node, source).strip(), "name"
    if node.type == "destructor_name":
        return _node_text(node, source).strip(), "destructor"
    if node.type == "operator_name":
        return _node_text(node, source).strip(), "name"
    if node.type in ("qualified_identifier", "scoped_identifier"):
        return _node_text(node, source).strip(), "qualified"
    # Recurse through pointer/reference/array wrappers
    for c in node.children:
        if c.is_named:
            name, kind = _get_inner_declarator_name(c, source)
            if name:
                return name, kind
    return "", "unknown"


def _extract_cpp_modifiers(node: Node, source: bytes) -> list[str]:
    """Collect modifiers: static, virtual, const, explicit, override, final, inline."""
    mods = []
    for c in node.children:
        if c.type in ("storage_class_specifier", "virtual_function_specifier",
                      "explicit_function_specifier", "inline_specifier"):
            mods.append(_node_text(c, source).strip())
        elif c.type == "type_qualifier":
            t = _node_text(c, source).strip()
            if t in ("const", "volatile", "constexpr", "consteval", "constinit"):
                mods.append(t)
    return mods


def _get_function_modifiers_from_fd(func_decl: Node, source: bytes) -> list[str]:
    """Get override/final/const from a function_declarator node."""
    mods = []
    for c in func_decl.children:
        if c.type == "virtual_specifier":
            mods.append(_node_text(c, source).strip())
        elif c.type == "type_qualifier":
            t = _node_text(c, source).strip()
            if t == "const":
                mods.append("const")
    return mods


def _build_params_text(func_decl: Node, source: bytes) -> str:
    params_node = func_decl.child_by_field_name("parameters")
    return _node_text(params_node, source).strip() if params_node else "()"


def _extract_base_classes(class_node: Node, source: bytes) -> list[str]:
    """Find all base class type names from the base_class_clause."""
    bases = []
    for child in class_node.children:
        if child.type == "base_class_clause":
            for c in child.children:
                if c.type == "type_identifier":
                    bases.append(_node_text(c, source).strip())
                elif c.type in ("qualified_identifier", "scoped_identifier"):
                    bases.append(_node_text(c, source).strip())
    return bases


def _extract_calls_cpp(body_node: Node, source: bytes, file_rel: str,
                        caller_qn: str, call_sites: list):
    """Extract call sites from a function body."""
    for n in _walk(body_node):
        if n.type == "call_expression":
            func_node = n.child_by_field_name("function")
            if func_node:
                callee = _node_text(func_node, source).strip()
                call_sites.append({
                    "caller": caller_qn,
                    "callee": callee,
                    "file": file_rel,
                    "line": n.start_point[0] + 1,
                })


def _make_unit(*, qn, node_type, name, file_rel, node, module, parent_qn,
               signature, docstring, body_text, modifiers, is_test,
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
        "is_async": False,
        "has_dynamic_dispatch": has_dynamic_dispatch,
        "language": "cpp",
        "base_classes": base_classes,
    }


# ---------------------------------------------------------------------------
# Class body processing
# ---------------------------------------------------------------------------

def _process_class_body(
    body_node: Node,
    source: bytes,
    file_rel: str,
    module: str,
    class_qn: str,
    class_name: str,
    is_struct: bool,
    units: list,
    call_sites: list,
    seen_names: dict,
):
    """Process a field_declaration_list (class/struct body)."""
    current_access = "public" if is_struct else "private"

    for child in body_node.children:
        if child.type == "access_specifier":
            # Update current access level
            for ac in child.children:
                if ac.is_named:
                    current_access = _node_text(ac, source).strip()
            continue

        if child.type in ("class_specifier", "struct_specifier"):
            _extract_class(child, source, file_rel, module, [], class_qn,
                           units, call_sites, seen_names)
            continue

        if child.type == "enum_specifier":
            _extract_enum(child, source, file_rel, module, class_qn, units)
            continue

        if child.type == "function_definition":
            # Inline method definition
            _extract_function_definition(child, source, file_rel, module,
                                         class_qn, class_name, units, call_sites, seen_names)
            continue

        if child.type == "field_declaration":
            # Nested class/struct/enum: type field IS the specifier
            type_node = child.child_by_field_name("type")
            if type_node and type_node.type in ("class_specifier", "struct_specifier"):
                _extract_class(type_node, source, file_rel, module, [], class_qn,
                               units, call_sites, seen_names)
                continue
            if type_node and type_node.type == "enum_specifier":
                _extract_enum(type_node, source, file_rel, module, class_qn, units)
                continue

            declarator_node = child.child_by_field_name("declarator")
            if declarator_node is None:
                continue
            func_decl = _find_function_declarator(declarator_node)
            if func_decl:
                _extract_method_decl(child, func_decl, source, file_rel, module,
                                     class_qn, class_name, units, call_sites, seen_names)
            else:
                _extract_field(child, declarator_node, source, file_rel, module,
                               class_qn, units, seen_names)
            continue

        if child.type == "declaration":
            # Constructor/destructor (no return type)
            declarator_node = child.child_by_field_name("declarator")
            if declarator_node is None:
                continue
            func_decl = _find_function_declarator(declarator_node)
            if func_decl:
                _extract_ctor_decl(child, func_decl, source, file_rel, module,
                                   class_qn, class_name, units, seen_names)


def _extract_method_decl(
    parent_node: Node,
    func_decl: Node,
    source: bytes,
    file_rel: str,
    module: str,
    class_qn: str,
    class_name: str,
    units: list,
    call_sites: list,
    seen_names: dict,
):
    """Handle method declaration inside class body (field_declaration)."""
    decl_name_node = func_decl.child_by_field_name("declarator")
    if decl_name_node is None:
        return
    name_text, kind = _get_inner_declarator_name(decl_name_node, source)
    if not name_text:
        return

    # Overload disambiguation
    count = seen_names.get(name_text, 0)
    seen_names[name_text] = count + 1
    qn = f"{class_qn}::{name_text}" if count == 0 else f"{class_qn}::{name_text}#{count}"

    # Classify
    parent_mods = _extract_cpp_modifiers(parent_node, source)
    fd_mods = _get_function_modifiers_from_fd(func_decl, source)
    all_mods = parent_mods + fd_mods

    is_virtual = "virtual" in all_mods
    is_static = "static" in all_mods

    # Detect pure virtual (= 0)
    body_text_raw = _node_text(parent_node, source)
    is_pure = bool(re.search(r"=\s*0\s*;", body_text_raw))

    if kind == "destructor":
        nt = "destructor"
    elif is_pure:
        nt = "abstract_method"
    elif is_static:
        nt = "static_method"
    else:
        nt = "method"

    ret_node = parent_node.child_by_field_name("type")
    ret_text = _node_text(ret_node, source).strip() if ret_node else ""
    params_text = _build_params_text(func_decl, source)
    sig = f"{ret_text} {name_text}{params_text}".strip()

    docstring = _extract_doxygen(parent_node, source)
    body_text = _node_text(parent_node, source)

    units.append(_make_unit(
        qn=qn, node_type=nt, name=name_text, file_rel=file_rel, node=parent_node,
        module=module, parent_qn=class_qn, signature=sig,
        docstring=docstring, body_text=body_text,
        modifiers=all_mods, is_test=_is_test(name_text),
        has_dynamic_dispatch=(is_virtual or nt == "method"),
        base_classes=[],
    ))


def _extract_ctor_decl(
    parent_node: Node,
    func_decl: Node,
    source: bytes,
    file_rel: str,
    module: str,
    class_qn: str,
    class_name: str,
    units: list,
    seen_names: dict,
):
    """Handle constructor/destructor declaration inside class body."""
    decl_name_node = func_decl.child_by_field_name("declarator")
    if decl_name_node is None:
        return
    name_text, kind = _get_inner_declarator_name(decl_name_node, source)
    if not name_text:
        return

    ctor_key = f"<ctor>:{name_text}"
    count = seen_names.get(ctor_key, 0)
    seen_names[ctor_key] = count + 1

    if kind == "destructor":
        nt = "destructor"
        qn = f"{class_qn}::{name_text}" if count == 0 else f"{class_qn}::{name_text}#{count}"
    else:
        nt = "constructor"
        qn = f"{class_qn}::<init>" if count == 0 else f"{class_qn}::<init>#{count}"

    mods = _extract_cpp_modifiers(parent_node, source)
    params_text = _build_params_text(func_decl, source)
    sig = f"{name_text}{params_text}"
    docstring = _extract_doxygen(parent_node, source)

    units.append(_make_unit(
        qn=qn, node_type=nt, name=name_text, file_rel=file_rel, node=parent_node,
        module=module, parent_qn=class_qn, signature=sig,
        docstring=docstring, body_text=_node_text(parent_node, source),
        modifiers=mods, is_test=False,
        has_dynamic_dispatch=False, base_classes=[],
    ))


def _extract_field(
    parent_node: Node,
    declarator_node: Node,
    source: bytes,
    file_rel: str,
    module: str,
    parent_qn: str,
    units: list,
    seen_names: dict,
):
    """Handle field declaration inside class body."""
    name_text, _ = _get_inner_declarator_name(declarator_node, source)
    if not name_text:
        return

    qn = f"{parent_qn}::{name_text}"
    if qn in seen_names:
        return
    seen_names[qn] = True

    type_node = parent_node.child_by_field_name("type")
    type_text = _node_text(type_node, source).strip() if type_node else ""
    mods = _extract_cpp_modifiers(parent_node, source)

    units.append(_make_unit(
        qn=qn, node_type="field", name=name_text, file_rel=file_rel, node=parent_node,
        module=module, parent_qn=parent_qn,
        signature=f"{type_text} {name_text}".strip(),
        docstring=_extract_doxygen(parent_node, source),
        body_text=_node_text(parent_node, source),
        modifiers=mods, is_test=False,
        has_dynamic_dispatch=False, base_classes=[],
    ))


# ---------------------------------------------------------------------------
# Class / struct / enum
# ---------------------------------------------------------------------------

def _extract_class(
    node: Node,
    source: bytes,
    file_rel: str,
    module: str,
    namespace_parts: list[str],
    parent_qn: Optional[str],
    units: list,
    call_sites: list,
    seen_names: dict,
):
    name_node = node.child_by_field_name("name")
    if not name_node:
        return
    name = _node_text(name_node, source).strip()

    if parent_qn:
        qn = f"{parent_qn}::{name}"
    elif namespace_parts:
        qn = "::".join(namespace_parts) + f"::{name}"
    else:
        qn = name

    is_struct = node.type == "struct_specifier"
    nt = "class" if not is_struct else "class"
    base_classes = _extract_base_classes(node, source)

    body_text = _node_text(node, source)
    first_line = body_text.split("\n")[0].strip()
    docstring = _extract_doxygen(node, source)
    mods: list[str] = []

    units.append(_make_unit(
        qn=qn, node_type=nt, name=name, file_rel=file_rel, node=node,
        module=module, parent_qn=parent_qn, signature=first_line,
        docstring=docstring, body_text=body_text,
        modifiers=mods, is_test=_is_test(name),
        has_dynamic_dispatch=True, base_classes=base_classes,
    ))

    body_node = node.child_by_field_name("body")
    if body_node:
        class_seen: dict = {}
        _process_class_body(body_node, source, file_rel, module, qn, name,
                            is_struct, units, call_sites, class_seen)


def _extract_enum(
    node: Node,
    source: bytes,
    file_rel: str,
    module: str,
    parent_qn: Optional[str],
    units: list,
):
    name_node = node.child_by_field_name("name")
    if not name_node:
        return
    name = _node_text(name_node, source).strip()
    qn = f"{parent_qn}::{name}" if parent_qn else name

    units.append(_make_unit(
        qn=qn, node_type="enum", name=name, file_rel=file_rel, node=node,
        module=parent_qn or "", parent_qn=parent_qn,
        signature=_node_text(node, source).split("{")[0].strip(),
        docstring=_extract_doxygen(node, source),
        body_text=_node_text(node, source),
        modifiers=[], is_test=False,
        has_dynamic_dispatch=False, base_classes=[],
    ))


# ---------------------------------------------------------------------------
# Function definition (with body — at namespace/file level)
# ---------------------------------------------------------------------------

def _extract_function_definition(
    node: Node,
    source: bytes,
    file_rel: str,
    module: str,
    parent_qn: Optional[str],
    class_name: Optional[str],
    units: list,
    call_sites: list,
    seen_names: dict,
):
    """Handle function_definition (has a compound_statement body)."""
    declarator_node = node.child_by_field_name("declarator")
    if declarator_node is None:
        return
    func_decl = _find_function_declarator(declarator_node)
    if func_decl is None:
        return

    decl_name_node = func_decl.child_by_field_name("declarator")
    if decl_name_node is None:
        return
    name_text, kind = _get_inner_declarator_name(decl_name_node, source)
    if not name_text:
        return

    body_node = node.child_by_field_name("body")

    # Determine if this is a qualified method (e.g. DataProcessor::process)
    if kind == "qualified":
        # e.g. "DataProcessor::process" or "mylib::DataProcessor::process"
        parts = name_text.rsplit("::", 1)
        simple_name = parts[-1]
        scope_prefix = parts[0] if len(parts) > 1 else None

        if parent_qn:
            base_qn = f"{parent_qn}::{name_text}" if scope_prefix else f"{parent_qn}::{simple_name}"
        else:
            base_qn = name_text

        # Overload disambiguation for out-of-class definitions
        count = seen_names.get(base_qn, 0)
        seen_names[base_qn] = count + 1
        qn = base_qn if count == 0 else f"{base_qn}#{count}"

        # Determine node type
        if simple_name.startswith("~"):
            nt = "destructor"
        elif class_name and simple_name == class_name:
            nt = "constructor"
        else:
            mods = _extract_cpp_modifiers(node, source)
            nt = "static_method" if "static" in mods else "method"

        parent_class_qn = parent_qn
    else:
        # Simple name — free function or inline class method
        if parent_qn and class_name:
            # Inside a class body
            count = seen_names.get(name_text, 0)
            seen_names[name_text] = count + 1
            qn = f"{parent_qn}::{name_text}" if count == 0 else f"{parent_qn}::{name_text}#{count}"
            parent_class_qn = parent_qn

            if kind == "destructor" or name_text.startswith("~"):
                nt = "destructor"
            elif name_text == class_name:
                nt = "constructor"
            else:
                mods = _extract_cpp_modifiers(node, source)
                nt = "static_method" if "static" in mods else "method"
        else:
            # Free function
            if parent_qn:
                qn = f"{parent_qn}::{name_text}"
            else:
                qn = name_text
            parent_class_qn = None
            nt = "function"

    mods = _extract_cpp_modifiers(node, source)
    fd_mods = _get_function_modifiers_from_fd(func_decl, source)
    all_mods = mods + fd_mods

    ret_node = node.child_by_field_name("type")
    ret_text = _node_text(ret_node, source).strip() if ret_node else ""
    params_text = _build_params_text(func_decl, source)
    sig = f"{ret_text} {name_text.rsplit('::', 1)[-1]}{params_text}".strip()

    docstring = _extract_doxygen(node, source)

    units.append(_make_unit(
        qn=qn, node_type=nt, name=name_text.rsplit("::", 1)[-1],
        file_rel=file_rel, node=node,
        module=module, parent_qn=parent_class_qn, signature=sig,
        docstring=docstring, body_text=_node_text(node, source),
        modifiers=all_mods, is_test=_is_test(name_text),
        has_dynamic_dispatch=(nt == "method"),
        base_classes=[],
    ))

    if body_node:
        _extract_calls_cpp(body_node, source, file_rel, qn, call_sites)


def _extract_free_function_decl(
    node: Node,
    source: bytes,
    file_rel: str,
    module: str,
    ns_qn: Optional[str],
    units: list,
    seen_names: dict,
):
    """Handle free function declaration (no body)."""
    declarator_node = node.child_by_field_name("declarator")
    if declarator_node is None:
        return
    func_decl = _find_function_declarator(declarator_node)
    if func_decl is None:
        return

    decl_name_node = func_decl.child_by_field_name("declarator")
    if decl_name_node is None:
        return
    name_text, kind = _get_inner_declarator_name(decl_name_node, source)
    if not name_text or kind == "qualified":
        return

    count = seen_names.get(f"fn:{name_text}", 0)
    seen_names[f"fn:{name_text}"] = count + 1
    base_qn = f"{ns_qn}::{name_text}" if ns_qn else name_text
    qn = base_qn if count == 0 else f"{base_qn}#{count}"

    ret_node = node.child_by_field_name("type")
    ret_text = _node_text(ret_node, source).strip() if ret_node else ""
    params_text = _build_params_text(func_decl, source)
    sig = f"{ret_text} {name_text}{params_text}".strip()

    units.append(_make_unit(
        qn=qn, node_type="function", name=name_text, file_rel=file_rel, node=node,
        module=module, parent_qn=ns_qn, signature=sig,
        docstring=_extract_doxygen(node, source),
        body_text=_node_text(node, source),
        modifiers=_extract_cpp_modifiers(node, source), is_test=_is_test(name_text),
        has_dynamic_dispatch=False, base_classes=[],
    ))


# ---------------------------------------------------------------------------
# Namespace / translation unit body
# ---------------------------------------------------------------------------

def _process_declarations(
    node: Node,
    source: bytes,
    file_rel: str,
    module: str,
    namespace_parts: list[str],
    units: list,
    call_sites: list,
    seen_names: dict,
):
    """Process a translation_unit or declaration_list."""
    ns_qn = "::".join(namespace_parts) if namespace_parts else None

    # Iterate children of translation_unit or declaration_list
    body = node
    if node.type == "namespace_definition":
        body_node = node.child_by_field_name("body")
        if body_node is None:
            return
        body = body_node

    for child in body.children:
        if child.type == "namespace_definition":
            name_node = child.child_by_field_name("name")
            if name_node:
                ns_name = _node_text(name_node, source).strip()
                _process_declarations(child, source, file_rel, module,
                                      namespace_parts + [ns_name],
                                      units, call_sites, seen_names)

        elif child.type in ("class_specifier", "struct_specifier"):
            _extract_class(child, source, file_rel, module, namespace_parts,
                           ns_qn, units, call_sites, seen_names)

        elif child.type == "function_definition":
            _extract_function_definition(child, source, file_rel, module,
                                         ns_qn, None, units, call_sites, seen_names)

        elif child.type == "declaration":
            declarator_node = child.child_by_field_name("declarator")
            if declarator_node and _find_function_declarator(declarator_node):
                _extract_free_function_decl(child, source, file_rel, module,
                                            ns_qn, units, seen_names)

        elif child.type == "enum_specifier":
            _extract_enum(child, source, file_rel, module, ns_qn, units)

        elif child.type == "template_declaration":
            # Process the inner declaration of a template
            for tc in child.children:
                if tc.type in ("class_specifier", "struct_specifier"):
                    _extract_class(tc, source, file_rel, module, namespace_parts,
                                   ns_qn, units, call_sites, seen_names)
                elif tc.type == "function_definition":
                    _extract_function_definition(tc, source, file_rel, module,
                                                 ns_qn, None, units, call_sites, seen_names)
                elif tc.type == "declaration":
                    declarator_node = tc.child_by_field_name("declarator")
                    if declarator_node and _find_function_declarator(declarator_node):
                        _extract_free_function_decl(tc, source, file_rel, module,
                                                    ns_qn, units, seen_names)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def extract_file_cpp(file_path: str, repo_root: str):
    """Return (units, call_sites, imports) for a C++ source file."""
    rel = os.path.relpath(file_path, repo_root).replace("\\", "/")

    with open(file_path, "rb") as f:
        source = f.read()

    parser = get_parser("cpp")
    tree = parser.parse(source)
    root = tree.root_node

    module = file_to_module(rel, "cpp")

    units: list = []
    call_sites: list = []
    imports: list = []

    # Module unit
    units.append({
        "qualified_name": module,
        "node_type": "module",
        "name": module,
        "file": rel,
        "start_line": 1,
        "end_line": root.end_point[0] + 1,
        "module": module,
        "parent_class": None,
        "parent_qualified_name": None,
        "signature": None,
        "docstring": None,
        "body_text": "",
        "decorators": [],
        "is_test": False,
        "is_async": False,
        "has_dynamic_dispatch": False,
        "language": "cpp",
        "base_classes": [],
    })

    # Include directives → imports
    for child in root.children:
        if child.type == "preproc_include":
            for c in child.children:
                if c.type in ("string_literal", "system_lib_string"):
                    path = _node_text(c, source).strip().strip('"<>')
                    imports.append({
                        "file": rel,
                        "module": path.replace("/", ".").replace("\\", "."),
                        "name": path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1],
                    })

    seen_names: dict = {}
    _process_declarations(root, source, file_rel=rel, module=module,
                          namespace_parts=[], units=units,
                          call_sites=call_sites, seen_names=seen_names)

    return units, call_sites, imports
