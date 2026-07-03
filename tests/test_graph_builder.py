import sys, os, sqlite3, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from indexer.discovery import discover_repo
from indexer.extractor import extract_repo
from indexer.graph_builder import build_graph

TINYDB_PATH = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\repo"
DATA_DIR = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\code-indexer\data\test_graph"
os.makedirs(DATA_DIR, exist_ok=True)

print("Extracting...")
t0 = time.time()
checksums = discover_repo(TINYDB_PATH)
units, call_sites, import_maps = extract_repo(TINYDB_PATH, checksums)
print(f"  {len(units)} units, {len(call_sites)} call sites — {time.time()-t0:.1f}s")

print("Building graph...")
t1 = time.time()
graph_db = build_graph(DATA_DIR, units, call_sites, import_maps, TINYDB_PATH)
print(f"  Done in {time.time()-t1:.1f}s -> {graph_db}")

conn = sqlite3.connect(graph_db)
conn.row_factory = sqlite3.Row

# Node count
node_count = conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
assert node_count >= 100, f"Expected >=100 nodes, got {node_count}"
print(f"Nodes: {node_count}")

# Edge count
edge_count = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
assert edge_count >= 50, f"Expected >=50 edges, got {edge_count}"
print(f"Edges: {edge_count}")

# Edge type distribution
for row in conn.execute("SELECT edge_type, COUNT(*) as n FROM edges GROUP BY edge_type ORDER BY n DESC"):
    print(f"  {row['edge_type']:20s}: {row['n']}")

# CONTAINS edges exist
contains_count = conn.execute("SELECT COUNT(*) FROM edges WHERE edge_type='CONTAINS'").fetchone()[0]
assert contains_count >= 20, f"Expected >=20 CONTAINS edges, got {contains_count}"

# CALLS edges exist
calls_count = conn.execute("SELECT COUNT(*) FROM edges WHERE edge_type='CALLS'").fetchone()[0]
assert calls_count >= 10, f"Expected >=10 CALLS edges, got {calls_count}"

# Indexes exist
indexes = [row[1] for row in conn.execute("PRAGMA index_list(edges)")]
print(f"Indexes on edges: {indexes}")
assert "idx_from" in indexes, "idx_from index missing"
assert "idx_to" in indexes, "idx_to index missing"

# Spot-check: Table CONTAINS Table.search
table_row = conn.execute(
    "SELECT id FROM nodes WHERE qualified_name='tinydb.table.Table'"
).fetchone()
assert table_row is not None, "Node tinydb.table.Table not found"
table_id = table_row["id"]

search_row = conn.execute(
    "SELECT id FROM nodes WHERE qualified_name='tinydb.table.Table.search'"
).fetchone()
assert search_row is not None, "Node tinydb.table.Table.search not found"
search_id = search_row["id"]

edge = conn.execute(
    "SELECT 1 FROM edges WHERE from_id=? AND to_id=? AND edge_type='CONTAINS'",
    (table_id, search_id)
).fetchone()
assert edge is not None, "CONTAINS edge Table→Table.search not found"
print("CONTAINS: Table->Table.search OK")

# Backward query: what calls Table.search?
callers = conn.execute(
    "SELECT n.qualified_name FROM edges e JOIN nodes n ON e.from_id=n.id "
    "WHERE e.to_id=? AND e.edge_type='CALLS'",
    (search_id,)
).fetchall()
caller_names = {row["qualified_name"] for row in callers}
print(f"Callers of Table.search: {caller_names}")
assert len(caller_names) > 0, "No callers found for Table.search"

# No self-edges
self_edges = conn.execute("SELECT COUNT(*) FROM edges WHERE from_id=to_id").fetchone()[0]
assert self_edges == 0, f"Self-edges found: {self_edges}"

# No dangling references
dangling = conn.execute("""
    SELECT COUNT(*) FROM edges e
    LEFT JOIN nodes n ON e.from_id = n.id
    WHERE n.id IS NULL
""").fetchone()[0]
assert dangling == 0, f"Dangling from_id references: {dangling}"

conn.close()
print(f"\nPASS — {node_count} nodes, {edge_count} edges")
