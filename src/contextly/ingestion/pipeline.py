"""Phase 1: load, chunk, embed, and write the ANN index.

Each file is embedded before its old rows are deleted, so a failed embedding
call leaves the previous version searchable. A file that fails is reported
in `IngestReport.failed` and the rest of the batch continues.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from contextly.domain import Chunk, IngestReport
from contextly.indexing.base import VectorIndex
from contextly.indexing.embeddings import Embedder
from contextly.indexing.filters import PUBLIC_ACL
from contextly.ingestion.loaders import load_document, load_path
from contextly.ingestion.strategies import ChunkingStrategy, SectionAwareChunker

logger = logging.getLogger(__name__)

DEFAULT_TENANT = "public"

# Chunk ids include a content hash, so two concurrent ingests of the same
# source would each keep their own version. Serializing delete+upsert per
# (tenant, source) makes the last writer win instead.
_SOURCE_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _source_lock(tenant: str, source: str) -> threading.Lock:
    key = (tenant, source)
    with _LOCKS_GUARD:
        return _SOURCE_LOCKS.setdefault(key, threading.Lock())


def ingest_path(
    path: Path,
    store: VectorIndex,
    embedder: Embedder,
    chunk_size: int,
    chunk_overlap: int,
    chunker: ChunkingStrategy | None = None,
    tenant: str = DEFAULT_TENANT,
    acl: Sequence[str] = (PUBLIC_ACL,),
) -> IngestReport:
    chunker = chunker or SectionAwareChunker(chunk_size, chunk_overlap)
    groups = sorted({group.strip().lower() for group in acl if group.strip()}) or [PUBLIC_ACL]
    report = IngestReport(sources=[], chunks_written=0, embedding_provider=embedder.name, chunker=chunker.name, tenant=tenant)
    for file_path, source in load_path(path):
        try:
            document = load_document(file_path, source=source)
            chunks = chunker.chunk(document)
            updated = datetime.fromtimestamp(file_path.stat().st_mtime, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            for chunk in chunks:
                _stamp(chunk, tenant, groups, updated)
            embeddings = embedder.embed_documents([chunk.text for chunk in chunks]) if chunks else []
            with _source_lock(tenant, source):
                store.delete_source(source, tenant=tenant)
                if chunks:
                    store.upsert(chunks, embeddings)
        except Exception as exc:
            logger.exception("ingest failed for %s", source)
            report.failed.append({"source": source, "error": f"{type(exc).__name__}: {exc}"})
            continue
        report.chunks_written += len(chunks)
        report.sources.append(source)
    return report


def _stamp(chunk: Chunk, tenant: str, acl: list[str], updated: str) -> None:
    chunk.metadata["tenant_id"] = tenant
    chunk.metadata["acl"] = acl
    chunk.metadata["doc_updated_at"] = updated
    if tenant != DEFAULT_TENANT:
        chunk.id = f"{tenant}:{chunk.id}"
