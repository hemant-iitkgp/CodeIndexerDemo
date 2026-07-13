"""JSON extractor using tree-sitter-json.

Strategy:
  - Module unit  : the file itself (QN = file_to_module path)
  - json_object  : a key whose value is an object  { "key": { ... } }
  - json_array   : a key whose value is an array   { "key": [ ... ] }
  - json_key     : a key whose value is a primitive { "key": "value" }

Recursion is capped at MAX_DEPTH to avoid explosion on deeply-nested files.
Array contents are NOT recursed into (no per-element units) — the array as a
whole becomes a single json_array unit.
"""

from __future__ import annotations

import os
from typing import Optional

from tree_sitter import Node

from indexer.languages import get_parser, file_to_module


MAX_DEPTH = 4
_PRIMITIVE_TYPES = frozenset({"string", "number", "true", "false", "null"})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _node_text(node: Node, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _key_text(string_node: Node, source: bytes) -> str:
    """Extract unquoted key text from a JSON string node."""
    for c in string_node.children:
        if c.type == "string_content":
            return _node_text(c, source)
    # Fallback: strip surrounding quotes
    raw = _node_text(string_node, source)
    return raw.strip('"\'')


def _value_preview(node: Node, source: bytes, max_chars: int = 120) -> str:
    """Compact single-line preview of a value node."""
    text = _node_text(node, source).strip()
    # Collapse newlines for preview
    text = " ".join(text.split())
    if len(text) > max_chars:
        return text[:max_chars] + "..."
    return text


def _make_unit(
    *,
    qn: str,
    node_type: str,
    name: str,
    file_rel: str,
    node: Node,
    module: str,
    parent_qn: Optional[str],
    signature: str,
    body_text: str,
) -> dict:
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
        "docstring": None,
        "body_text": body_text,
        "decorators": [],
        "is_test": False,
        "is_async": False,
        "has_dynamic_dispatch": False,
        "language": "json",
        "base_classes": [],
    }


# ---------------------------------------------------------------------------
# Recursive object processor
# ---------------------------------------------------------------------------

def _process_object(
    obj_node: Node,
    source: bytes,
    file_rel: str,
    module: str,
    parent_qn: str,
    depth: int,
    units: list,
    seen_qns: set,
):
    """Emit units for all key-value pairs in a JSON object node."""
    if depth > MAX_DEPTH:
        return

    for child in obj_node.children:
        if child.type != "pair":
            continue

        key_node = child.child_by_field_name("key")
        val_node = child.child_by_field_name("value")
        if key_node is None or val_node is None:
            continue

        key = _key_text(key_node, source)
        if not key:
            continue

        qn = f"{parent_qn}.{key}"

        # Deduplicate (same key appearing twice in malformed JSON)
        if qn in seen_qns:
            continue
        seen_qns.add(qn)

        val_type = val_node.type

        if val_type == "object":
            preview = _value_preview(val_node, source)
            sig = f'"{key}": ' + "{" + " ... }"
            units.append(_make_unit(
                qn=qn, node_type="json_object", name=key,
                file_rel=file_rel, node=val_node, module=module, parent_qn=parent_qn,
                signature=sig, body_text=preview,
            ))
            _process_object(val_node, source, file_rel, module, qn,
                            depth + 1, units, seen_qns)

        elif val_type == "array":
            preview = _value_preview(val_node, source)
            sig = f'"{key}": [ ... ]'
            units.append(_make_unit(
                qn=qn, node_type="json_array", name=key,
                file_rel=file_rel, node=val_node, module=module, parent_qn=parent_qn,
                signature=sig, body_text=preview,
            ))
            # Don't recurse into array elements

        else:
            # Primitive: string, number, true, false, null
            val_text = _value_preview(val_node, source)
            sig = f'"{key}": {val_text}'
            units.append(_make_unit(
                qn=qn, node_type="json_key", name=key,
                file_rel=file_rel, node=child, module=module, parent_qn=parent_qn,
                signature=sig, body_text=sig,
            ))


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def extract_file_json(file_path: str, repo_root: str):
    """Return (units, call_sites, imports) for a JSON file."""
    rel = os.path.relpath(file_path, repo_root).replace("\\", "/")

    with open(file_path, "rb") as f:
        source = f.read()

    parser = get_parser("json")
    tree = parser.parse(source)
    root = tree.root_node

    module = file_to_module(rel, "json")

    units: list = []
    call_sites: list = []   # JSON has no calls
    imports: list = []      # JSON has no imports

    # Module unit — always emit, even for arrays or primitives
    units.append(_make_unit(
        qn=module,
        node_type="module",
        name=module,
        file_rel=rel,
        node=root,
        module=module,
        parent_qn=None,
        signature=module,
        body_text=_value_preview(root, source, max_chars=300),
    ))

    # Find the top-level value inside the document node
    top_val = None
    for child in root.children:
        if child.type in ("object", "array", "string", "number", "true", "false", "null"):
            top_val = child
            break

    if top_val is not None and top_val.type == "object":
        seen_qns: set = set()
        _process_object(top_val, source, rel, module, module, depth=1,
                        units=units, seen_qns=seen_qns)

    # If root is an array, emit one unit per top-level object element (up to 20)
    elif top_val is not None and top_val.type == "array":
        obj_children = [c for c in top_val.children if c.type == "object"]
        for i, elem in enumerate(obj_children[:20]):
            qn = f"{module}[{i}]"
            preview = _value_preview(elem, source)
            units.append(_make_unit(
                qn=qn, node_type="json_object", name=f"[{i}]",
                file_rel=rel, node=elem, module=module, parent_qn=module,
                signature=f"[{i}]: " + "{ ... }",
                body_text=preview,
            ))

    return units, call_sites, imports
