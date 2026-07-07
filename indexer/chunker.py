import os
import re
import json
import sqlite3

from tree_sitter import Language, Parser
import tree_sitter_python as tspython
from transformers import AutoTokenizer

MODEL_NAME = "flax-sentence-embeddings/st-codesearch-distilroberta-base"
TOKEN_LIMIT = 512
CLASS_HEADER_BUDGET = 80
SUB_CHUNK_OVERLAP = 50
LONG_STRING_MIN_TOKENS = 20

_TOKENIZER = None
_PARSER = None


def _get_tokenizer():
    global _TOKENIZER
    if _TOKENIZER is None:
        _TOKENIZER = AutoTokenizer.from_pretrained(MODEL_NAME)
    return _TOKENIZER


def _get_parser() -> Parser:
    global _PARSER
    if _PARSER is None:
        _PARSER = Parser(Language(tspython.language()))
    return _PARSER


def count_tokens(text: str) -> int:
    tok = _get_tokenizer()
    return len(tok.encode(text, add_special_tokens=True))


# ---------------------------------------------------------------------------
# String literal replacement
# ---------------------------------------------------------------------------

def _replace_long_strings(text: str) -> str:
    def replace_triple_double(m):
        inner = m.group(2)
        if count_tokens(inner) >= LONG_STRING_MIN_TOKENS:
            return '"""<string_literal>"""'
        return m.group(0)

    def replace_triple_single(m):
        inner = m.group(2)
        if count_tokens(inner) >= LONG_STRING_MIN_TOKENS:
            return "'''<string_literal>'''"
        return m.group(0)

    text = re.sub(r'(""")(.*?)(""")', replace_triple_double, text, flags=re.DOTALL)
    text = re.sub(r"(''')(.*?)(''')", replace_triple_single, text, flags=re.DOTALL)
    return text


# ---------------------------------------------------------------------------
# Property grouping
# ---------------------------------------------------------------------------

def _group_properties(units: list[dict]) -> list[dict]:
    getters: dict[str, dict] = {}
    extra_property_qns: set[str] = set()

    for unit in units:
        if unit["node_type"] != "property":
            continue
        decs = unit.get("decorators", [])
        is_setter = any(d.endswith(".setter") for d in decs)
        is_deleter = any(d.endswith(".deleter") for d in decs)
        if is_setter or is_deleter:
            continue
        # This is a getter
        key = (unit.get("parent_class"), unit["name"])
        getters[key] = unit

    for unit in units:
        if unit["node_type"] != "property":
            continue
        decs = unit.get("decorators", [])
        is_setter = any(d.endswith(".setter") for d in decs)
        is_deleter = any(d.endswith(".deleter") for d in decs)
        if not (is_setter or is_deleter):
            continue
        key = (unit.get("parent_class"), unit["name"])
        if key in getters:
            getter = getters[key]
            getter["body_text"] = getter["body_text"] + "\n\n" + unit["body_text"]
            getter["end_line"] = max(getter["end_line"], unit["end_line"])
            extra_property_qns.add(unit["qualified_name"])

    return [u for u in units if u["qualified_name"] not in extra_property_qns]


# ---------------------------------------------------------------------------
# Class header builder
# ---------------------------------------------------------------------------

def _build_class_header(parent_class_qn: str, unit_by_name: dict[str, dict]) -> str:
    parent = unit_by_name.get(parent_class_qn)
    if parent is None:
        return ""

    body = parent.get("body_text", "")
    lines = body.split("\n")

    # First line: class declaration
    header_lines = [lines[0]]

    # Docstring (first line only)
    if parent.get("docstring"):
        first_doc_line = parent["docstring"].split("\n")[0].strip()
        if first_doc_line:
            header_lines.append(f'    """{first_doc_line}"""')

    # Class-level attribute annotations
    # Scan body for annotations up to first def/class
    in_class_body = False
    for line in lines[1:]:
        stripped = stripped_line = line.strip()
        if stripped.startswith("def ") or stripped.startswith("async def ") or stripped.startswith("class "):
            break
        if stripped.startswith("@"):
            break
        # Attribute annotation: name: Type or name: Type = value
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*:", stripped):
            header_lines.append("    " + stripped)
            cur_text = "\n".join(header_lines)
            if count_tokens(cur_text) >= CLASS_HEADER_BUDGET:
                header_lines.append("    # ... more fields")
                break

    return "\n".join(header_lines)


# ---------------------------------------------------------------------------
# Sub-chunking
# ---------------------------------------------------------------------------

def _get_statement_boundaries(body_text: str) -> list[int]:
    """Return list of character positions of statement-end boundaries in body_text."""
    parser = _get_parser()
    source = body_text.encode("utf-8")
    tree = parser.parse(source)

    boundaries = []
    root = tree.root_node

    # Find the block (function body) or just use top-level children
    def find_block(node):
        if node.type in ("block", "module"):
            return node
        for child in node.children:
            result = find_block(child)
            if result:
                return result
        return None

    block = find_block(root)
    if block:
        for stmt in block.children:
            if stmt.type not in ("{", "}", ":", "\n", "comment"):
                boundaries.append(stmt.end_byte)

    return boundaries


