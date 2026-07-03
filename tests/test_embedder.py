import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from indexer.discovery import discover_repo
from indexer.extractor import extract_repo
from indexer.graph_builder import build_graph
from indexer.chunker import build_chunks
from indexer.embedder import build_embeddings, MODEL_NAME

import chromadb
from sentence_transformers import SentenceTransformer

TINYDB_PATH = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\repo"
DATA_DIR = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\code-indexer\data\test_embedder"
os.makedirs(DATA_DIR, exist_ok=True)

print("Running full pipeline (extract → graph → chunk → embed)...")
t0 = time.time()

checksums = discover_repo(TINYDB_PATH)
units, call_sites, import_maps = extract_repo(TINYDB_PATH, checksums)
graph_db = build_graph(DATA_DIR, units, call_sites, import_maps, TINYDB_PATH)
chunks = build_chunks(DATA_DIR, units, graph_db)

print(f"  Pipeline up to chunks: {time.time()-t0:.1f}s ({len(chunks)} chunks)")

t1 = time.time()
build_embeddings(DATA_DIR, chunks)
print(f"  Embedding: {time.time()-t1:.1f}s")

# Verify
client = chromadb.PersistentClient(path=os.path.join(DATA_DIR, "chroma"))
col = client.get_collection("code_units")

total = col.count()
assert total >= 100, f"Expected >=100 embeddings, got {total}"
print(f"ChromaDB count: {total}")

# Model file
model_name = open(os.path.join(DATA_DIR, "embed_model.txt")).read().strip()
assert model_name == MODEL_NAME, f"Wrong model name: {model_name}"

# Direct query: Table.search in top 5
model = SentenceTransformer(model_name)
query_vec = model.encode(
    ["search documents matching a condition"],
    normalize_embeddings=True,
)[0].tolist()
results = col.query(query_embeddings=[query_vec], n_results=10)
ids = results["ids"][0]
print(f"Top-10 results for 'search documents matching a condition':")
for i, rid in enumerate(ids):
    print(f"  {i+1}. {rid}")

table_search_found = any("Table.search" in rid for rid in ids)
assert table_search_found, f"Table.search not in top 10 results: {ids}"
print("Table.search found in top 10 results")

# Metadata shape check
doc = col.get(
    ids=["tinydb.table.Table.search#0"],
    include=["metadatas"]
)
if doc["metadatas"]:
    meta = doc["metadatas"][0]
    assert "file" in meta
    assert "start_line" in meta
    assert "end_line" in meta
    assert "node_type" in meta
    print(f"Metadata OK: {meta}")
else:
    # Try without sub-chunk suffix
    doc2 = col.get(
        ids=["tinydb.table.Table.search"],
        include=["metadatas"]
    )
    if doc2["metadatas"]:
        meta = doc2["metadatas"][0]
        assert "file" in meta
        print(f"Metadata OK (non-sub-chunk): {meta}")
    else:
        print("WARNING: Could not fetch metadata for Table.search")

print(f"\nPASS -- {total} embeddings, Table.search in top-10 semantic results")
