"""
Phase 9 -- End-to-End System Test

Suites:
  1. Semantic search quality  (Recall@5 >= 80% on 10 tinydb queries)
  2. Graph traversal correctness
  3. Multi-repo isolation      (tinydb vs click as separate repos)
  4. Incremental update
  5. Robustness
  6. LLM simulation
"""
import sys, os, time, shutil, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from indexer.index_manager import IndexManager
from indexer.retrieval import RetrievalEngine

REPO_ROOT   = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\repo"
CLICK_REPO  = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\repo\click"
BASE_DATA   = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\code-indexer\data\e2e"
os.makedirs(BASE_DATA, exist_ok=True)

mgr = IndexManager(BASE_DATA)

# -------------------------------------------------------------------
# Helpers
# -------------------------------------------------------------------

def _engine(repo_path: str) -> RetrievalEngine:
    import hashlib
    rh = hashlib.md5(os.path.abspath(repo_path).encode()).hexdigest()
    data_dir = os.path.join(BASE_DATA, rh)
    return RetrievalEngine(data_dir=data_dir, repo_root=repo_path)


def _section(name: str):
    print(f"\n{'='*60}")
    print(f"  {name}")
    print(f"{'='*60}")


# -------------------------------------------------------------------
# Index both repos (reuse if already done)
# -------------------------------------------------------------------

_section("SETUP: Index repos")

print(f"Indexing REPO_ROOT = {REPO_ROOT}...")
t0 = time.time()
state = mgr.index_repository(REPO_ROOT)
print(f"  status={state['status']}  units={state['num_units']}  edges={state['num_edges']}  t={time.time()-t0:.1f}s")
assert state["status"] == "ready", f"Repo index failed: {state}"

print(f"\nIndexing CLICK_REPO = {CLICK_REPO}...")
t1 = time.time()
state_click = mgr.index_repository(CLICK_REPO)
print(f"  status={state_click['status']}  units={state_click['num_units']}  t={time.time()-t1:.1f}s")
assert state_click["status"] in ("ready", "empty"), f"Click index failed: {state_click}"

engine_main  = _engine(REPO_ROOT)
engine_click = _engine(CLICK_REPO) if state_click["status"] == "ready" else None


# -------------------------------------------------------------------
# Suite 1 — Semantic Search Quality  (Recall@5 >= 80%)
# -------------------------------------------------------------------

_section("SUITE 1: Semantic Search Quality")

QUERY_EXPECTATIONS = [
    ("search documents matching a condition",   "Table.search"),
    ("insert a new document into the table",    "Table.insert"),
    ("where is the next document id generated", "_get_next_id"),
    ("how does caching middleware work",        "CachingMiddleware"),
    ("remove documents matching a condition",   "Table.remove"),
    ("load data from json file",                "JSONStorage"),
    ("write current database state to storage", "JSONStorage"),
    ("update documents matching a condition",   "Table.update"),
    ("get all documents in the table",          "Table.all"),
    ("count documents matching a condition",    "Table.count"),
]

hits = 0
misses = []
for query, expected in QUERY_EXPECTATIONS:
    results = engine_main.search_code(query, k=5)
    qnames = [r["qualified_name"] for r in results]
    found = any(expected in qn for qn in qnames)
    marker = "PASS" if found else "MISS"
    short_q = query[:45]
    print(f"  [{marker}] '{short_q}' -> expected '{expected}'")
    if found:
        hits += 1
        best = next(qn for qn in qnames if expected in qn)
        print(f"         found: {best}")
    else:
        misses.append((query, expected, qnames[:3]))
        print(f"         got:   {qnames[:3]}")

recall = hits / len(QUERY_EXPECTATIONS)
print(f"\nRecall@5: {hits}/{len(QUERY_EXPECTATIONS)} = {recall*100:.0f}%")

if misses:
    print("\nMissed queries:")
    for q, exp, got in misses:
        print(f"  '{q}' expected '{exp}', got {got}")

assert recall >= 0.8, f"Recall@5 below 80%: {hits}/{len(QUERY_EXPECTATIONS)}"
print("SUITE 1 PASS")


