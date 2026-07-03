import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from indexer.index_manager import IndexManager

TINYDB_PATH = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\repo"
BASE_DATA = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\code-indexer\data\test_mgr"

mgr = IndexManager(BASE_DATA)

# Full index
print("Running full index...")
t0 = time.time()
state = mgr.index_repository(TINYDB_PATH)
elapsed = time.time() - t0
print(f"  Done in {elapsed:.1f}s")
print(f"  status={state['status']}, units={state['num_units']}, edges={state['num_edges']}, indexed={state['num_indexed']}")

assert state["status"] == "ready", f"Expected ready, got {state['status']}"
assert state["num_units"] >= 100, f"Expected >=100 units, got {state['num_units']}"
assert state["num_edges"] >= 50, f"Expected >=50 edges, got {state['num_edges']}"
assert state["num_indexed"] >= 100, f"Expected >=100 indexed, got {state['num_indexed']}"
assert "indexed_at" in state
assert len(state["file_checksums"]) >= 5

# Incremental: no changes -> returns immediately
print("\nRunning incremental (no changes)...")
t1 = time.time()
state2 = mgr.index_repository(TINYDB_PATH)
elapsed2 = time.time() - t1
print(f"  Done in {elapsed2:.3f}s")
assert state2["status"] == "ready"
assert elapsed2 < 5.0, f"Incremental with no changes took {elapsed2:.1f}s (expected < 5s)"

# Status check
status = mgr.get_index_status(TINYDB_PATH)
assert status["status"] == "ready"
print(f"\nStatus check: {status['status']}")

# List all
repos = mgr.get_index_status()
assert isinstance(repos, list)
assert any(r.get("repo_path") == os.path.abspath(TINYDB_PATH) for r in repos)
print(f"Listed repos: {len(repos)}")

print(f"\nPASS -- full index in {elapsed:.1f}s, incremental in {elapsed2:.3f}s")
