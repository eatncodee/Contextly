"""Phase 1: load, chunk, embed, and write the ANN index.

Each file is embedded before the store swaps it in, so a failure at any point
leaves the previous version searchable. A file that fails is reported
in `IngestReport.failed` and the rest of the batch continues.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from contextly.domain import Chunk, IngestReport
from contextly.indexing.base import SourceForbidden, VectorIndex, WriteOutcome
from contextly.indexing.embeddings import Embedder
from contextly.indexing.filters import PUBLIC_ACL
from contextly.ingestion.loaders import NoText, document_id, load_document, load_path
from contextly.ingestion.strategies import ChunkingStrategy, SectionAwareChunker
from contextly.logs import get_logger

logger = get_logger(__name__)

DEFAULT_TENANT = "public"


@dataclass(frozen=True)
class IngestedFile:
    outcome: WriteOutcome
    chunks: int


def ingest_file(
    path: Path,
    source: str,
    store: VectorIndex,
    embedder: Embedder,
    chunker: ChunkingStrategy,
    version: int,
    tenant: str = DEFAULT_TENANT,
    acl: Sequence[str] = (PUBLIC_ACL,),
    writer_groups: tuple[str, ...] | None = None,
    fingerprint: str = "",
) -> IngestedFile:
    """Load, chunk, embed, and swap in one file. Any failure leaves the old version in place.

    `version` comes from `store.next_version()` when the upload was accepted.
    It decides which write wins, so a slow or retried ingest cannot replace a
    later one.
    """
    clock = time.perf_counter
    started = clock()
    groups = sorted({group.strip().lower() for group in acl if group.strip()}) or [PUBLIC_ACL]
    document = load_document(path, source=source)
    loaded = clock()
    chunks = chunker.chunk(document)
    if not any(char.isalnum() for chunk in chunks for char in chunk.body):
        raise NoText("No text to index was found in this file.")
    updated = datetime.fromtimestamp(path.stat().st_mtime, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for chunk in chunks:
        _stamp(chunk, tenant, groups, updated)
    chunked = clock()
    embeddings = embedder.embed_documents([chunk.text for chunk in chunks])
    embedded = clock()
    outcome = store.replace_source(source, tenant, chunks, embeddings, version, fingerprint, writer_groups)
    finished = clock()
    logger.info(
        "ingest.finished",
        doc_id=document.doc_id,
        tenant=tenant,
        outcome=outcome,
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
    return IngestedFile(outcome, len(chunks) if outcome == "indexed" else 0)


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
    report = IngestReport(sources=[], chunks_written=0, embedding_provider=embedder.name, chunker=chunker.name, tenant=tenant)
    for file_path, source in load_path(path):
        try:
            result = ingest_file(
                file_path, source, store, embedder, chunker, store.next_version(), tenant, acl, writer_groups
            )
        except SourceForbidden:
            raise
        except Exception as exc:
            logger.exception("ingest.failed", doc_id=document_id(source), tenant=tenant, error_type=type(exc).__name__)
            report.failed.append({"source": source, "error": f"{type(exc).__name__}: {exc}"})
            continue
        if result.outcome == "superseded":
            report.superseded.append(source)
            continue
        report.chunks_written += result.chunks
        report.sources.append(source)
    return report


def _ms(start: float, end: float) -> float:
    return round((end - start) * 1000, 1)


def _stamp(chunk: Chunk, tenant: str, acl: list[str], updated: str) -> None:
    chunk.metadata["tenant_id"] = tenant
    chunk.metadata["acl"] = acl
    chunk.metadata["doc_updated_at"] = updated
    if tenant != DEFAULT_TENANT:
        chunk.id = f"{tenant}:{chunk.id}"
