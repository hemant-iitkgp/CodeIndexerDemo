import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from indexer.discovery import discover_repo

TINYDB_PATH = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\repo"

checksums = discover_repo(TINYDB_PATH)

# Basic count
assert len(checksums) >= 5, f"Expected >=5 files, got {len(checksums)}"

# All paths are relative (no leading slash or drive letter)
for path in checksums:
    assert not path.startswith("/"), f"Absolute path found: {path}"
    assert not path.startswith("C:"), f"Windows abs path found: {path}"

# All paths use forward slashes
for path in checksums:
    assert "\\" not in path, f"Backslash in path: {path}"

# MD5 values are 32-char hex strings
for path, md5 in checksums.items():
    assert len(md5) == 32, f"Bad MD5 for {path}: {md5}"
    assert all(c in "0123456789abcdef" for c in md5), f"Non-hex MD5 for {path}"

# __pycache__ and .git not included
for path in checksums:
    assert "__pycache__" not in path, f"__pycache__ in path: {path}"
    assert ".git" not in path, f".git in path: {path}"

# Only .py files
for path in checksums:
    assert path.endswith(".py"), f"Non-.py file included: {path}"

# Key tinydb files present
assert any("table.py" in p for p in checksums), "table.py not found"
assert any("storages.py" in p for p in checksums), "storages.py not found"

# Error handling
try:
    discover_repo("/nonexistent/path")
    assert False, "Should have raised ValueError"
except ValueError:
    pass

print(f"PASS — discovered {len(checksums)} files")
for p in sorted(checksums):
    print(f"  {p}")
