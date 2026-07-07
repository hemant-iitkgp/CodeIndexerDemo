#!/usr/bin/env python3
"""
Interactive CLI demo for code-indexer tools.

Usage:
    python eval/demo.py
    python eval/demo.py --repo <path>   # jump straight to a repo
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

DATA_DIR = Path(__file__).parent.parent / "data" / "eval"


def _load_ready_repos() -> list[dict]:
    """Return list of index_state dicts where status == 'ready'."""
    repos = []
    if not DATA_DIR.exists():
        return repos
    for entry in DATA_DIR.iterdir():
        if not entry.is_dir():
            continue
        state_file = entry / "index_state.json"
        if not state_file.exists():
            continue
        try:
            with open(state_file) as f:
                state = json.load(f)
        except Exception:
            continue
        if state.get("status") == "ready":
            state["_data_dir"] = str(entry)
            repos.append(state)
    repos.sort(key=lambda s: Path(s.get("repo_path", "")).name.lower())
    return repos


def _pick_repo(repos: list[dict]) -> dict | None:
    print("\nIndexed repositories:")
    for i, r in enumerate(repos, 1):
        name = Path(r["repo_path"]).name
        units = r.get("num_units", "?")
        chunks = r.get("num_indexed", "?")
        print(f"  [{i}] {name:<45} {units} units  {chunks} chunks")
    print("  [i] index a new repo")
    print("  [q] quit")

    while True:
        try:
            raw = input("\nSelect repo> ").strip()
        except (EOFError, KeyboardInterrupt):
            return None
        if raw.lower() == "q":
            return None
        if raw.lower() == "i":
            new_state = run_index_new_repo()
            if new_state:
                repos.append(new_state)
                return new_state
            # re-print menu after failure
            print("\nIndexed repositories:")
            for i, r in enumerate(repos, 1):
                name = Path(r["repo_path"]).name
                units = r.get("num_units", "?")
                chunks = r.get("num_indexed", "?")
                print(f"  [{i}] {name:<45} {units} units  {chunks} chunks")
            print("  [i] index a new repo")
            print("  [q] quit")
            continue
        try:
            idx = int(raw) - 1
            if 0 <= idx < len(repos):
                return repos[idx]
        except ValueError:
            pass
        print("Invalid choice.")


def _load_engine(state: dict):
    from indexer.retrieval import RetrievalEngine
    return RetrievalEngine(data_dir=state["_data_dir"], repo_root=state["repo_path"])


MENU = """
Tools:
  [1] search_code        search for code by natural-language query
  [2] get_chunk          retrieve a chunk by qualified_name
  [3] get_index_status   show index metadata for current repo
  [r] switch repo
  [i] index a new repo
  [q] quit
"""


def run_search_code(engine) -> None:
    try:
        query = input("  query> ").strip()
        if not query:
            return
        raw_k = input("  k (default 5)> ").strip()
        k = int(raw_k) if raw_k else 5
    except (EOFError, KeyboardInterrupt):
        return

    results = engine.search_code(query, k=k)
    print(json.dumps(results, indent=2))


def run_get_chunk(engine) -> None:
    try:
        qn = input("  qualified_name> ").strip()
        if not qn:
            return
    except (EOFError, KeyboardInterrupt):
        return

    try:
        result = engine.get_chunk(qn)
        print(json.dumps(result, indent=2))
    except ValueError as e:
        print(f"  Error: {e}")


def run_get_index_status(state: dict) -> None:
    display = {k: v for k, v in state.items() if not k.startswith("_")}
    print(json.dumps(display, indent=2))


def run_index_new_repo() -> dict | None:
    """Prompt for a repo path, index it, return the resulting state dict or None."""
    try:
        raw = input("  repo path> ").strip().strip('"').strip("'")
        if not raw:
            return None
    except (EOFError, KeyboardInterrupt):
        return None

    repo_path = Path(raw).expanduser().resolve()
    if not repo_path.exists() or not repo_path.is_dir():
        print(f"  Error: path does not exist or is not a directory: {repo_path}")
        return None

    from indexer.index_manager import IndexManager
    manager = IndexManager(str(DATA_DIR))

    status = manager.get_index_status(str(repo_path))
    if isinstance(status, dict) and status.get("status") == "ready":
        print(f"  Already indexed ({status.get('num_indexed', '?')} chunks). Skipping re-index.")
    else:
        print(f"  Indexing {repo_path.name} ... (this may take a while)")
        import time
        t0 = time.time()
        try:
            status = manager.index_repository(str(repo_path))
            print(f"  Done in {time.time() - t0:.1f}s — {status.get('num_indexed', '?')} chunks indexed.")
        except Exception as e:
            print(f"  Indexing failed: {e}")
            return None

    import hashlib
    rp = os.path.abspath(str(repo_path))
    if os.name == "nt" and len(rp) >= 2 and rp[1] == ":":
        rp = rp[0].upper() + rp[1:]
    h = hashlib.md5(rp.encode()).hexdigest()
    status["_data_dir"] = str(DATA_DIR / h)
    return status


def demo_loop(state: dict) -> bool:
    """Run the tool loop for one repo. Returns True to switch repo, False to quit."""
    engine = None
    try:
        print(f"\nLoading engine for {Path(state['repo_path']).name} ...")
        engine = _load_engine(state)
        print("Ready.")

        while True:
            print(MENU)
            try:
                choice = input("Tool> ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                return False

            if choice == "q":
                return False
            elif choice == "r":
                return True
            elif choice == "i":
                new_state = run_index_new_repo()
                if new_state:
                    print(f"\nSwitching to newly indexed repo: {Path(new_state['repo_path']).name}")
                    state = new_state
                    if engine is not None:
                        try:
                            engine.close()
                        except Exception:
                            pass
                    engine = _load_engine(state)
                    print("Ready.")
            elif choice == "1":
                run_search_code(engine)
            elif choice == "2":
                run_get_chunk(engine)
            elif choice == "3":
                run_get_index_status(state)
            else:
                print("Unknown choice.")
    finally:
        if engine is not None:
            try:
                engine.close()
            except Exception:
                pass


def main():
    ap = argparse.ArgumentParser(description="Interactive demo for code-indexer tools")
    ap.add_argument("--repo", help="Path to an already-indexed repo (skip selection menu)")
    args = ap.parse_args()

    print("=" * 60)
    print(" code-indexer demo")
    print("=" * 60)

    # Fast path: --repo specified directly
    if args.repo:
        from indexer.index_manager import IndexManager
        manager = IndexManager(str(DATA_DIR))
        status = manager.get_index_status(args.repo)
        if not isinstance(status, dict) or status.get("status") != "ready":
            print(f"Repo is not indexed (status: {status.get('status', 'unknown')})")
            sys.exit(1)
        import hashlib
        rp = os.path.abspath(args.repo)
        if os.name == "nt" and len(rp) >= 2 and rp[1] == ":":
            rp = rp[0].upper() + rp[1:]
        h = hashlib.md5(rp.encode()).hexdigest()
        status["_data_dir"] = str(DATA_DIR / h)
        demo_loop(status)
        return

    # Interactive selection
    repos = _load_ready_repos()
    if not repos:
        print(f"No indexed repos found in {DATA_DIR}")
        print("Run  python eval/prepare_repos.py  first.")
        sys.exit(1)

    while True:
        state = _pick_repo(repos)
        if state is None:
            print("Bye.")
            break
        switch = demo_loop(state)
        if not switch:
            print("Bye.")
            break


if __name__ == "__main__":
    main()