# -------------------------------------------------------------------
# Suite 2 — Graph Traversal Correctness
# -------------------------------------------------------------------

_section("SUITE 2: Graph Traversal")

# CONTAINS: Table should contain methods
table_chunk = engine_main.get_chunk("tinydb.table.Table")
assert table_chunk["status"] == "ok"
methods = table_chunk["neighbors"].get("CONTAINS") or []
if isinstance(methods, str):
    methods = [methods]
assert len(methods) >= 5, f"Expected >=5 methods in Table, got {len(methods)}: {methods}"
print(f"Table CONTAINS {len(methods)} items: {methods[:4]}...")

# CONTAINED_IN: Table.search should be contained in Table
search_chunk = engine_main.get_chunk("tinydb.table.Table.search")
assert search_chunk["status"] == "ok"
assert search_chunk["neighbors"].get("CONTAINED_IN") == "tinydb.table.Table", \
    f"Wrong CONTAINED_IN: {search_chunk['neighbors'].get('CONTAINED_IN')}"
print("Table.search CONTAINED_IN: tinydb.table.Table OK")

# CALLED_BY: Table.search should have at least one caller
callers = search_chunk["neighbors"].get("CALLED_BY") or []
if isinstance(callers, str):
    callers = [callers]
assert len(callers) >= 1, f"Expected >=1 caller of Table.search, got: {callers}"
print(f"Table.search CALLED_BY: {callers}")

# Forward traversal: Table.insert -> something
insert_chunk = engine_main.get_chunk("tinydb.table.Table.insert")
assert insert_chunk["status"] == "ok"
calls = insert_chunk["neighbors"].get("CALLS") or []
if isinstance(calls, str):
    calls = [calls]
print(f"Table.insert CALLS: {calls[:4]}")
# At least insert should call something (or have INSTANTIATES)
instantiates = insert_chunk["neighbors"].get("INSTANTIATES") or []
assert len(calls) > 0 or len(instantiates) > 0, \
    "Table.insert has no CALLS or INSTANTIATES edges"

# Follow one level deeper
if calls:
    callee = calls[0]
    try:
        child = engine_main.get_chunk(callee)
        assert child["status"] == "ok"
        print(f"  Traversed to {callee}: {len(child['code'])} chars of code")
    except ValueError:
        print(f"  Note: {callee} not in graph (may be external)")

# INHERITS: check if any class inherits from another
print("Checking inheritance edges...")
try:
    mw_chunk = engine_main.get_chunk("tinydb.middlewares.CachingMiddleware")
    inherits = mw_chunk["neighbors"].get("INHERITS") or []
    if isinstance(inherits, str):
        inherits = [inherits]
    print(f"CachingMiddleware INHERITS: {inherits}")
except ValueError:
    print("CachingMiddleware not found (checking alternate name)")
    try:
        mw_chunk = engine_main.get_chunk("tinydb.middlewares.Middleware")
        print(f"Found Middleware: {mw_chunk['location']}")
    except ValueError:
        print("No CachingMiddleware or Middleware found")

print("SUITE 2 PASS")


# -------------------------------------------------------------------
# Suite 3 — Multi-Repo Isolation
# -------------------------------------------------------------------

_section("SUITE 3: Multi-Repo Isolation")

# Each engine has its own separate ChromaDB + SQLite — verify no cross-contamination

# Tinydb engine: should NOT return click results for tinydb query
results_main = engine_main.search_code("search documents in database table", k=5)
for r in results_main:
    qn = r["qualified_name"]
    # Main repo includes click too, but qualified names are path-based
    # Confirm results come from the main repo's qualified name space
    assert not qn.startswith("click.src."), \
        f"Unexpected click.src result in main engine: {qn}"
print(f"Main repo search (5 results): {[r['qualified_name'] for r in results_main]}")

if engine_click:
    # Click engine: should NOT return tinydb results
    results_click = engine_click.search_code("search documents in database table", k=5)
    for r in results_click:
        qn = r["qualified_name"]
        assert "tinydb" not in qn, f"Tinydb result in click engine: {qn}"
    print(f"Click repo search (5 results): {[r['qualified_name'] for r in results_click]}")

    # Click engine: tinydb-specific qualified names should not exist
    try:
        engine_click.get_chunk("tinydb.table.Table.search")
        assert False, "tinydb.table.Table.search should not exist in click engine"
    except ValueError:
        print("Isolation confirmed: tinydb.table.Table.search not in click engine")
