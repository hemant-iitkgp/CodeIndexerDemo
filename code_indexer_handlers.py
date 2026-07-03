import json
import os
import hashlib

from indexer.index_manager import IndexManager
from indexer.retrieval import RetrievalEngine

_manager: IndexManager | None = None
_engines: dict[str, RetrievalEngine] = {}


def _get_manager() -> IndexManager:
    if _manager is None:
        raise RuntimeError("IndexManager not initialized")
    return _manager


def _repo_hash(repo_path: str) -> str:
    return hashlib.md5(os.path.abspath(repo_path).encode()).hexdigest()


def _get_engine(repo_path: str) -> RetrievalEngine:
    key = _repo_hash(repo_path)
    if key not in _engines:
        mgr = _get_manager()
        data_dir = os.path.join(mgr.base_data_dir, key)
        state_file = os.path.join(data_dir, "index_state.json")
        if not os.path.exists(state_file):
            raise ValueError(f"Repository not indexed: {repo_path}. Call index_repository first.")
        with open(state_file) as f:
            state = json.load(f)
        if state.get("status") != "ready":
            raise ValueError(f"Repository index not ready (status={state.get('status')})")
        _engines[key] = RetrievalEngine(data_dir=data_dir, repo_root=repo_path)
    return _engines[key]


def _invalidate_engine(repo_path: str):
    key = _repo_hash(repo_path)
    if key in _engines:
        try:
            _engines[key].close()
        except Exception:
            pass
        del _engines[key]


def _ok(data: dict | list) -> str:
    return json.dumps({"status": "ok", **data} if isinstance(data, dict) else data, indent=2)


def _err(message: str) -> str:
    return json.dumps({"status": "error", "message": message}, indent=2)


async def handle_index_repository(arguments: dict) -> str:
    repo_path = arguments.get("repo_path", "")
    force = arguments.get("force", False)
    if not repo_path:
        return _err("repo_path is required")
    try:
        _invalidate_engine(repo_path)
        state = _get_manager().index_repository(repo_path, force=force)
        return _ok({
            "repo_path":   state.get("repo_path"),
            "status":      state.get("status"),
            "num_units":   state.get("num_units"),
            "num_edges":   state.get("num_edges"),
            "num_indexed": state.get("num_indexed"),
            "indexed_at":  state.get("indexed_at"),
        })
    except Exception as e:
        return _err(str(e))


async def handle_search_code(arguments: dict) -> str:
    repo_path = arguments.get("repo_path", "")
    query = arguments.get("query", "")
    k = int(arguments.get("k", 5))
    if not repo_path or not query:
        return _err("repo_path and query are required")
    try:
        engine = _get_engine(repo_path)
        results = engine.search_code(query, k=k)
        return _ok({"results": results, "query": query, "k": k})
    except Exception as e:
        return _err(str(e))


async def handle_get_chunk(arguments: dict) -> str:
    repo_path = arguments.get("repo_path", "")
    qualified_name = arguments.get("qualified_name", "")
    if not repo_path or not qualified_name:
        return _err("repo_path and qualified_name are required")
    try:
        engine = _get_engine(repo_path)
        result = engine.get_chunk(qualified_name)
        return json.dumps(result, indent=2)
    except ValueError as e:
        return _err(str(e))
    except Exception as e:
        return _err(str(e))


async def handle_read_code(arguments: dict) -> str:
    repo_path = arguments.get("repo_path", "")
    qualified_name = arguments.get("qualified_name", "")
    if not repo_path or not qualified_name:
        return _err("repo_path and qualified_name are required")
    try:
        engine = _get_engine(repo_path)
        result = engine.read_code(qualified_name)
        return json.dumps(result, indent=2)
    except ValueError as e:
        return _err(str(e))
    except Exception as e:
        return _err(str(e))


async def handle_get_index_status(arguments: dict) -> str:
    repo_path = arguments.get("repo_path")
    try:
        status = _get_manager().get_index_status(repo_path)
        return json.dumps({"status": "ok", "data": status}, indent=2)
    except Exception as e:
        return _err(str(e))
