import os

MODEL_NAME = "flax-sentence-embeddings/st-codesearch-distilroberta-base"
_MODEL = None


def _get_model():
    global _MODEL
    if _MODEL is None:
        from sentence_transformers import SentenceTransformer
        _MODEL = SentenceTransformer(MODEL_NAME)
    return _MODEL


def _get_collection(data_dir: str, recreate: bool = False):
    import chromadb
    client = chromadb.PersistentClient(path=os.path.join(data_dir, "chroma"))
    if recreate:
        try:
            client.delete_collection("code_units")
        except Exception:
            pass
    try:
        collection = client.get_collection("code_units")
    except Exception:
        collection = client.create_collection(
            name="code_units",
            metadata={"hnsw:space": "cosine"},
        )
    return client, collection


def build_embeddings(
    data_dir: str,
    chunks: list[dict],
    batch_size: int = 32,
    recreate: bool = True,
):
    model = _get_model()
    _, collection = _get_collection(data_dir, recreate=recreate)

    # Filter out module nodes (shouldn't be in chunks, but guard anyway)
    # Deduplicate by chunk_id (last wins — handles inner functions defined in loops)
    seen: dict[str, dict] = {}
    for c in chunks:
        if c.get("node_type") != "module" and c.get("chunk_text", "").strip():
            seen[c["chunk_id"]] = c
    embeddable = list(seen.values())

    total = len(embeddable)
    total_batches = (total + batch_size - 1) // batch_size

    for batch_num in range(total_batches):
        batch = embeddable[batch_num * batch_size : (batch_num + 1) * batch_size]
        texts = [c["chunk_text"] for c in batch]

        embeddings = model.encode(
            texts,
            normalize_embeddings=True,
            show_progress_bar=False,
        )

        collection.upsert(
            ids=[c["chunk_id"] for c in batch],
            embeddings=[e.tolist() for e in embeddings],
            documents=texts,
            metadatas=[
                {
                    "file":         c["file_path"],
                    "start_line":   c["start_line"],
                    "end_line":     c["end_line"],
                    "node_type":    c["node_type"],
                    "module":       c["module"],
                    "is_test":      1 if c.get("is_test") else 0,
                    "parent_qn":    c["parent_qn"],
                    "logical_name": c.get("logical_name") or c["parent_qn"],
                    "docstring":    c.get("docstring") or "",
                    "is_sub_chunk": 1 if c.get("is_sub_chunk") else 0,
                }
                for c in batch
            ],
        )

        done = min((batch_num + 1) * batch_size, total)
        print(f"  Embedded batch {batch_num + 1}/{total_batches} ({done}/{total})")

    # Write embed_model.txt
    with open(os.path.join(data_dir, "embed_model.txt"), "w") as f:
        f.write(MODEL_NAME)

    print(f"  Embedding complete: {total} vectors in ChromaDB")
