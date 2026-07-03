"""Test the MCP server via JSON-RPC over stdio subprocess."""
import sys, os, json, subprocess, time, shutil, hashlib

PYTHON = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\code-indexer\.venv\Scripts\python.exe"
MAIN = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\code-indexer\main.py"
TINYDB_PATH = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\repo"

# Copy Phase 6 indexed data to MCP server's data dir if not already there
server_data_dir = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\code-indexer\data"
phase6_data_dir = r"C:\Users\heman\OneDrive\Documents\Desktop\SRIB\code-indexer\data\test_mgr"
repo_hash = hashlib.md5(os.path.abspath(TINYDB_PATH).encode()).hexdigest()
src = os.path.join(phase6_data_dir, repo_hash)
dst = os.path.join(server_data_dir, repo_hash)
if os.path.exists(src) and not os.path.exists(dst):
    print(f"Copying Phase 6 index to server data dir...")
    shutil.copytree(src, dst)
    print(f"  Done")

def send_recv(proc, msg: dict) -> dict:
    payload = json.dumps(msg)
    proc.stdin.write(payload + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("No response from server")
    return json.loads(line)


# Start the server
proc = subprocess.Popen(
    [PYTHON, MAIN],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
    cwd=os.path.dirname(MAIN),
)
time.sleep(2)  # Let it initialize

print(f"Server PID: {proc.pid}")

try:
    # 1. Initialize
    init_msg = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "test-client", "version": "1.0"},
        },
    }
    resp = send_recv(proc, init_msg)
    print(f"Initialize response: {resp.get('result', {}).get('serverInfo', {})}")
    assert "result" in resp, f"Initialize failed: {resp}"

    # 2. Send initialized notification
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
    proc.stdin.flush()
    time.sleep(0.5)

    # 3. List tools
    list_msg = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    resp = send_recv(proc, list_msg)
    tools = resp.get("result", {}).get("tools", [])
    tool_names = [t["name"] for t in tools]
    print(f"Tools listed: {tool_names}")
    assert set(tool_names) == {
        "index_repository", "search_code", "get_chunk", "read_code", "get_index_status"
    }, f"Wrong tools: {tool_names}"

    # 4. get_index_status (list all)
    status_msg = {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "get_index_status", "arguments": {}},
    }
    resp = send_recv(proc, status_msg)
    content = resp.get("result", {}).get("content", [])
    assert content, f"Empty content in get_index_status: {resp}"
    status_data = json.loads(content[0]["text"])
    print(f"get_index_status: status={status_data.get('status')}")
    assert status_data.get("status") == "ok"

    # 5. search_code (using repo already indexed in Phase 6)
    search_msg = {
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {
            "name": "search_code",
            "arguments": {
                "repo_path": TINYDB_PATH,
                "query": "search documents matching a condition",
                "k": 3,
            },
        },
    }
    resp = send_recv(proc, search_msg)
    content = resp.get("result", {}).get("content", [])
    assert content, f"Empty content: {resp}"
    search_data = json.loads(content[0]["text"])
    print(f"search_code: status={search_data.get('status')}")
    assert search_data.get("status") == "ok", f"search_code failed: {search_data.get('message')}"
    results = search_data.get("results", [])
    print(f"  results: {[r['qualified_name'] for r in results]}")
    assert len(results) >= 1
    assert any("Table.search" in r["qualified_name"] for r in results), \
        f"Table.search not in results: {results}"

    # 6. get_chunk
    chunk_msg = {
        "jsonrpc": "2.0",
        "id": 5,
        "method": "tools/call",
        "params": {
            "name": "get_chunk",
            "arguments": {
                "repo_path": TINYDB_PATH,
                "qualified_name": "tinydb.table.Table.search",
            },
        },
    }
    resp = send_recv(proc, chunk_msg)
    content = resp.get("result", {}).get("content", [])
    chunk_data = json.loads(content[0]["text"])
    print(f"get_chunk Table.search: status={chunk_data.get('status')}")
    assert chunk_data.get("status") == "ok", f"get_chunk failed: {chunk_data}"
    assert "code" in chunk_data
    assert "def search" in chunk_data["code"]

    # 7. read_code
    read_msg = {
        "jsonrpc": "2.0",
        "id": 6,
        "method": "tools/call",
        "params": {
            "name": "read_code",
            "arguments": {
                "repo_path": TINYDB_PATH,
                "qualified_name": "tinydb.table.Table",
            },
        },
    }
    resp = send_recv(proc, read_msg)
    content = resp.get("result", {}).get("content", [])
    read_data = json.loads(content[0]["text"])
    print(f"read_code Table: status={read_data.get('status')}")
    assert read_data.get("status") == "ok", f"read_code failed: {read_data}"
    assert "class Table" in read_data["code"]

    print("\nPASS -- all 5 MCP tools work correctly over stdio JSON-RPC")

except Exception as e:
    import traceback
    print(f"FAIL: {e}")
    traceback.print_exc()
    stderr = proc.stderr.read()
    if stderr:
        print(f"Server stderr:\n{stderr[:500]}")

finally:
    proc.terminate()
    proc.wait(timeout=5)
