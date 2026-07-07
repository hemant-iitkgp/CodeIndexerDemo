#!/usr/bin/env python3
"""
Select, clone, and index 20 smallest unique Python repos from ContextBench.

Usage:
    python eval/prepare_repos.py
    python eval/prepare_repos.py --count 20 --seed 42
"""

import argparse
import json
import os
import random
import subprocess
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from indexer.index_manager import IndexManager

REPOS_DIR = Path(__file__).parent / "repos"
DATA_DIR  = Path(__file__).parent.parent / "data" / "eval"


# ── GitHub size lookup ────────────────────────────────────────────────────────

def github_size_kb(repo_url: str) -> int:
    """Return repo disk size in KB from GitHub API. Returns 999_999 on failure."""
    try:
        parts = repo_url.rstrip("/").replace(".git", "").split("github.com/")
        if len(parts) < 2:
            return 999_999
        owner_repo = parts[1].strip("/")
        req = urllib.request.Request(
            f"https://api.github.com/repos/{owner_repo}",
            headers={
                "Accept": "application/vnd.github.v3+json",
                "User-Agent": "contextbench-prep",
            },
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode()).get("size", 999_999)
    except Exception:
        return 999_999


# ── Repo helpers ──────────────────────────────────────────────────────────────

def repo_name(repo_url: str) -> str:
    return repo_url.rstrip("/").split("/")[-1].replace(".git", "")


def clone_and_checkout(repo_url: str, base_commit: str) -> Path:
    name = repo_name(repo_url)
    path = REPOS_DIR / f"{name}_{base_commit[:7]}"
    if path.exists():
        print(f"    already cloned: {path.name}")
        return path
    REPOS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"    cloning {repo_url} @ {base_commit[:7]} ...")
    subprocess.run(["git", "clone", repo_url, str(path)],
                   check=True, capture_output=True)
    subprocess.run(["git", "checkout", base_commit],
                   cwd=path, check=True, capture_output=True)
    print(f"    cloned  -> {path.name}")
    return path


def index_repo(repo_path: Path) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    manager = IndexManager(str(DATA_DIR))

    status = manager.get_index_status(str(repo_path))
    if isinstance(status, dict) and status.get("status") == "ready":
        print(f"    already indexed (skipping)")
        return

    print(f"    indexing {repo_path.name} ...")
    t0 = time.time()
    manager.index_repository(str(repo_path))
    print(f"    done in {time.time() - t0:.1f}s")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=20,
                    help="Number of unique repos to prepare (default 20)")
    ap.add_argument("--seed",  type=int, default=42,
                    help="Random seed for row selection (default 42)")
    ap.add_argument("--skip-size-check", action="store_true",
                    help="Skip GitHub API size fetch, pick repos randomly")
    args = ap.parse_args()

    random.seed(args.seed)

    # ── Load dataset ──────────────────────────────────────────────────────────
    print("Loading ContextBench (contextbench_verified) ...")
    from datasets import load_dataset
    ds = load_dataset("ContextBench/contextbench", "contextbench_verified", split="train")
    instances = [i for i in ds if i.get("language", "").lower() == "python"]
    print(f"  {len(instances)} Python instances total")

    # ── Deduplicate by repo URL ───────────────────────────────────────────────
    by_repo: dict[str, list] = {}
    for inst in instances:
        by_repo.setdefault(inst["repo_url"], []).append(inst)
    unique_urls = list(by_repo.keys())
    print(f"  {len(unique_urls)} unique Python repos\n")

    # ── Rank by codebase size ─────────────────────────────────────────────────
    if args.skip_size_check:
        print("Skipping size check — selecting repos randomly.")
        random.shuffle(unique_urls)
        selected_urls = unique_urls[:args.count]
    else:
        print("Fetching repo sizes from GitHub API ...")
        sizes: dict[str, int] = {}
        for i, url in enumerate(unique_urls, 1):
            sz = github_size_kb(url)
            sizes[url] = sz
            label = f"{sz:,} KB" if sz < 999_999 else "unknown"
            print(f"  [{i:>3}/{len(unique_urls)}] {repo_name(url):<35} {label}")
            time.sleep(0.3)   # stay well under 60 req/min unauthenticated limit

        sorted_urls = sorted(unique_urls, key=lambda u: sizes[u])
        selected_urls = sorted_urls[:args.count]

        print(f"\nSmallest {args.count} repos selected:")
        for url in selected_urls:
            sz = sizes[url]
            label = f"{sz:,} KB" if sz < 999_999 else "unknown"
            print(f"  {repo_name(url):<35} {label}  ({len(by_repo[url])} rows)")

    # ── For each selected repo: pick one random row ───────────────────────────
    selected_instances = []
    for url in selected_urls:
        inst = random.choice(by_repo[url])
        selected_instances.append(inst)

    # Save selected instance list for use by run_eval.py later
    out_file = Path(__file__).parent / "prepared_instances.json"
    with open(out_file, "w") as f:
        json.dump(
            [{"instance_id": i["instance_id"],
              "repo_url":    i["repo_url"],
              "base_commit": i["base_commit"]}
             for i in selected_instances],
            f, indent=2,
        )
    print(f"\nSaved instance list -> {out_file}\n")

    # ── Clone + index ─────────────────────────────────────────────────────────
    print("=" * 60)
    errors = []
    for idx, inst in enumerate(selected_instances, 1):
        print(f"\n[{idx}/{len(selected_instances)}] {repo_name(inst['repo_url'])}")
        try:
            repo_path = clone_and_checkout(inst["repo_url"], inst["base_commit"])
        except Exception as e:
            print(f"    ERROR clone: {e}")
            errors.append((inst["instance_id"], f"clone: {e}"))
            continue
        try:
            index_repo(repo_path)
        except Exception as e:
            print(f"    ERROR index: {e}")
            errors.append((inst["instance_id"], f"index: {e}"))

    # ── Summary ───────────────────────────────────────────────────────────────
    print("\n" + "=" * 60)
    done = len(selected_instances) - len(errors)
    print(f"Prepared {done}/{len(selected_instances)} repos successfully.")
    if errors:
        print("Errors:")
        for iid, msg in errors:
            print(f"  {iid}: {msg}")
    print(f"\nTo run the agent on these repos:")
    print(f"  python eval/run_eval.py --instances-file eval/prepared_instances.json")


if __name__ == "__main__":
    main()
