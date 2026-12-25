"""Phase 1: load, chunk, embed, and write the ANN index.

Each file is embedded before its old rows are deleted, so a failed embedding
call leaves the previous version searchable. A file that fails is reported
in `IngestReport.failed` and the rest of the batch continues.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from contextly.domain import Chunk, IngestReport
from contextly.indexing.base import VectorIndex
from contextly.indexing.embeddings import Embedder
from contextly.indexing.filters import PUBLIC_ACL, MetadataFilter
from contextly.ingestion.loaders import document_id, load_document, load_path
from contextly.ingestion.strategies import ChunkingStrategy, SectionAwareChunker
from contextly.logs import get_logger

logger = get_logger(__name__)

DEFAULT_TENANT = "public"

# Chunk ids include a content hash, so two concurrent ingests of the same
# source would each keep their own version. Serializing delete+upsert per
# (tenant, source) makes the last writer win instead.
_SOURCE_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


class SourceForbidden(PermissionError):
    """The tenant holds chunks of this source that the writer cannot read."""


def source_lock(tenant: str, source: str) -> threading.Lock:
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
    writer_groups: tuple[str, ...] | None = None,
) -> IngestReport:
    """Ingest every file under `path`, replacing earlier chunks of the same source.

    With `writer_groups`, a source whose existing chunks the writer cannot
    all read raises `SourceForbidden` instead of being replaced; otherwise a
    writer could erase or overwrite a document its ACL hides from them.
    """
    chunker = chunker or SectionAwareChunker(chunk_size, chunk_overlap)
    groups = sorted({group.strip().lower() for group in acl if group.strip()}) or [PUBLIC_ACL]
    report = IngestReport(sources=[], chunks_written=0, embedding_provider=embedder.name, chunker=chunker.name, tenant=tenant)
    for file_path, source in load_path(path):
        doc_id = document_id(source)
        clock = time.perf_counter
        started = clock()
        try:
            document = load_document(file_path, source=source)
            loaded = clock()
            chunks = chunker.chunk(document)
            chunked = clock()
            updated = datetime.fromtimestamp(file_path.stat().st_mtime, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            for chunk in chunks:
                _stamp(chunk, tenant, groups, updated)
            embeddings = embedder.embed_documents([chunk.text for chunk in chunks]) if chunks else []
            embedded = clock()
            with source_lock(tenant, source):
                if writer_groups is not None:
                    _check_writable(store, source, tenant, writer_groups)
                store.delete_source(source, tenant=tenant, groups=writer_groups)
                if chunks:
                    store.upsert(chunks, embeddings)
        except SourceForbidden:
            raise
        except Exception as exc:
            logger.exception("ingest.failed", doc_id=doc_id, tenant=tenant, error_type=type(exc).__name__)
            report.failed.append({"source": source, "error": f"{type(exc).__name__}: {exc}"})
            continue
        report.chunks_written += len(chunks)
        report.sources.append(source)
        finished = clock()
        logger.info(
            "ingest.finished",
            doc_id=doc_id,
            tenant=tenant,
            file_type=document.file_type,
            pages=len(document.pages),
            chunks=len(chunks),
            chunker=chunker.name,
            load_ms=_ms(started, loaded),
            chunk_ms=_ms(loaded, chunked),
            embed_ms=_ms(chunked, embedded),
            write_ms=_ms(embedded, finished),
            duration_ms=_ms(started, finished),
        )
    return report


def _ms(start: float, end: float) -> float:
    return round((end - start) * 1000, 1)


def _check_writable(store: VectorIndex, source: str, tenant: str, groups: tuple[str, ...]) -> None:
    existing = len(store.scan(MetadataFilter(source=source, tenant=tenant)))
    visible = len(store.scan(MetadataFilter(source=source, tenant=tenant, groups=groups)))
    if existing > visible:
        raise SourceForbidden(f"{source} exists with an ACL you cannot read")


def _stamp(chunk: Chunk, tenant: str, acl: list[str], updated: str) -> None:
    chunk.metadata["tenant_id"] = tenant
    chunk.metadata["acl"] = acl
    chunk.metadata["doc_updated_at"] = updated
    if tenant != DEFAULT_TENANT:
        chunk.id = f"{tenant}:{chunk.id}"
