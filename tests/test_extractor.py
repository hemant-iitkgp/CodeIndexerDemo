import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from indexer.extractor import extract_repo

TINYDB_PATH = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\repo"

print("Extracting repo (this may take a moment)...")
units, call_sites, import_maps = extract_repo(TINYDB_PATH)

# Count (exclude module nodes)
non_module = [u for u in units if u["node_type"] != "module"]
module_nodes = [u for u in units if u["node_type"] == "module"]
print(f"Extracted {len(units)} total units ({len(non_module)} non-module, {len(module_nodes)} modules)")

assert len(non_module) >= 100, f"Expected >=100 units, got {len(non_module)}"

# Every unit has required fields
required = {
    "qualified_name", "node_type", "name", "file", "start_line", "end_line",
    "module", "parent_class", "signature", "docstring", "body_text",
    "decorators", "is_test", "is_async", "has_dynamic_dispatch",
}
for u in units:
    missing = required - set(u.keys())
    assert not missing, f"Missing fields in {u['qualified_name']}: {missing}"

# No empty body_text (except module nodes)
for u in units:
    if u["node_type"] != "module":
        assert u["body_text"].strip(), f"Empty body_text: {u['qualified_name']}"

# All file paths are relative with forward slashes
for u in units:
    assert "\\" not in u["file"], f"Backslash in file: {u['file']}"
    assert not u["file"].startswith("/"), f"Abs path: {u['file']}"

# No @overload stubs
for u in units:
    if u.get("decorators") == ["overload"]:
        assert False, f"@overload stub included: {u['qualified_name']}"

# Spot-check: Table.search
tinydb_units = [u for u in units if u["file"].startswith("tinydb/")]
print(f"tinydb/ units: {len(tinydb_units)} total, {len([u for u in tinydb_units if u['node_type'] != 'module'])} non-module")

search = next((u for u in units if u["qualified_name"] == "tinydb.table.Table.search"), None)
assert search is not None, "tinydb.table.Table.search not found"
assert search["node_type"] == "method", f"Expected method, got {search['node_type']}"
assert search["parent_class"] == "tinydb.table.Table", f"Wrong parent: {search['parent_class']}"
assert isinstance(search["start_line"], int)
assert isinstance(search["end_line"], int)
assert search["end_line"] > search["start_line"]
assert "def search" in search["body_text"]

# Spot-check: module node exists for table.py
table_module = next((u for u in units if u["qualified_name"] == "tinydb.table"), None)
assert table_module is not None, "Module node tinydb.table not found"
assert table_module["node_type"] == "module"

# call_sites populated
assert len(call_sites) > 0, "No call sites extracted"
print(f"Call sites: {len(call_sites)}")

# import_maps populated
assert len(import_maps) > 0, "No import maps extracted"
assert "tinydb/table.py" in import_maps, "tinydb/table.py not in import_maps"

print(f"\nPASS — extracted {len(units)} total units ({len(non_module)} non-module)")
print(f"       call_sites={len(call_sites)}, import_maps files={len(import_maps)}")
print(f"\nSample tinydb units:")
for u in sorted(tinydb_units, key=lambda x: (x['file'], x['start_line']))[:15]:
    print(f"  [{u['node_type']:20s}] {u['qualified_name']}")
