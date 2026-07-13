import os
import json
import hashlib
import threading
import datetime

from indexer.discovery import discover_repo
from indexer.extractor import extract_repo, save_extraction, resolve_duplicate_qualified_names
from indexer.graph_builder import build_graph, delete_file_nodes, get_connection
from indexer.chunker import build_chunks
from indexer.embedder import build_embeddings, MODEL_NAME

def _repo_hash(repo_path: str) -> str:
    path = os.path.abspath(repo_path)
    # Normalize drive letter to uppercase on Windows so C:\ and c:\ hash identically
    if os.name == "nt" and len(path) >= 2 and path[1] == ":":
        path = path[0].upper() + path[1:]
    return hashlib.md5(path.encode()).hexdigest()


class IndexManager:
    def __init__(self, base_data_dir: str):
        self.base_data_dir = base_data_dir
        self._locks: dict[str, threading.Lock] = {}
        self._lock_guard = threading.Lock()

    def _get_lock(self, repo_hash: str) -> threading.Lock:
        with self._lock_guard:
            if repo_hash not in self._locks:
                self._locks[repo_hash] = threading.Lock()
            return self._locks[repo_hash]

    def _data_dir(self, repo_hash: str) -> str:
        return os.path.join(self.base_data_dir, repo_hash)

    def _save_state(self, data_dir: str, state: dict):
        os.makedirs(data_dir, exist_ok=True)
        path = os.path.join(data_dir, "index_state.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
        os.replace(tmp, path)

    def _load_state(self, data_dir: str) -> dict | None:
        path = os.path.join(data_dir, "index_state.json")
        if not os.path.exists(path):
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _now_iso(self) -> str:
        return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")

    def index_repository(self, repo_path: str, force: bool = False) -> dict:
        repo_path = os.path.abspath(repo_path)
        if not os.path.exists(repo_path):
            raise ValueError(f"repo_path does not exist: {repo_path}")
        if not os.path.isdir(repo_path):
            raise ValueError(f"repo_path is not a directory: {repo_path}")

        repo_hash = _repo_hash(repo_path)
        data_dir = self._data_dir(repo_hash)
        os.makedirs(data_dir, exist_ok=True)

        with self._get_lock(repo_hash):
            old_state = self._load_state(data_dir)

            # Incremental mode: already indexed and not forced
            if old_state and old_state.get("status") == "ready" and not force:
                return self._incremental_update(repo_path, data_dir, old_state)

            # Full index
            state = {
                "repo_path": repo_path,
                "repo_hash": repo_hash,
                "status": "indexing",
                "indexed_at": self._now_iso(),
            }
            self._save_state(data_dir, state)

            try:
                # Phase 1
                checksums = discover_repo(repo_path)

                if not checksums:
                    state = {
                        "repo_path": repo_path,
                        "repo_hash": repo_hash,
                        "status": "empty",
                        "num_units": 0,
                        "num_edges": 0,
                        "num_indexed": 0,
                        "indexed_at": self._now_iso(),
                        "file_checksums": {},
                    }
                    self._save_state(data_dir, state)
                    return state

                # Phase 2
                units, call_sites, import_maps = extract_repo(repo_path, checksums)
                units, call_sites, links = resolve_duplicate_qualified_names(units, call_sites)
                save_extraction(data_dir, units, call_sites, import_maps)

                # Phase 3
                graph_db = build_graph(data_dir, units, call_sites, import_maps, repo_path, links=links)

                # Phase 4
                chunks = build_chunks(data_dir, units, graph_db)

                # Phase 5
                build_embeddings(data_dir, chunks, recreate=True)

                # Count edges
                conn = get_connection(graph_db)
                num_edges = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
                conn.close()

                state = {
                    "repo_path": repo_path,
                    "repo_hash": repo_hash,
                    "status": "ready",
                    "num_units": len([u for u in units if u["node_type"] != "module"]),
                    "num_edges": num_edges,
                    "num_indexed": len(chunks),
                    "num_sub_chunks": sum(1 for c in chunks if c.get("is_sub_chunk")),
                    "embed_model": MODEL_NAME,
                    "indexed_at": self._now_iso(),
                    "file_checksums": checksums,
                }
                self._save_state(data_dir, state)
                return state

            except Exception as e:
                state = {
                    "repo_path": repo_path,
                    "repo_hash": repo_hash,
                    "status": "failed",
                    "error": str(e),
                    "indexed_at": self._now_iso(),
                }
                self._save_state(data_dir, state)
                raise

    def _incremental_update(self, repo_path: str, data_dir: str, old_state: dict) -> dict:
        new_checksums = discover_repo(repo_path)
        old_checksums = old_state.get("file_checksums", {})

        unchanged: list[str] = []
        changed: list[str] = []
        new_files: list[str] = []
        deleted: list[str] = []

        for rel, md5 in new_checksums.items():
            if rel not in old_checksums:
                new_files.append(rel)
            elif old_checksums[rel] != md5:
                changed.append(rel)
            else:
                unchanged.append(rel)

        for rel in old_checksums:
            if rel not in new_checksums:
                deleted.append(rel)

        if not changed and not new_files and not deleted:
            # Nothing changed — return existing state immediately
            return old_state

        # Something changed — perform incremental update
        graph_db = os.path.join(data_dir, "graph.db")
        conn = get_connection(graph_db)

        import chromadb

        chroma_client = chromadb.PersistentClient(path=os.path.join(data_dir, "chroma"))
        try:
            collection = chroma_client.get_collection("code_units")
        except Exception:
            collection = chroma_client.create_collection(
                "code_units", metadata={"hnsw:space": "cosine"}
            )

        # Delete removed/changed files from graph and chroma — by file path,
        # not module name. C++ header/source pairs share one module string
        # (module names are extension-stripped), so deleting by module would
        # wipe out an unchanged sibling file's nodes too.
        for rel in deleted + changed:
            delete_file_nodes(conn, rel)
            try:
                collection.delete(where={"file": rel})
            except Exception:
                pass

        conn.close()

        # Re-extract only changed/new files
        files_to_reindex = {rel: new_checksums[rel] for rel in changed + new_files}
        if files_to_reindex:
            new_units, new_call_sites, new_import_maps = extract_repo(repo_path, files_to_reindex)

            # Load existing extraction data and merge
            code_units_path = os.path.join(data_dir, "code_units.json")
            call_sites_path = os.path.join(data_dir, "call_sites.json")

            if os.path.exists(code_units_path):
                with open(code_units_path) as f:
                    existing = json.load(f)
                existing_units = existing.get("units", [])
                existing_import_maps = existing.get("import_maps", {})
            else:
                existing_units = []
                existing_import_maps = {}

            if os.path.exists(call_sites_path):
                with open(call_sites_path) as f:
                    existing_call_sites = json.load(f)
            else:
                existing_call_sites = []

            # Drop existing units/call-sites belonging to a file being
            # re-extracted or deleted — by file path, not module name. C++
            # header/source pairs share one module string (module names are
            # extension-stripped), so filtering by module would also drop
            # the unchanged sibling file's data. Call sites carry their own
            # "file" field directly, so this doesn't need the old
            # caller-string-prefix guessing (which also broke once "caller"
            # became a file-prefixed qualified_name instead of a bare one).
            files_to_drop = set(files_to_reindex) | set(deleted)
            merged_units = [u for u in existing_units if u["file"] not in files_to_drop] + new_units
            merged_call_sites = [
                s for s in existing_call_sites if s.get("file") not in files_to_drop
            ] + new_call_sites
            merged_import_maps = {**existing_import_maps, **new_import_maps}

            # Reconcile over the FULL merged set (existing + new) so a
            # declaration/definition pair split across an unchanged sibling
            # file is still recognized — new_units' dicts are mutated in
            # place, so the reference below stays in sync with merged_units.
            # merged_call_sites is remapped in place the same way (existing,
            # already-remapped sites are left untouched, idempotently).
            merged_units, merged_call_sites, links = resolve_duplicate_qualified_names(
                merged_units, merged_call_sites
            )

            save_extraction(data_dir, merged_units, merged_call_sites, merged_import_maps)

            # Rebuild graph for changed files only (add new nodes + edges)
            rebuild_conn = get_connection(graph_db)
            from indexer.graph_builder import _create_schema
            _create_schema(rebuild_conn)
            rebuild_conn.close()

            build_graph(data_dir, new_units, new_call_sites, new_import_maps, repo_path, links=links)

            # Build and embed new chunks only, but resolve cross-file context
            # (e.g. a method's class defined in an unchanged sibling file)
            # against the full merged unit set.
            new_chunks = build_chunks(data_dir, new_units, graph_db, context_units=merged_units)
            build_embeddings(data_dir, new_chunks, recreate=False)

        # Update state — count units from merged extraction list (consistent with full index)
        conn2 = get_connection(graph_db)
        num_edges = conn2.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        conn2.close()

        if files_to_reindex:
            num_units = len([u for u in merged_units if u["node_type"] != "module"])
        else:
            num_units = old_state.get("num_units", 0)

        state = {
            **old_state,
            "status": "ready",
            "num_units": num_units,
            "num_edges": num_edges,
            "indexed_at": self._now_iso(),
            "file_checksums": new_checksums,
        }
        self._save_state(data_dir, state)
        return state

    def get_index_status(self, repo_path: str | None = None) -> dict | list[dict]:
        if repo_path is not None:
            repo_path = os.path.abspath(repo_path)
            repo_hash = _repo_hash(repo_path)
            data_dir = self._data_dir(repo_hash)
            state = self._load_state(data_dir)
            return state if state else {"status": "not_indexed"}

        results = []
        if not os.path.exists(self.base_data_dir):
            return results
        for entry in os.listdir(self.base_data_dir):
            entry_path = os.path.join(self.base_data_dir, entry)
            if os.path.isdir(entry_path):
                state = self._load_state(entry_path)
                if state:
                    results.append(state)
        return results
