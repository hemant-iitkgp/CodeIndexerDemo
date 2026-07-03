import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from indexer.retrieval import RetrievalEngine

TINYDB_PATH = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\repo"
# Use the data dir from Phase 6 test (already fully indexed)
DATA_DIR = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\code-indexer\data\test_mgr"
# Get the hash subdirectory
import hashlib
repo_hash = hashlib.md5(os.path.abspath(TINYDB_PATH).encode()).hexdigest()
DATA_DIR = os.path.join(DATA_DIR, repo_hash)

print(f"Using data dir: {DATA_DIR}")

engine = RetrievalEngine(data_dir=DATA_DIR, repo_root=TINYDB_PATH)

# ---- search_code ----
print("\n--- search_code ---")
results = engine.search_code("search documents matching a condition", k=5)
assert len(results) == 5, f"Expected 5 results, got {len(results)}"
for r in results:
    print(f"  #{r['rank']} score={r['score']:.3f} {r['qualified_name']}")
    assert "qualified_name" in r
    assert "score" in r
    assert "node_type" in r
    assert "file" in r
    assert "start_line" in r

table_search_found = any("Table.search" in r["qualified_name"] for r in results)
assert table_search_found, f"Table.search not in results: {[r['qualified_name'] for r in results]}"
print("Table.search found in search_code results")

# ---- get_chunk ----
print("\n--- get_chunk ---")
chunk = engine.get_chunk("tinydb.table.Table")
assert chunk["status"] == "ok"
assert "code" in chunk
assert "neighbors" in chunk
assert chunk["code"].strip(), "Empty code"
assert "tinydb/table.py" in chunk["location"]["file"]
print(f"  location: {chunk['location']}")
print(f"  code[:100]: {chunk['code'][:100]}")
print(f"  neighbors keys: {list(chunk['neighbors'].keys())}")

# Spot-check neighbors: Table should CONTAIN Table.search
contains = chunk["neighbors"].get("CONTAINS")
assert contains is not None, "Table has no CONTAINS neighbors"
contains_list = [contains] if isinstance(contains, str) else contains
assert any("Table.search" in c or "Table.get" in c or "search" in c.lower() for c in contains_list), \
    f"Table.search not in CONTAINS: {contains_list[:5]}"
print(f"  CONTAINS sample: {contains_list[:3]}")

# get_chunk for Table.search
chunk2 = engine.get_chunk("tinydb.table.Table.search")
assert chunk2["status"] == "ok"
assert "def search" in chunk2["code"]
assert chunk2["neighbors"].get("CONTAINED_IN") == "tinydb.table.Table"
print(f"\nTable.search CONTAINED_IN: {chunk2['neighbors']['CONTAINED_IN']}")

# ---- read_code ----
print("\n--- read_code ---")
code_result = engine.read_code("tinydb.table.Table.search")
assert code_result["status"] == "ok"
assert "def search" in code_result["code"]
assert "code" in code_result
assert "neighbors" not in code_result  # read_code has no graph traversal
print(f"  read_code code[:100]: {code_result['code'][:100]}")

# ---- Error cases ----
try:
    engine.get_chunk("nonexistent.qualified.name")
    assert False, "Should have raised ValueError"
except ValueError as e:
    print(f"\nError case get_chunk: {e}")

try:
    engine.read_code("nonexistent.qualified.name")
    assert False, "Should have raised ValueError"
except ValueError as e:
    print(f"Error case read_code: {e}")

engine.close()
print("\nPASS -- search_code, get_chunk, read_code all work correctly")
