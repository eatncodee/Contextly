"""Concurrent re-ingests of one source keep a single version."""

import threading
import time
from pathlib import Path

from contextly.app import ProductionRAG
from contextly.config import Settings


def _rag(tmp_path: Path) -> ProductionRAG:
    return ProductionRAG(
        Settings(
            embedding_provider="local-hash",
            chroma_path=tmp_path / "chroma",
            vector_store="chroma",
            chunker="section",
            generator="extractive",
        )
    )


def _doc(folder: Path, marker: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "policy.md").write_text(
        f"# Policy\n\n## Refunds\n\nRefunds are allowed within {marker}.\n", encoding="utf-8"
    )
    return folder


def test_concurrent_reingest_of_one_source_keeps_one_version(tmp_path: Path):
    rag = _rag(tmp_path)
    docs = [_doc(tmp_path / "a", "14 days"), _doc(tmp_path / "b", "60 days")]

    upsert = rag.store.upsert

    def slow_upsert(chunks, embeddings):
        time.sleep(0.3)
        return upsert(chunks, embeddings)

    rag.store.upsert = slow_upsert  # type: ignore[method-assign]

    threads = [threading.Thread(target=rag.ingest, args=(doc,)) for doc in docs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    texts = [chunk.text for chunk in rag.store.scan()]
    assert texts
    assert not (any("14 days" in text for text in texts) and any("60 days" in text for text in texts))
