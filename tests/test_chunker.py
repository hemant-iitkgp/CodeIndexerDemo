import sys, os, json, sqlite3, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from indexer.discovery import discover_repo
from indexer.extractor import extract_repo
from indexer.graph_builder import build_graph
from indexer.chunker import build_chunks, count_tokens

TINYDB_PATH = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\repo"
DATA_DIR = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\code-indexer\data\test_chunker"
os.makedirs(DATA_DIR, exist_ok=True)

print("Extracting and building graph...")
t0 = time.time()
checksums = discover_repo(TINYDB_PATH)
units, call_sites, import_maps = extract_repo(TINYDB_PATH, checksums)
graph_db = build_graph(DATA_DIR, units, call_sites, import_maps, TINYDB_PATH)
print(f"  Done in {time.time()-t0:.1f}s")

print("Building chunks...")
t1 = time.time()
chunks = build_chunks(DATA_DIR, units, graph_db)
print(f"  Done in {time.time()-t1:.1f}s -> {len(chunks)} chunks")

# No chunk exceeds 512 tokens
oversized = []
for chunk in chunks:
    n = count_tokens(chunk["chunk_text"])
    if n > 512:
        oversized.append((chunk["chunk_id"], n))

if oversized:
    print(f"OVERSIZED CHUNKS ({len(oversized)}):")
    for cid, n in oversized[:5]:
        print(f"  {cid}: {n} tokens")
    assert False, f"{len(oversized)} chunks exceed 512 tokens"

# Module nodes are not chunked
for chunk in chunks:
    assert chunk["node_type"] != "module", f"Module node chunked: {chunk['chunk_id']}"

# Sub-chunks have #N suffix
sub_chunks = [c for c in chunks if c["is_sub_chunk"]]
for sc in sub_chunks:
    assert "#" in sc["chunk_id"], f"Sub-chunk missing #N: {sc['chunk_id']}"
print(f"Sub-chunks: {len(sub_chunks)}")

# Sub-chunks have PART_OF edges in graph.db
if sub_chunks:
    conn = sqlite3.connect(graph_db)
    conn.row_factory = sqlite3.Row
    for sc in sub_chunks[:3]:
        result = conn.execute(
            "SELECT COUNT(*) FROM edges e "
            "JOIN nodes n ON e.from_id = n.id "
            "WHERE n.qualified_name = ? AND e.edge_type = 'PART_OF'",
            (sc["chunk_id"],)
        ).fetchone()[0]
        assert result > 0, f"PART_OF edge missing for sub-chunk {sc['chunk_id']}"
    conn.close()
    print("PART_OF edges verified for sub-chunks")

# Class skeleton chunks have method stubs
class_chunks = [c for c in chunks if "class" in c["node_type"] and not c["is_sub_chunk"]]
print(f"Class skeleton chunks: {len(class_chunks)}")
for cc in class_chunks[:3]:
    if "def " in cc["chunk_text"]:
        assert "..." in cc["chunk_text"], \
            f"Class chunk has full method body: {cc['chunk_id']}\n{cc['chunk_text'][:300]}"

# Method chunks have class header (# --- separator or class declaration)
method_chunks = [c for c in chunks if c["node_type"] == "method" and not c["is_sub_chunk"]]
print(f"Method chunks: {len(method_chunks)}")
headers_present = sum(
    1 for mc in method_chunks
    if "# ---" in mc["chunk_text"] or "class " in mc["chunk_text"]
)
print(f"  {headers_present}/{len(method_chunks)} have class header")
assert headers_present > len(method_chunks) * 0.5, \
    f"Too few method chunks with class header: {headers_present}/{len(method_chunks)}"

# Spot-check Table.search chunk (may be sub-chunked)
search_chunks = [c for c in chunks if c["chunk_id"].startswith("tinydb.table.Table.search")]
assert len(search_chunks) > 0, "No chunk for tinydb.table.Table.search"
search_chunk = search_chunks[0]
print(f"\nTable.search chunk ({count_tokens(search_chunk['chunk_text'])} tokens, is_sub={search_chunk['is_sub_chunk']}):")
print(search_chunk["chunk_text"][:400])

# chunk_index.json exists
assert os.path.exists(os.path.join(DATA_DIR, "chunk_index.json"))

print(f"\nPASS -- {len(chunks)} chunks ({len(sub_chunks)} sub-chunks), none over 512 tokens")
