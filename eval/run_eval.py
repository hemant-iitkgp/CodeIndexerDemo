#!/usr/bin/env python3
"""
ContextBench evaluation harness for code-indexer.

Usage:
    python eval/run_eval.py --limit 10
    python eval/run_eval.py --limit 50 --output eval/results/run1
    python eval/run_eval.py --source Verified --limit 20
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import re
from datetime import datetime
from pathlib import Path

from google import genai
from google.genai import types as gtypes
from datasets import load_dataset

sys.path.insert(0, str(Path(__file__).parent.parent))
from indexer.index_manager import IndexManager
from indexer.retrieval import RetrievalEngine

# ── Constants ─────────────────────────────────────────────────────────────────

REPOS_DIR  = Path(__file__).parent / "repos"
DATA_DIR   = Path(__file__).parent.parent / "data" / "eval"
MODEL      = "gemini-2.5-pro"
MAX_TURNS  = 5          # max agent turns before stopping
OVERLAP_THRESH = 0.5    # fraction of gold span that must be covered for a hit

SYSTEM_PROMPT = (
    "You are a code context retrieval agent. Given a problem statement about a "
    "codebase, use the provided tools to find the most relevant code spans.\n\n"
    "Strategy:\n"
    "1. Call search_code with a query derived from the problem statement.\n"
    "2. Call get_chunk on the most promising results to inspect source and graph edges.\n"
    "3. Follow CALLS / INHERITS edges if needed for deeper context.\n\n"
    "Stop when you are confident you have found the relevant spans. "
    "Do not use any tools other than search_code and get_chunk."
)

_GEMINI_TOOLS = gtypes.Tool(
    function_declarations=[
        gtypes.FunctionDeclaration(
            name="search_code",
            description=(
                "Semantic search over the indexed codebase. "
                "Returns ranked (qualified_name, file, start_line, end_line, score)."
            ),
            parameters=gtypes.Schema(
                type=gtypes.Type.OBJECT,
                properties={
                    "query": gtypes.Schema(type=gtypes.Type.STRING),
                    "k":     gtypes.Schema(type=gtypes.Type.INTEGER),
                },
                required=["query"],
            ),
        ),
        gtypes.FunctionDeclaration(
            name="get_chunk",
            description=(
                "Fetch source code and one-hop graph neighbors "
                "(CALLS, INHERITS, CONTAINS, etc.) for a qualified name."
            ),
            parameters=gtypes.Schema(
                type=gtypes.Type.OBJECT,
                properties={
                    "qualified_name": gtypes.Schema(type=gtypes.Type.STRING),
                },
                required=["qualified_name"],
            ),
        ),
    ]
)

# ── Repo management ───────────────────────────────────────────────────────────

def repo_dir(repo_url: str, base_commit: str) -> Path:
    name = repo_url.rstrip("/").split("/")[-1].replace(".git", "")
    return REPOS_DIR / f"{name}_{base_commit[:7]}"


def ensure_repo(repo_url: str, base_commit: str) -> Path:
    path = repo_dir(repo_url, base_commit)
    if path.exists():
        # reuse existing clone; commit may differ from base_commit
        return path
    REPOS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"    cloning {repo_url} @ {base_commit[:7]} ...")
    subprocess.run(["git", "clone", repo_url, str(path)],
                   check=True, capture_output=True)
    subprocess.run(["git", "checkout", base_commit],
                   cwd=path, check=True, capture_output=True)
    return path

# ── Indexing ──────────────────────────────────────────────────────────────────

_manager: IndexManager | None = None
_engines: dict[str, RetrievalEngine] = {}


def get_manager() -> IndexManager:
    global _manager
    if _manager is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        _manager = IndexManager(str(DATA_DIR))
    return _manager


def _norm_path(p: str) -> str:
    """Normalize path for hashing: uppercase drive letter on Windows."""
    a = os.path.abspath(p)
    if os.name == "nt" and len(a) >= 2 and a[1] == ":":
        a = a[0].upper() + a[1:]
    return a


def ensure_indexed(repo_path: Path) -> RetrievalEngine:
    key = _norm_path(str(repo_path))
    if key not in _engines:
        print(f"    indexing {repo_path.name} ...")
        t0 = time.time()
        get_manager().index_repository(str(repo_path))
        print(f"    done in {time.time()-t0:.1f}s")
        repo_hash = hashlib.md5(key.encode()).hexdigest()
        data_dir  = str(DATA_DIR / repo_hash)
        _engines[key] = RetrievalEngine(data_dir=data_dir, repo_root=str(repo_path))
    return _engines[key]

# ── Tool execution ────────────────────────────────────────────────────────────

def execute_tool(name: str, args: dict, engine: RetrievalEngine) -> dict:
    try:
        if name == "search_code":
            results = engine.search_code(args["query"], k=args.get("k", 5))
            return {"results": results}
        if name == "get_chunk":
            return engine.get_chunk(args["qualified_name"])
        return {"error": f"unknown tool: {name}"}
    except Exception as e:
        return {"error": str(e)}

# ── Agent loop ────────────────────────────────────────────────────────────────

def run_agent(problem_statement: str, repo_path: Path, engine: RetrievalEngine) -> dict:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    contents = [
        gtypes.Content(
            role="user",
            parts=[gtypes.Part(text=(
                f"Repository: {repo_path.name}\n\n"
                f"Problem statement:\n{problem_statement}\n\n"
                "Find the relevant code spans."
            ))],
        )
    ]

    config = gtypes.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        tools=[_GEMINI_TOOLS],
        tool_config=gtypes.ToolConfig(
            function_calling_config=gtypes.FunctionCallingConfig(mode="AUTO")
        ),
        max_output_tokens=4096,
    )

    tool_log   = []
    final_text = ""
    turns      = 0

    while turns < MAX_TURNS:
        # Proactive delay between turns to stay under free-tier RPM quota
        if turns > 0:
            time.sleep(12)
        # Retry loop for 429/503 rate-limit errors
        for attempt in range(12):
            try:
                response = client.models.generate_content(
                    model=MODEL,
                    contents=contents,
                    config=config,
                )
                break
            except Exception as e:
                msg = str(e)
                if "429" in msg or "RESOURCE_EXHAUSTED" in msg or "503" in msg or "UNAVAILABLE" in msg:
                    # parse retryDelay from error message, fallback to 60s
                    m = re.search(r"retryDelay.*?(\d+)s", msg)
                    wait = int(m.group(1)) + 5 if m else 65
                    print(f"    rate-limited, waiting {wait}s (attempt {attempt+1}/6)...")
                    time.sleep(wait)
                else:
                    raise
        else:
            raise RuntimeError("Exceeded retry attempts on rate limit (12 attempts)")
        turns += 1

        candidate = response.candidates[0]
        contents.append(candidate.content)

        # collect any text parts
        for part in candidate.content.parts:
            if getattr(part, "text", None):
                final_text = part.text

        # find function calls
        func_calls = [p for p in candidate.content.parts if p.function_call is not None]
        if not func_calls:
            break

        # execute tools and build function-response turn
        response_parts = []
        for fc in func_calls:
            args   = dict(fc.function_call.args)
            result = execute_tool(fc.function_call.name, args, engine)
            tool_log.append({"tool": fc.function_call.name, "args": args, "result": result})
            response_parts.append(
                gtypes.Part(
                    function_response=gtypes.FunctionResponse(
                        name=fc.function_call.name,
                        response=result,
                    )
                )
            )

        contents.append(gtypes.Content(role="user", parts=response_parts))

    return {"tool_calls": tool_log, "final_text": final_text, "turns": turns}

# ── Span extraction ───────────────────────────────────────────────────────────

def extract_spans(tool_calls: list) -> list[dict]:
    seen, spans = set(), []

    def add(file_, start, end, source, qn=None):
        key = (file_, start, end)
        if key not in seen and file_ and start is not None and end is not None:
            seen.add(key)
            spans.append({"file": file_, "start_line": start, "end_line": end,
                          "source": source, "qualified_name": qn})

    for call in tool_calls:
        if call["tool"] == "search_code":
            for r in call["result"].get("results", []):
                add(r.get("file"), r.get("start_line"), r.get("end_line"),
                    "search_code", r.get("qualified_name"))
        elif call["tool"] == "get_chunk":
            loc = call["result"].get("location", {})
            add(loc.get("file"), loc.get("start"), loc.get("end"),
                "get_chunk", call["args"].get("qualified_name"))

    return spans

# ── Metrics ───────────────────────────────────────────────────────────────────

def _norm(path: str) -> str:
    return path.replace("\\", "/").lstrip("./")


def overlap(r: dict, g: dict) -> float:
    if _norm(r["file"]) != _norm(g["file"]):
        return 0.0
    intersect = max(0, min(r["end_line"], g["end_line"])
                       - max(r["start_line"], g["start_line"]))
    gold_len  = max(1, g["end_line"] - g["start_line"])
    return intersect / gold_len


def compute_metrics(retrieved: list, gold: list) -> dict:
    def hit(k):
        return any(
            overlap(r, g) >= OVERLAP_THRESH
            for r in retrieved[:k] for g in gold
        )

    def recall(k):
        covered = sum(
            1 for g in gold
            if any(overlap(r, g) >= OVERLAP_THRESH for r in retrieved[:k])
        )
        return covered / len(gold) if gold else 0.0

    mrr = 0.0
    for rank, r in enumerate(retrieved, 1):
        if any(overlap(r, g) >= OVERLAP_THRESH for g in gold):
            mrr = 1.0 / rank
            break

    return {
        "hit_at_1":    hit(1),
        "hit_at_3":    hit(3),
        "hit_at_5":    hit(5),
        "recall_at_5": recall(5),
        "mrr":         mrr,
    }

# ── Per-instance runner ───────────────────────────────────────────────────────

def run_instance(inst: dict, results_dir: Path) -> dict:
    iid = inst["instance_id"]
    print(f"\n  [{iid}]")

    try:
        repo_path = ensure_repo(inst["repo_url"], inst["base_commit"])
    except Exception as e:
        print(f"    ERROR clone: {e}")
        return {"instance_id": iid, "error": f"clone: {e}"}

    try:
        engine = ensure_indexed(repo_path)
    except Exception as e:
        print(f"    ERROR index: {e}")
        return {"instance_id": iid, "error": f"index: {e}"}

    try:
        agent_out = run_agent(inst["problem_statement"], repo_path, engine)
    except Exception as e:
        print(f"    ERROR agent: {e}")
        return {"instance_id": iid, "error": f"agent: {e}"}

    gold = inst["gold_context"]
    if isinstance(gold, str):
        gold = json.loads(gold)

    retrieved = extract_spans(agent_out["tool_calls"])
    metrics   = compute_metrics(retrieved, gold)
    metrics["num_tool_calls"] = len(agent_out["tool_calls"])
    metrics["turns"]          = agent_out["turns"]

    print(
        f"    hit@1={metrics['hit_at_1']}  hit@5={metrics['hit_at_5']}  "
        f"recall@5={metrics['recall_at_5']:.2f}  mrr={metrics['mrr']:.2f}  "
        f"calls={metrics['num_tool_calls']}"
    )

    record = {
        "instance_id":       iid,
        "problem_statement": inst["problem_statement"],
        "repo_url":          inst["repo_url"],
        "base_commit":       inst["base_commit"],
        "tool_calls":        agent_out["tool_calls"],
        "final_text":        agent_out["final_text"],
        "retrieved_spans":   retrieved,
        "gold_context":      gold,
        "metrics":           metrics,
    }
    safe_id = iid.replace("/", "__").replace(":", "_")
    (results_dir / f"{safe_id}.json").write_text(json.dumps(record, indent=2))
    return record

# ── Aggregation ───────────────────────────────────────────────────────────────

def aggregate(results: list) -> dict:
    valid = [r for r in results if "error" not in r]
    if not valid:
        return {}
    n = len(valid)
    keys = ["hit_at_1", "hit_at_3", "hit_at_5", "recall_at_5", "mrr", "num_tool_calls"]
    return {k: round(sum(r["metrics"][k] for r in valid) / n, 4) for k in keys} | {"n": n}

# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit",    type=int, default=10,
                    help="Max instances to evaluate (default 10)")
    ap.add_argument("--source",   default=None,
                    help="Filter by source field: Verified, Pro, Poly, Multi")
    ap.add_argument("--language", default="python",
                    help="Filter by language (default python)")
    ap.add_argument("--output",     default=None,
                    help="Results directory (default eval/results/<timestamp>)")
    ap.add_argument("--index-only", action="store_true",
                    help="Clone and index repos only; skip agent and metrics")
    ap.add_argument("--resume",         action="store_true",
                    help="Skip instances that already have a result file in --output dir")
    ap.add_argument("--instances-file", default=None,
                    help="JSON file from prepare_repos.py — run only these instance IDs")
    ap.add_argument("--indexed-only",   action="store_true",
                    help="Skip instances whose index is not yet ready (safe to run alongside prepare_repos.py)")
    args = ap.parse_args()

    run_dir = Path(args.output) if args.output else \
              Path(__file__).parent / "results" / datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)

    print("Loading ContextBench (contextbench_verified) ...")
    ds = load_dataset("ContextBench/contextbench", "contextbench_verified", split="train")

    instances = list(ds)
    if args.language:
        instances = [i for i in instances if i.get("language","").lower() == args.language.lower()]
    if args.source:
        instances = [i for i in instances if i.get("source","").lower() == args.source.lower()]

    # Apply limit only when not using --instances-file (which has its own fixed set)
    if not args.instances_file:
        instances = instances[:args.limit]

    if args.index_only:
        print(f"Index-only mode: cloning and indexing {len(instances)} instances ...\n")
        for inst in instances:
            print(f"\n  [{inst['instance_id']}]")
            try:
                repo_path = ensure_repo(inst["repo_url"], inst["base_commit"])
                ensure_indexed(repo_path)
            except Exception as e:
                print(f"    ERROR: {e}")
        print("\nIndexing complete. Re-run without --index-only to run the agent.")
        return

    if args.instances_file:
        with open(args.instances_file) as f:
            allowed_ids = {r["instance_id"] for r in json.load(f)}
        instances = [i for i in instances if i["instance_id"] in allowed_ids]
        print(f"Filtered to {len(instances)} instances from {args.instances_file}\n")

    if args.indexed_only:
        mgr = get_manager()
        def is_indexed(inst):
            rp = repo_dir(inst["repo_url"], inst["base_commit"])
            st = mgr.get_index_status(str(rp))
            return isinstance(st, dict) and st.get("status") == "ready"
        before = len(instances)
        instances = [i for i in instances if is_indexed(i)]
        print(f"--indexed-only: {len(instances)}/{before} instances have a ready index\n")

    if args.resume:
        def already_done(inst):
            safe_id = inst["instance_id"].replace("/", "__").replace(":", "_")
            return (run_dir / f"{safe_id}.json").exists()
        skipped  = [i for i in instances if already_done(i)]
        instances = [i for i in instances if not already_done(i)]
        print(f"Resuming: {len(skipped)} already done, {len(instances)} remaining\n")

    # Seconds to wait between instances to avoid exhausting the free-tier RPM quota.
    # Each instance uses ~3-6 API calls; 60s gives the quota time to recover.
    INTER_INSTANCE_DELAY = 60

    print(f"Running {len(instances)} instances -> {run_dir}\n")

    all_results = []
    for idx, inst in enumerate(instances):
        if idx > 0:
            print(f"  (waiting {INTER_INSTANCE_DELAY}s before next instance...)\n")
            time.sleep(INTER_INSTANCE_DELAY)
        all_results.append(run_instance(inst, run_dir))

    agg = aggregate(all_results)
    summary = {"config": vars(args), "aggregated": agg,
               "errors": [r for r in all_results if "error" in r]}
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2))

    print(f"\n{'='*55}")
    print(f"SUMMARY  ({agg.get('n',0)} instances)")
    for k, v in agg.items():
        print(f"  {k:<20} {v}")
    print(f"\nFull results: {run_dir}")


if __name__ == "__main__":
    main()
