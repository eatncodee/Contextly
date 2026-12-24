"""Run one ingest job and decide what a failure means."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import psycopg

from contextly.config import Settings
from contextly.indexing.base import IndexMismatch, SourceForbidden, VectorIndex
from contextly.indexing.embeddings import Embedder
from contextly.ingestion.loaders import UnreadableFile, UnsupportedFileType
from contextly.ingestion.pipeline import ingest_file
from contextly.ingestion.strategies import ChunkingStrategy
from contextly.jobs.base import IngestJob, JobFailed, JobResult
from contextly.logs import get_logger, log_context
from contextly.resilience import TransientError

logger = get_logger(__name__)

# Raise this when loading, chunking, or metadata changes in code, so that
# uploading an unchanged file indexes it again.
INGEST_REVISION = 1

# Settings that change what an upload stores. `tests/jobs` fails when a new
# setting is in neither this list nor its list of unrelated ones.
INGEST_SETTINGS = (
    "embedding_provider",
    "embedding_model",
    "embedding_dim_gemini",
    "local_embedding_model",
    "chunker",
    "chunk_size",
    "chunk_overlap",
    "parent_chunk_size",
    "child_chunk_size",
    "child_chunk_overlap",
    "semantic_breakpoint_percentile",
    "agentic_propositions",
)

_PERMANENT: tuple[tuple[type[Exception], str], ...] = (
    (UnsupportedFileType, "unsupported_file_type"),
    (UnreadableFile, "unreadable_file"),
    (SourceForbidden, "forbidden"),
    (IndexMismatch, "index_mismatch"),
)
_TRANSIENT = (TransientError, psycopg.OperationalError, ConnectionError, TimeoutError)


def is_transient(exc: BaseException) -> bool:
    return isinstance(exc, _TRANSIENT)


def fingerprint(content: bytes, acl: tuple[str, ...], settings: Settings) -> str:
    """Equal when indexing `content` again would store the same thing."""
    facts = {name: getattr(settings, name) for name in INGEST_SETTINGS}
    facts["embedding_provider"] = settings.resolved_embedding_provider()
    header = json.dumps([INGEST_REVISION, sorted(acl), facts], sort_keys=True)
    return hashlib.sha256(header.encode() + b"\0" + content).hexdigest()


def run_job(
    job: IngestJob, settings: Settings, store: VectorIndex, embedder: Embedder, chunker: ChunkingStrategy
) -> JobResult:
    """Index one accepted upload. Raises `JobFailed` when retrying cannot help.

    Running a job twice is safe: the second run finds its own fingerprint, or
    writes the same version again.
    """
    with log_context(request_id=job.request_id, job_id=job.job_id, tenant=job.tenant):
        path = Path(job.path)
        try:
            digest = fingerprint(path.read_bytes(), job.acl, settings)
            if store.confirm_source(job.source, job.tenant, job.version, digest):
                result = JobResult("unchanged", 0)
            else:
                written = ingest_file(
                    path, job.source, store, embedder, chunker, job.version, job.tenant, job.acl, job.writer_groups, digest
                )
                result = JobResult(written.outcome, written.chunks)
        except Exception as exc:
            if is_transient(exc):
                logger.warning("job.attempt_failed", error_type=type(exc).__name__)
                raise
            code = next((code for kind, code in _PERMANENT if isinstance(exc, kind)), "internal_error")
            logger.exception("job.failed", reason=code, error_type=type(exc).__name__)
            discard(job)
            raise JobFailed(code) from exc
        discard(job)
        logger.info("job.succeeded", outcome=result.outcome, chunks=result.chunks_written)
        return result


def discard(job: IngestJob) -> None:
    """Delete the stored upload. Its directory holds nothing else."""
    shutil.rmtree(Path(job.path).parent, ignore_errors=True)
