import os
import sqlite3


def _read_file_lines(repo_root: str, file_path: str, start_line: int, end_line: int) -> str:
    abs_path = os.path.join(repo_root, file_path.replace("/", os.sep))
    if not os.path.exists(abs_path):
        return f"# File not found: {file_path}"
    with open(abs_path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    lo = max(0, start_line - 1)
    hi = min(len(lines), end_line)
    return "".join(lines[lo:hi])


class RetrievalEngine:
    def __init__(self, data_dir: str, repo_root: str):
        self.repo_root = repo_root
        self.data_dir = data_dir

        # Load embed model name
        model_file = os.path.join(data_dir, "embed_model.txt")
        if not os.path.exists(model_file):
            raise FileNotFoundError(f"embed_model.txt not found in {data_dir}")
        with open(model_file) as f:
            model_name = f.read().strip()

        from sentence_transformers import SentenceTransformer
        self.model = SentenceTransformer(model_name)

        import chromadb
        chroma_path = os.path.join(data_dir, "chroma")
        client = chromadb.PersistentClient(path=chroma_path)
        self.collection = client.get_collection("code_units")

        graph_db = os.path.join(data_dir, "graph.db")
        self.conn = sqlite3.connect(graph_db, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row

    def close(self):
        self.conn.close()

    # ------------------------------------------------------------------
    # search_code
    # ------------------------------------------------------------------

    def search_code(self, query: str, k: int = 5) -> list[dict]:
        query_vec = self.model.encode(
            [query], normalize_embeddings=True
        )[0].tolist()

        n_candidates = min(k * 4, self.collection.count())
        results = self.collection.query(
            query_embeddings=[query_vec],
            n_results=n_candidates,
            include=["metadatas", "distances"],
        )

        ids = results["ids"][0]
        metadatas = results["metadatas"][0]
        distances = results["distances"][0]

        # Deduplicate by logical identity: a declaration and its definition
        # (or several sub-chunks of one large function) share a logical_name
        # even though they're now separate, file-prefixed entities — collapse
        # them to whichever single physical chunk scored best, so search
        # results don't show a near-empty header stub next to the real
        # implementation as two separate hits.
        best_by_logical: dict[str, tuple[float, str, dict]] = {}
        for cid, meta, dist in zip(ids, metadatas, distances):
            score = 1.0 - dist
            is_sub = meta.get("is_sub_chunk", 0) == 1
            parent_qn = meta.get("parent_qn", cid) if is_sub else cid
            logical = meta.get("logical_name") or parent_qn
            if logical not in best_by_logical or score > best_by_logical[logical][0]:
                best_by_logical[logical] = (score, parent_qn, meta)

        # Sort by score descending, take top k
        ranked = sorted(best_by_logical.items(), key=lambda x: -x[1][0])[:k]

        output = []
        for rank, (logical, (score, parent_qn, meta)) in enumerate(ranked, 1):
            row = self.conn.execute(
                "SELECT node_type, docstring, start_line, end_line, file_path "
                "FROM nodes WHERE qualified_name = ?",
                (parent_qn,)
            ).fetchone()

            if row:
                summary = (row["docstring"] or "")[:120]
                output.append({
                    "rank": rank,
                    "qualified_name": parent_qn,
                    "score": round(score, 4),
                    "node_type": row["node_type"],
                    "summary": summary,
                    "lines": row["end_line"] - row["start_line"] + 1,
                    "file": row["file_path"],
                    "start_line": row["start_line"],
                    "end_line": row["end_line"],
                })
            else:
                output.append({
                    "rank": rank,
                    "qualified_name": parent_qn,
                    "score": round(score, 4),
                    "node_type": meta.get("node_type", "unknown"),
                    "summary": "",
                    "lines": meta.get("end_line", 0) - meta.get("start_line", 0) + 1,
                    "file": meta.get("file", ""),
                    "start_line": meta.get("start_line", 0),
                    "end_line": meta.get("end_line", 0),
                })

        return output

    # ------------------------------------------------------------------
    # get_chunk
    # ------------------------------------------------------------------

    def get_chunk(self, qualified_name: str) -> dict:
        row = self.conn.execute(
            "SELECT id, file_path, start_line, end_line, node_type, docstring "
            "FROM nodes WHERE qualified_name = ?",
            (qualified_name,)
        ).fetchone()
        if row is None:
            raise ValueError(f"qualified_name not found: {qualified_name}")

        node_id = row["id"]
        code = _read_file_lines(
            self.repo_root, row["file_path"], row["start_line"], row["end_line"]
        )

        # Build neighbors
        def forward(edge_type: str) -> list[str]:
            rows = self.conn.execute(
                "SELECT n.qualified_name FROM edges e JOIN nodes n ON e.to_id=n.id "
                "WHERE e.from_id=? AND e.edge_type=?",
                (node_id, edge_type)
            ).fetchall()
            return [r["qualified_name"] for r in rows]

        def backward(edge_type: str) -> list[str]:
            rows = self.conn.execute(
                "SELECT n.qualified_name FROM edges e JOIN nodes n ON e.from_id=n.id "
                "WHERE e.to_id=? AND e.edge_type=?",
                (node_id, edge_type)
            ).fetchall()
            return [r["qualified_name"] for r in rows]

        def single_or_none(lst: list[str]) -> str | list[str] | None:
            if not lst:
                return None
            if len(lst) == 1:
                return lst[0]
            return lst

        neighbors = {
            "CONTAINS":       single_or_none(forward("CONTAINS")),
            "CONTAINED_IN":   single_or_none(backward("CONTAINS")),
            "INHERITS":       single_or_none(forward("INHERITS")),
            "INHERITED_BY":   single_or_none(backward("INHERITS")),
            "OVERRIDES":      single_or_none(forward("OVERRIDES")),
            "OVERRIDDEN_BY":  single_or_none(backward("OVERRIDES")),
            "CALLS":          single_or_none(forward("CALLS")),
            "CALLED_BY":      single_or_none(backward("CALLS")),
            "INSTANTIATES":   single_or_none(forward("INSTANTIATES")),
            "INSTANTIATED_BY": single_or_none(backward("INSTANTIATES")),
            "IMPORTS":        single_or_none(forward("IMPORTS")),
            "IMPORTED_BY":    single_or_none(backward("IMPORTS")),
            "RETURNS":        single_or_none(forward("RETURNS")),
            "PARAMETER_TYPE": single_or_none(forward("PARAMETER_TYPE")),
            "RAISES":         single_or_none(forward("RAISES")),
            "DECORATED_BY":   single_or_none(forward("DECORATED_BY")),
            "PART_OF":        single_or_none(forward("PART_OF")),
            "NEXT":           single_or_none(forward("NEXT")),
            "PREV":           single_or_none(forward("PREV")),
            "DEFINED_BY":     single_or_none(forward("DEFINED_BY")),
            "DECLARED_BY":    single_or_none(backward("DEFINED_BY")),
        }

        return {
            "status": "ok",
            "qualified_name": qualified_name,
            "location": {
                "file": row["file_path"],
                "start": row["start_line"],
                "end": row["end_line"],
            },
            "node_type": row["node_type"],
            "docstring": row["docstring"],
            "code": code,
            "neighbors": neighbors,
        }

    # ------------------------------------------------------------------
    # read_code
    # ------------------------------------------------------------------

    def read_code(self, qualified_name: str) -> dict:
        row = self.conn.execute(
            "SELECT file_path, start_line, end_line, node_type "
            "FROM nodes WHERE qualified_name = ?",
            (qualified_name,)
        ).fetchone()
        if row is None:
            raise ValueError(f"qualified_name not found: {qualified_name}")

        code = _read_file_lines(
            self.repo_root, row["file_path"], row["start_line"], row["end_line"]
        )

        return {
            "status": "ok",
            "qualified_name": qualified_name,
            "location": {
                "file": row["file_path"],
                "start": row["start_line"],
                "end": row["end_line"],
            },
            "node_type": row["node_type"],
            "code": code,
        }