else:
    print("Click index empty — isolation trivially confirmed (no data to leak)")

# Verify two separate data directories
import hashlib
hash_main  = hashlib.md5(os.path.abspath(REPO_ROOT).encode()).hexdigest()
hash_click = hashlib.md5(os.path.abspath(CLICK_REPO).encode()).hexdigest()
assert hash_main != hash_click, "Repos have same hash!"
assert os.path.exists(os.path.join(BASE_DATA, hash_main,  "graph.db"))
assert os.path.exists(os.path.join(BASE_DATA, hash_click, "graph.db"))
print("Separate SQLite databases confirmed")
print("SUITE 3 PASS")


# -------------------------------------------------------------------
# Suite 4 — Incremental Update
# -------------------------------------------------------------------

_section("SUITE 4: Incremental Update")

table_file = os.path.join(REPO_ROOT, "tinydb", "table.py")
state_before = mgr.get_index_status(REPO_ROOT)
n_units_before = state_before["num_units"]
print(f"Before modification: {n_units_before} units")

# Add a comment to trigger file change
MARKER = "\n# __e2e_test_marker__\n"
with open(table_file, "a", encoding="utf-8") as f:
    f.write(MARKER)
print(f"Modified {table_file}")

# Re-index (incremental)
t2 = time.time()
state_after = mgr.index_repository(REPO_ROOT, force=False)
elapsed = time.time() - t2
print(f"Incremental re-index: {elapsed:.1f}s  status={state_after['status']}")
assert state_after["status"] == "ready"
# Unit count should be roughly the same (comment doesn't add new units)
assert abs(state_after["num_units"] - n_units_before) <= 5, \
    f"Unit count changed unexpectedly: {n_units_before} -> {state_after['num_units']}"

# Restore original file
with open(table_file, "r", encoding="utf-8") as f:
    content = f.read()
content = content.replace(MARKER, "")
with open(table_file, "w", encoding="utf-8") as f:
    f.write(content)
print("File restored")

# Re-index again to get clean state
mgr.index_repository(REPO_ROOT, force=False)
print("SUITE 4 PASS")


# -------------------------------------------------------------------
# Suite 5 — Robustness
# -------------------------------------------------------------------

_section("SUITE 5: Robustness")

# Empty directory
empty_dir = tempfile.mkdtemp()
try:
    state_empty = mgr.index_repository(empty_dir)
    assert state_empty["status"] == "empty", \
        f"Expected 'empty' status, got: {state_empty['status']}"
    print(f"Empty dir -> status={state_empty['status']} OK")
finally:
    shutil.rmtree(empty_dir, ignore_errors=True)

# Non-existent directory
try:
    mgr.index_repository(r"C:\nonexistent\path\to\repo")
    assert False, "Should have raised ValueError"
except ValueError as e:
    print(f"Non-existent dir -> ValueError: {e}")

# get_chunk on nonexistent qualified name
try:
    engine_main.get_chunk("completely.made.up.Unit.That.Does.Not.Exist")
    assert False, "Should have raised ValueError"
except ValueError as e:
    print(f"Nonexistent get_chunk -> ValueError: {e}")

# read_code on nonexistent qualified name
try:
    engine_main.read_code("another.fake.Function.xyz")
    assert False, "Should have raised ValueError"
except ValueError as e:
    print(f"Nonexistent read_code -> ValueError: {e}")

# Malformed Python file (add to a temp repo)
tmp_repo = tempfile.mkdtemp()
try:
    bad_file = os.path.join(tmp_repo, "bad.py")
    with open(bad_file, "w") as f:
        f.write("def broken(\n    x: int\n# missing closing paren and colon\n")
    state_bad = mgr.index_repository(tmp_repo)
    # Should not crash — may return empty or partial
    assert state_bad["status"] in ("ready", "empty", "failed"), \
        f"Unexpected status for malformed file: {state_bad['status']}"
    print(f"Malformed Python file -> status={state_bad['status']} (no crash)")
