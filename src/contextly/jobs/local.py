"""A queue inside this process, for running without Redis.

One thread runs jobs in order. Jobs that have not finished are lost when the
process stops: that is what the Redis queue is for.
"""

from __future__ import annotations

import queue
import threading
from collections import OrderedDict
from dataclasses import replace

from contextly.config import Settings
from contextly.jobs.base import (
    JOB_QUEUES,
    RETRY_DELAYS,
    Execute,
    IngestJob,
    JobFailed,
    JobStatus,
    QueueFull,
    QueueUnavailable,
)
from contextly.jobs.runner import discard
from contextly.logs import get_logger, log_context

logger = get_logger(__name__)


class LocalJobQueue:
    name = "local"
    # Jobs end with the process, but a second server may share the upload directory.
    orphaned_after_seconds: float = 24 * 3600

    max_finished = 1000

    def __init__(self, execute: Execute, max_queued: int, delays: tuple[float, ...] = RETRY_DELAYS) -> None:
        self._execute = execute
        self._max_queued = max_queued
        self._delays = delays
        self._jobs: queue.SimpleQueue[IngestJob | None] = queue.SimpleQueue()
        self._waiting: dict[str, IngestJob] = {}
        self._timers: dict[str, threading.Timer] = {}
        self._statuses: OrderedDict[str, JobStatus] = OrderedDict()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._closed = False
        self._running: IngestJob | None = None

    def check_capacity(self) -> None:
        with self._lock:
            self._check_capacity()

    def _check_capacity(self) -> None:
        if self._closed:
            raise QueueUnavailable("the queue is shutting down")
        if len(self._waiting) >= self._max_queued:
            raise QueueFull(f"{len(self._waiting)} jobs are already waiting")

    def enqueue(self, job: IngestJob) -> None:
        with self._lock:
            self._check_capacity()
            self._waiting[job.job_id] = job
            self._statuses[job.job_id] = JobStatus(job.job_id, job.owner, job.source, "queued")
            if self._thread is None:
                self._thread = threading.Thread(target=self._work, name="ingest-jobs", daemon=True)
                self._thread.start()
        self._jobs.put(job)

    def status(self, job_id: str) -> JobStatus | None:
        with self._lock:
            return self._statuses.get(job_id)

    def close(self) -> None:
        """Finish the running job if that takes under 30 seconds, and drop the rest."""
        with self._lock:
            self._closed = True
            for timer in self._timers.values():
                timer.cancel()
            thread = self._thread
        self._jobs.put(None)
        if thread is not None:
            thread.join(timeout=30)
        with self._lock:
            dropped = [*self._waiting.values(), *([self._running] if self._running else [])]
            self._waiting.clear()
        for job in dropped:
            discard(job)
            logger.warning("job.dropped", job_id=job.job_id, request_id=job.request_id, tenant=job.tenant)

    def _work(self) -> None:
        while (job := self._jobs.get()) is not None:
            with self._lock:
                if self._closed:
                    return
                self._waiting.pop(job.job_id, None)
                self._running = job
                attempts = self._statuses[job.job_id].attempts + 1
                self._update(job, status="running", attempts=attempts)
            with log_context(request_id=job.request_id, job_id=job.job_id, tenant=job.tenant):
                self._attempt(job, attempts)
            with self._lock:
                self._running = None

    def _attempt(self, job: IngestJob, attempts: int) -> None:
        try:
            result = self._execute(job)
        except JobFailed as exc:
            self._finish(job, status="failed", error_code=exc.code)
        except Exception:
            if attempts <= len(self._delays):
                self._retry_later(job, self._delays[attempts - 1])
            else:
                logger.exception("job.failed", reason="dependency_unavailable")
                discard(job)
                self._finish(job, status="failed", error_code="dependency_unavailable")
        else:
            self._finish(job, status="succeeded", outcome=result.outcome, chunks_written=result.chunks_written)

    def _retry_later(self, job: IngestJob, delay: float) -> None:
        def requeue() -> None:
            with self._lock:
                self._timers.pop(job.job_id, None)
            self._jobs.put(job)

        with self._lock:
            self._update(job, status="retrying")
            self._waiting[job.job_id] = job
            if self._closed:
                return
            timer = threading.Timer(delay, requeue)
            timer.daemon = True
            self._timers[job.job_id] = timer
            timer.start()

    def _finish(self, job: IngestJob, **changes) -> None:
        with self._lock:
            self._update(job, **changes)
            self._statuses.move_to_end(job.job_id)
            finished = [key for key, value in self._statuses.items() if value.status in {"succeeded", "failed"}]
            for key in finished[: -self.max_finished]:
                del self._statuses[key]

    def _update(self, job: IngestJob, **changes) -> None:
        self._statuses[job.job_id] = replace(self._statuses[job.job_id], **changes)


def _build(settings: Settings, execute: Execute) -> LocalJobQueue:
    return LocalJobQueue(execute, settings.max_queued_jobs)


JOB_QUEUES.register("local", _build)
