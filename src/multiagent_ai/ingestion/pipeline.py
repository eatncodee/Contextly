"""Phase 1: load, chunk, embed, and write the ANN index."""

from __future__ import annotations

from pathlib import Path

from multiagent_ai.ingestion.chunker import chunk_document
from multiagent_ai.ingestion.loaders import load_document, load_path
from multiagent_ai.indexing.embeddings import Embedder
from multiagent_ai.indexing.store import VectorStore
from multiagent_ai.models import IngestReport


def ingest_path(
    path: Path,
    store: VectorStore,
    embedder: Embedder,
    chunk_size: int,
    chunk_overlap: int,
) -> IngestReport:
    files = load_path(path)
    written = 0
    sources: list[str] = []
    for file_path, source in files:
        document = load_document(file_path, source=source)
        chunks = chunk_document(
            document,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        store.delete_source(source)
        if not chunks:
            sources.append(source)
            continue
        embeddings = embedder.embed_documents([chunk.text for chunk in chunks])
        store.upsert(chunks, embeddings)
        written += len(chunks)
        sources.append(source)
    return IngestReport(
        sources=sources,
        chunks_written=written,
        embedding_provider=embedder.name,
    )
