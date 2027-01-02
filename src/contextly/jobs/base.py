"""Job records, the queue port, and the errors a caller can see."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

from contextly.registry import Registry

if TYPE_CHECKING:
    from contextly.config import Settings

type JobState = Literal["queued", "running", "retrying", "succeeded", "failed"]

# Waits before the second, third, and fourth attempt.
RETRY_DELAYS = (10, 30, 60)

# Fixed text per code: an exception's own message can quote the document.
ERROR_MESSAGES = {
    "unsupported_file_type": "This file type is not supported.",
    "unreadable_file": "The file is damaged or is not a valid file of its type.",
    "no_text": "No text to index was found in this file. A scanned document needs text recognition (OCR) first.",
    "forbidden": "A document with this name exists and you cannot replace it.",
    "index_mismatch": "The index was built with different embedding settings.",
    "dependency_unavailable": "A service needed for ingestion stayed unavailable.",
    "timeout": "Processing took too long.",
    "worker_lost": "The worker stopped while processing this file, on every attempt.",
    "internal_error": "Processing failed unexpectedly.",
}


class QueueFull(RuntimeError):
    pass


class QueueUnavailable(RuntimeError):
    pass


class JobFailed(RuntimeError):
    """A job that must not be retried. `code` is a key of `ERROR_MESSAGES`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class IngestJob:
    """Everything a worker needs. Plain values only, so any queue can carry it as JSON."""

    job_id: str
    path: str
    source: str
    tenant: str
    acl: tuple[str, ...]
    writer_groups: tuple[str, ...] | None
    version: int
    owner: str
    request_id: str


@dataclass(frozen=True)
class JobResult:
    outcome: str
    chunks_written: int


@dataclass(frozen=True)
class JobStatus:
    job_id: str
    owner: str
    source: str
    status: JobState
    attempts: int = 0
    outcome: str | None = None
    chunks_written: int = 0
    error_code: str | None = None


class JobQueue(Protocol):
    name: str
    # Longer than this queue can hold a job, so an older stored upload belongs to none.
    orphaned_after_seconds: float

    def check_capacity(self) -> None:
        """Raise `QueueFull` or `QueueUnavailable` before an upload is stored."""
        ...

    def enqueue(self, job: IngestJob) -> None:
        ...

    def status(self, job_id: str) -> JobStatus | None:
        ...

    def close(self) -> None:
        ...


type Execute = Callable[[IngestJob], JobResult]

JOB_QUEUES: Registry[JobQueue] = Registry("job queue")


def build_job_queue(settings: Settings, execute: Execute) -> JobQueue:
    from contextly.jobs import local  # noqa: F401 - registers itself

    if settings.job_queue != "local":
        try:
            from contextly.jobs import redis_queue  # noqa: F401 - registers itself
        except ImportError as exc:
            raise ImportError("JOB_QUEUE=redis needs `uv sync --extra queue`") from exc
    return JOB_QUEUES.build(settings.job_queue, settings, execute)
