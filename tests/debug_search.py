import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from indexer.discovery import discover_repo
from indexer.extractor import extract_repo
from indexer.graph_builder import build_graph
from indexer.chunker import build_chunks, count_tokens

TINYDB_PATH = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\repo"
DATA_DIR = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\code-indexer\data\test_chunker"

# Use already-built graph
graph_db = os.path.join(DATA_DIR, "graph.db")
units, call_sites, import_maps = extract_repo(TINYDB_PATH)
chunks = build_chunks(DATA_DIR, units, graph_db)

# Find Table.search related
print("Table.search related chunks:")
for c in chunks:
    if "Table.search" in c["chunk_id"]:
        print(f"  {c['chunk_id']} tokens={count_tokens(c['chunk_text'])} is_sub={c['is_sub_chunk']}")

# Check if it was property-grouped or dropped
search_unit = next((u for u in units if u["qualified_name"] == "tinydb.table.Table.search"), None)
if search_unit:
    print(f"\nTable.search body_text tokens: {count_tokens(search_unit['body_text'])}")
    print(f"node_type: {search_unit['node_type']}")
    print(f"decorators: {search_unit['decorators']}")
else:
    print("Table.search not found in units!")

# Check all tinydb Table method chunks
print("\nAll tinydb.table.Table.* chunks (first 20):")
for c in chunks:
    if c["chunk_id"].startswith("tinydb.table.Table."):
        print(f"  {c['chunk_id']}")
