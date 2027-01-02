"""Run one ingest job and decide what a failure means."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import psycopg

from contextly.config import Settings
from contextly.indexing.base import IndexMismatch, SourceForbidden, VectorIndex
from contextly.indexing.embeddings import Embedder
from contextly.indexing.filters import MetadataFilter
from contextly.ingestion.loaders import NoText, UnreadableFile, UnsupportedFileType, file_type_for
from contextly.ingestion.pipeline import ingest_file
from contextly.ingestion.strategies import ChunkingStrategy
from contextly.jobs.base import IngestJob, JobFailed, JobResult
from contextly.logs import get_logger, log_context
from contextly.resilience import TransientError

logger = get_logger(__name__)

# Raise this when loading, chunking, or metadata changes in code, so that
# uploading an unchanged file indexes it again.
INGEST_REVISION = 4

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
    "chat_model",  # writes the propositions
    "gemini_base_url",
)

_PERMANENT: tuple[tuple[type[Exception], str], ...] = (
    (UnsupportedFileType, "unsupported_file_type"),
    (UnreadableFile, "unreadable_file"),
    (NoText, "no_text"),
    (SourceForbidden, "forbidden"),
    (IndexMismatch, "index_mismatch"),
)
_TRANSIENT = (TransientError, psycopg.OperationalError, ConnectionError, TimeoutError)


@dataclass(frozen=True)
class IndexParts:
    store: VectorIndex
    embedder: Embedder
    chunker: ChunkingStrategy


def is_transient(exc: BaseException) -> bool:
    return isinstance(exc, _TRANSIENT)


def fingerprint(content: bytes, acl: tuple[str, ...], settings: Settings) -> str:
    """Equal when indexing `content` again would store the same thing."""
    facts = {name: getattr(settings, name) for name in INGEST_SETTINGS}
    facts["embedding_provider"] = settings.resolved_embedding_provider()
    header = json.dumps([INGEST_REVISION, sorted(acl), facts], sort_keys=True)
    return hashlib.sha256(header.encode() + b"\0" + content).hexdigest()


def run_job(job: IngestJob, settings: Settings, open_index: Callable[[], IndexParts]) -> JobResult:
    """Index one accepted upload. Raises `JobFailed` when retrying cannot help.

    Running a job twice is safe, also when the first run died after writing. The
    queue deletes the upload, and only once it has recorded how the job ended.
    """
    with log_context(request_id=job.request_id, job_id=job.job_id, tenant=job.tenant):
        try:
            result = _index(job, settings, open_index())
        except Exception as exc:
            if is_transient(exc):
                logger.warning("job.attempt_failed", error_type=type(exc).__name__)
                raise
            code = next((code for kind, code in _PERMANENT if isinstance(exc, kind)), "internal_error")
            logger.exception("job.failed", reason=code, error_type=type(exc).__name__)
            raise JobFailed(code) from exc
        logger.info("job.succeeded", outcome=result.outcome, chunks=result.chunks_written)
        return result


def _index(job: IngestJob, settings: Settings, parts: IndexParts) -> JobResult:
    store, path = parts.store, Path(job.path)
    state = store.source_state(job.source, job.tenant)
    # Checked before the file is read, because a job that ended has lost its file.
    if state is not None and state.version == job.version:
        return JobResult("indexed", len(store.scan(MetadataFilter(source=job.source, tenant=job.tenant))))
    if state is not None and state.version > job.version:
        return JobResult("superseded", 0)
    digest = fingerprint(path.read_bytes(), job.acl, settings)
    if store.confirm_source(job.source, job.tenant, job.version, digest):
        return JobResult("unchanged", 0)
    written = ingest_file(
        path, job.source, store, parts.embedder, parts.chunker, job.version, job.tenant, job.acl, job.writer_groups, digest
    )
    return JobResult(written.outcome, written.chunks)


def upload_path(settings: Settings, job_id: str, source: str) -> Path:
    """Where an upload is stored. The name is fixed, because the filename is user content."""
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise ValueError("malformed job id")
    file_type_for(Path(source))
    return settings.upload_dir.resolve() / job_id / f"upload{Path(source).suffix.lower()}"


def discard(job: IngestJob) -> None:
    """Delete the stored upload. Its directory holds nothing else."""
    shutil.rmtree(Path(job.path).parent, ignore_errors=True)