def _find_overlap_start_char(window_text: str, overlap_tokens: int) -> int:
    """Return char position in window_text where last overlap_tokens tokens begin."""
    tok = _get_tokenizer()
    enc = tok(window_text, add_special_tokens=False, return_offsets_mapping=True)
    offsets = enc["offset_mapping"]
    if len(offsets) <= overlap_tokens:
        return 0
    return offsets[-overlap_tokens][0]


def _sub_chunk(
    parent_unit: dict,
    chunk_text: str,
    conn: sqlite3.Connection,
    known_units: dict[str, int],
    chunk_records: list[dict],
):
    # Find statement boundaries in body_text mapped to chunk_text char positions
    body_text = parent_unit.get("body_text", chunk_text)
    header_end = chunk_text.find(body_text)
    if header_end == -1:
        header_end = 0

    stmt_boundaries_in_body = _get_statement_boundaries(body_text)
    stmt_boundaries = sorted(set(
        [header_end + b for b in stmt_boundaries_in_body] + [len(chunk_text)]
    ))

    def best_end_char(start_char: int) -> int:
        """
        Find the best end character position for a window starting at start_char.
        Finds the latest statement boundary such that count_tokens(window) <= TOKEN_LIMIT.
        Falls back to a bisection cut if no boundary works.
        """
        best = start_char
        for boundary in stmt_boundaries:
            if boundary <= start_char:
                continue
            candidate = chunk_text[start_char:boundary]
            if count_tokens(candidate) <= TOKEN_LIMIT:
                best = boundary
            else:
                break  # boundaries are sorted; no point trying further

        if best == start_char:
            # No statement boundary fits. Binary search for the largest safe char position.
            lo, hi = start_char, len(chunk_text)
            while lo < hi - 1:
                mid = (lo + hi) // 2
                if count_tokens(chunk_text[start_char:mid]) <= TOKEN_LIMIT:
                    lo = mid
                else:
                    hi = mid
            best = max(lo, start_char + 1)  # always make progress

        return best

    windows: list[str] = []
    start_char = 0

    while start_char < len(chunk_text):
        end_char = best_end_char(start_char)
        window_text = chunk_text[start_char:end_char]
        if window_text.strip():
            windows.append(window_text)

        if end_char >= len(chunk_text):
            break

        # Overlap: go back SUB_CHUNK_OVERLAP tokens from end of current window
        overlap_start = _find_overlap_start_char(window_text, SUB_CHUNK_OVERLAP)
        next_char = start_char + overlap_start
        if next_char <= start_char:
            next_char = end_char  # no overlap; just continue
        start_char = next_char

    parent_qn = parent_unit["qualified_name"]
    parent_id = known_units.get(parent_qn)

    prev_sub_id = None

    for i, window_text in enumerate(windows):
        sub_qn = f"{parent_qn}#{i}"

        # Estimate line range from window text
        try:
            conn.execute("""
                INSERT OR IGNORE INTO nodes
                (qualified_name, node_type, file_path, start_line, end_line, module,
                 parent_class, is_test, docstring, has_dynamic_dispatch)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (
                sub_qn,
                f"{parent_unit['node_type']}_chunk",
                parent_unit["file"],
                parent_unit["start_line"],
                parent_unit["end_line"],
                parent_unit["module"],
                parent_unit.get("parent_class"),
                1 if parent_unit.get("is_test") else 0,
                None,
                0,
            ))
            sub_id = conn.execute(
                "SELECT id FROM nodes WHERE qualified_name=?", (sub_qn,)
            ).fetchone()
            if sub_id is None:
                continue
            sub_id = sub_id[0]
            known_units[sub_qn] = sub_id

            if parent_id is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO edges (from_id, to_id, edge_type) VALUES (?,?,?)",
                    (sub_id, parent_id, "PART_OF")
                )
            if prev_sub_id is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO edges (from_id, to_id, edge_type) VALUES (?,?,?)",
                    (prev_sub_id, sub_id, "NEXT")
                )
                conn.execute(
                    "INSERT OR IGNORE INTO edges (from_id, to_id, edge_type) VALUES (?,?,?)",
                    (sub_id, prev_sub_id, "PREV")
                )
            prev_sub_id = sub_id
        except Exception:
            pass

        chunk_records.append({
            "chunk_id": sub_qn,
            "parent_qn": parent_qn,
            "chunk_index": i,
            "chunk_text": window_text,
            "file_path": parent_unit["file"],
            "start_line": parent_unit["start_line"],
            "end_line": parent_unit["end_line"],
            "node_type": parent_unit["node_type"],
            "is_sub_chunk": True,
            "is_test": parent_unit.get("is_test", False),
            "module": parent_unit["module"],
        })

    if windows:
        conn.commit()


# ---------------------------------------------------------------------------
# Chunk assembly by node_type
# ---------------------------------------------------------------------------

def _assemble_chunk(unit: dict, unit_by_name: dict[str, dict], conn: sqlite3.Connection) -> str:
    qn = unit["qualified_name"]
    nt = unit["node_type"]
    loc = f"{unit['file']}:{unit['start_line']}-{unit['end_line']}"
    header = f"# {qn}\n# {nt} | {loc}\n"

    body_text = _replace_long_strings(unit.get("body_text", ""))

    if nt in ("method", "static_method", "class_method", "constructor", "destructor",
               "abstract_method", "async_method", "operator_overload", "generator", "property"):
        parent_class = unit.get("parent_class")
        if parent_class:
            class_header = _build_class_header(parent_class, unit_by_name)
            if class_header:
                return f"{header}\n{class_header}\n# ---\n{body_text}"
        return f"{header}\n{body_text}"

    elif nt in ("function", "async_function", "inner_function", "lambda_assignment"):
        return f"{header}\n{body_text}"

    elif nt in ("class", "abstract_class", "nested_class"):
        return _assemble_class_skeleton(unit, unit_by_name, conn, header)

    else:
        return f"{header}\n{body_text}"


def _assemble_class_skeleton(
    unit: dict,
    unit_by_name: dict[str, dict],
    conn: sqlite3.Connection,
    header: str,
) -> str:
    body_lines = unit.get("body_text", "").split("\n")
    class_decl = body_lines[0] if body_lines else f"class {unit['name']}:"

    lines = [header, "", class_decl]

    # Docstring
    if unit.get("docstring"):
        lines.append(f'    """{unit["docstring"]}"""')

    # Class-level attributes (up to first def/class)
    for line in body_lines[1:]:
        stripped = line.strip()
        if stripped.startswith("def ") or stripped.startswith("async def ") or stripped.startswith("class ") or stripped.startswith("@"):
            break
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*:", stripped) and "def " not in stripped:
            lines.append("    " + stripped)

    # Method stubs from graph
    if conn is not None:
        try:
            uid = conn.execute(
                "SELECT id FROM nodes WHERE qualified_name=?", (unit["qualified_name"],)
            ).fetchone()
            if uid:
                methods = conn.execute(
                    """SELECT n.qualified_name, n.node_type FROM edges e
                       JOIN nodes n ON e.to_id = n.id
                       WHERE e.from_id=? AND e.edge_type='CONTAINS'
                       AND n.node_type NOT IN ('class','abstract_class','nested_class','module')
                       ORDER BY n.start_line""",
                    (uid[0],)
                ).fetchall()
                for m in methods:
                    munit = unit_by_name.get(m[0])
                    if munit:
                        sig = munit.get("signature") or "(self)"
                        lines.append(f"    def {munit['name']}{sig}: ...")
        except Exception:
            pass

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_chunks(
    data_dir: str,
    units: list[dict],
    graph_db_path: str,
) -> list[dict]:
    conn = sqlite3.connect(graph_db_path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")

    # Pre-build lookup
    unit_by_name: dict[str, dict] = {u["qualified_name"]: u for u in units}

    # Known units from graph (for sub-chunk node insertion)
    known_units: dict[str, int] = {}
    for row in conn.execute("SELECT qualified_name, id FROM nodes"):
        known_units[row[0]] = row[1]

    # Group properties
    filtered_units = _group_properties(
        [u for u in units if u["node_type"] != "module"]
    )

    chunk_records: list[dict] = []

    for unit in filtered_units:
        chunk_text = _assemble_chunk(unit, unit_by_name, conn)
        n_tokens = count_tokens(chunk_text)

        if n_tokens <= TOKEN_LIMIT:
            chunk_records.append({
                "chunk_id": unit["qualified_name"],
                "parent_qn": unit["qualified_name"],
                "chunk_index": 0,
                "chunk_text": chunk_text,
                "file_path": unit["file"],
                "start_line": unit["start_line"],
                "end_line": unit["end_line"],
                "node_type": unit["node_type"],
                "is_sub_chunk": False,
                "is_test": unit.get("is_test", False),
                "module": unit["module"],
            })
        else:
            _sub_chunk(unit, chunk_text, conn, known_units, chunk_records)

    conn.close()

    # Save chunk_index.json
    os.makedirs(data_dir, exist_ok=True)
    tmp_path = os.path.join(data_dir, "chunk_index.json.tmp")
    out_path = os.path.join(data_dir, "chunk_index.json")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(chunk_records, f, indent=2)
    os.replace(tmp_path, out_path)

    return chunk_records