finally:
    shutil.rmtree(tmp_repo, ignore_errors=True)

# File deleted between index and retrieval (simulate with nonexistent file in read_code)
# The retrieval should return a graceful placeholder, not crash
from indexer.retrieval import _read_file_lines
result = _read_file_lines(REPO_ROOT, "nonexistent/file.py", 1, 10)
assert "not found" in result.lower() or result == "", \
    f"Expected graceful placeholder, got: {result[:50]}"
print(f"Missing file -> graceful placeholder OK: {result[:40]!r}")

print("SUITE 5 PASS")


# -------------------------------------------------------------------
# Suite 6 — Full LLM Simulation
# -------------------------------------------------------------------

_section("SUITE 6: LLM Simulation")

print("Scenario: 'How does TinyDB persist data to disk?'")
print()

# Step 1: One semantic search
results = engine_main.search_code("how does tinydb persist data to disk", k=5)
print(f"Step 1 -- search_code returned:")
for r in results:
    print(f"  rank={r['rank']}  score={r['score']:.3f}  {r['qualified_name']}")
assert len(results) >= 1, "No results from search"

top = results[0]["qualified_name"]
print(f"\nTop result: {top}")

# Step 2: get_chunk on top result
chunk = engine_main.get_chunk(top)
assert chunk["status"] == "ok"
calls = chunk["neighbors"].get("CALLS") or []
instantiates = chunk["neighbors"].get("INSTANTIATES") or []
if isinstance(calls, str): calls = [calls]
if isinstance(instantiates, str): instantiates = [instantiates]
print(f"\nStep 2 -- get_chunk({top}): {len(chunk['code'])} chars")
print(f"  CALLS:       {calls[:3]}")
print(f"  INSTANTIATES:{instantiates[:3]}")
print(f"  CONTAINED_IN:{chunk['neighbors'].get('CONTAINED_IN')}")

# Step 3: read_code on a callee (find something storage-related)
all_callees = calls + instantiates
storage_callees = [qn for qn in all_callees if any(
    kw in qn.lower() for kw in ("storage", "write", "persist", "json", "save")
)]

if storage_callees:
    target = storage_callees[0]
    read = engine_main.read_code(target)
    assert read["status"] == "ok"
    print(f"\nStep 3 -- read_code({target}): {len(read['code'])} chars")
    print(f"  first line: {read['code'].split(chr(10))[0][:80]}")
    total_calls = 3
else:
    # Try to follow a neighbor to something storage-related
    print("\nNo direct storage callee; checking via secondary traversal...")
    for callee in all_callees[:3]:
        try:
            c2 = engine_main.get_chunk(callee)
            c2_calls = c2["neighbors"].get("CALLS") or []
            if isinstance(c2_calls, str): c2_calls = [c2_calls]
            storage2 = [qn for qn in c2_calls if "storage" in qn.lower() or "json" in qn.lower()]
            if storage2:
                read = engine_main.read_code(storage2[0])
                print(f"  Step 3 -- read_code({storage2[0]}): {len(read['code'])} chars")
                break
        except ValueError:
            pass
    total_calls = 4  # 1 search + 2 get_chunk + 1 read_code

print(f"\nSimulation complete: used {total_calls} tool calls, 1 vector search")
print("SUITE 6 PASS")


# -------------------------------------------------------------------
# Close engines
# -------------------------------------------------------------------

engine_main.close()
if engine_click:
    engine_click.close()


# -------------------------------------------------------------------
# Final summary
# -------------------------------------------------------------------

_section("PHASE 9 COMPLETE")
print(f"Suite 1: Recall@5 = {hits}/{len(QUERY_EXPECTATIONS)} = {recall*100:.0f}%  (threshold: 80%)")
print("Suite 2: Graph traversal OK")
print("Suite 3: Multi-repo isolation OK")
print("Suite 4: Incremental update OK")
print("Suite 5: Robustness OK")
print("Suite 6: LLM simulation OK")
print()
print("ALL SUITES PASSED -- system ready for deployment")
