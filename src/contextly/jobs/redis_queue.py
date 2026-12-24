"""Uploads queued in Redis and run by separate worker processes, using RQ.

Redis holds the job record, never the document: the API and the workers share
`UPLOAD_DIR`. Payloads are JSON because RQ's default, pickle, would let anyone
who can write to Redis run code in a worker.

A worker forks a child per job, so a crash or a stuck parser ends that child
only. If the whole worker dies, its heartbeat stops and the next idle worker to
wake returns the job to the queue. A job caught between leaving the queue and
starting takes longest, because RQ waits for the heartbeat and then another
minute; `test_a_dead_workers_job_restarts_within_three_minutes` adds it up.
"""

from __future__ import annotations

import os
from dataclasses import asdict
from typing import Any

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry as RedisRetry
from rq import Queue, Retry, Worker, get_current_job
from rq.exceptions import NoSuchJobError
from rq.job import Job
from rq.timeouts import BaseTimeoutException

from contextly.config import Settings
from contextly.indexing.base import open_store
from contextly.indexing.embeddings import build_embedder
from contextly.ingestion.strategies import build_chunker
from contextly.jobs.base import (
    JOB_QUEUES,
    RETRY_DELAYS,
    Execute,
    IngestJob,
    JobFailed,
    JobState,
    JobStatus,
    QueueFull,
    QueueUnavailable,
)
from contextly.jobs.runner import IndexParts, discard, run_job
from contextly.logs import get_logger, log_context

logger = get_logger(__name__)

QUEUE_NAME = "contextly-ingest"
JOB_TIMEOUT_SECONDS = 600
KEEP_SECONDS = 7 * 24 * 3600
HEARTBEAT_SECONDS = 10  # RQ gives up on a job 60 seconds after a missed heartbeat
# RQ looks for dead workers' jobs only when an idle worker wakes, by default every 405 seconds.
IDLE_WAKE_SECONDS = 10
MAINTENANCE_SECONDS = 5  # shorter than the wake, so that every wake looks

_STATES: dict[str, JobState] = {"started": "running", "scheduled": "retrying", "failed": "failed", "stopped": "failed", "canceled": "failed"}


_WAITING = frozenset({"created", "queued", "deferred", "scheduled", "rate_limited", "ready_to_enqueue"})


def _retried(job: Job) -> int:
    """Taken from RQ's counter. `meta` cannot count: the worker saves its own older copy over the child's."""
    return int(job.meta["retries"]) - int(job.retries_left or 0)


class RetryLater(RuntimeError):
    """Tells RQ to retry. Holds the error's type only: RQ stores the traceback text in Redis."""


class RedisJobQueue:
    name = "redis"
    orphaned_after_seconds: float = KEEP_SECONDS + 24 * 3600

    def __init__(self, connection: Redis, max_queued: int) -> None:
        self._connection = connection
        self._max_queued = max_queued
        self._queue = Queue(QUEUE_NAME, connection=connection, serializer="json")

    def check_capacity(self) -> None:
        """Approximate under concurrent uploads: a burst can pass by the number of requests in flight."""
        try:
            waiting = self._queue.count + self._queue.scheduled_job_registry.get_job_count(cleanup=False)
        except RedisError as exc:
            raise QueueUnavailable("Redis is not reachable") from exc
        if waiting >= self._max_queued:
            raise QueueFull(f"{waiting} jobs are already waiting")

    def enqueue(self, job: IngestJob) -> None:
        try:
            self._queue.enqueue(
                execute,
                kwargs={"payload": asdict(job)},
                job_id=job.job_id,
                description="ingest",  # RQ's default description is the call with its arguments, filename included
                meta={"owner": job.owner, "source": job.source, "retries": len(RETRY_DELAYS)},
                retry=Retry(max=len(RETRY_DELAYS), interval=list(RETRY_DELAYS)),
                job_timeout=JOB_TIMEOUT_SECONDS,
                result_ttl=KEEP_SECONDS,
                failure_ttl=KEEP_SECONDS,
            )
        except RedisError as exc:
            raise QueueUnavailable("Redis is not reachable") from exc

    def status(self, job_id: str) -> JobStatus | None:
        try:
            job = Job.fetch(job_id, connection=self._connection, serializer="json")
            state = str(job.get_status(refresh=False).value)
            result = job.return_value() if state == "finished" else None
        except (NoSuchJobError, ValueError):
            return None
        except RedisError as exc:
            raise QueueUnavailable("Redis is not reachable") from exc
        meta = job.meta
        retried = _retried(job)
        attempts = retried if state in _WAITING else retried + 1
        common: dict[str, Any] = {"job_id": job_id, "owner": meta["owner"], "source": meta["source"], "attempts": attempts}
        if state == "finished" and result is not None:
            if result["error_code"]:
                return JobStatus(**common, status="failed", error_code=result["error_code"])
            return JobStatus(**common, status="succeeded", outcome=result["outcome"], chunks_written=result["chunks_written"])
        waiting: JobState = "retrying" if attempts else "queued"
        status = _STATES.get(state, waiting)
        # A killed process records nothing, so no error noted by the last attempt means it was lost.
        noted, during = meta.get("error") or ("", 0)
        error = noted if during == attempts else "worker_lost"
        return JobStatus(**common, status=status, error_code=error if status == "failed" else None)

    def close(self) -> None:
        self._connection.close()


_worker_settings: Settings | None = None


def execute(payload: dict[str, Any]) -> dict[str, Any]:
    """Run one attempt inside a worker's child process.

    A final failure is returned, not raised, because raising is how RQ is told
    to retry.
    """
    settings = _worker_settings
    current = get_current_job()
    if settings is None or current is None:
        raise RuntimeError("execute runs only inside `contextly worker`")
    groups = payload["writer_groups"]
    job = IngestJob(**{**payload, "acl": tuple(payload["acl"]), "writer_groups": None if groups is None else tuple(groups)})
    with log_context(request_id=job.request_id, job_id=job.job_id, tenant=job.tenant):
        attempt = _retried(current) + 1
        logger.info("job.started", attempt=attempt)
        try:
            result = run_job(job, settings, lambda: _open_index(settings))
        except JobFailed as exc:
            return {"error_code": "timeout" if _timed_out(exc) else exc.code}
        except Exception as exc:
            current.meta["error"] = ("dependency_unavailable", attempt)
            current.save_meta()
            if not current.retries_left:
                logger.exception("job.failed", reason="dependency_unavailable")
                discard(job)
            raise RetryLater(type(exc).__name__) from None
        return {"error_code": None, "outcome": result.outcome, "chunks_written": result.chunks_written}


def _open_index(settings: Settings) -> IndexParts:
    """The parts ingestion needs. A worker has no use for the reranker or the generator."""
    embedder = build_embedder(settings)
    return IndexParts(open_store(settings, embedder), embedder, build_chunker(settings.chunker, settings, embedder))


def _timed_out(exc: BaseException | None) -> bool:
    while exc is not None:
        if isinstance(exc, BaseTimeoutException):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


class _WorkerQueue(Queue):
    def acquire_maintenance_lock(self) -> bool:
        # RQ holds this for 15 minutes, so a worker killed while cleaning up would stop all recovery that long.
        return bool(self.connection.set(self.registry_cleaning_key, 1, nx=True, ex=30))


def _build_worker(settings: Settings) -> Worker:
    return Worker(
        [QUEUE_NAME],
        # No socket timeout: RQ sets its own to fit how long it blocks waiting for a job.
        connection=Redis.from_url(_redis_url(settings), health_check_interval=30),
        serializer="json",
        queue_class=_WorkerQueue,
        worker_ttl=IDLE_WAKE_SECONDS + 15,  # RQ wakes 15 seconds before this runs out
        maintenance_interval=MAINTENANCE_SECONDS,
        job_monitoring_interval=HEARTBEAT_SECONDS,
        log_job_description=False,
    )


def run_worker(settings: Settings, burst: bool = False) -> None:
    """Take jobs until stopped. SIGTERM finishes the running job first."""
    global _worker_settings
    _worker_settings = settings
    _require_shared_store(settings)
    os.nice(10)  # someone is waiting for a query, nobody for an upload
    worker = _build_worker(settings)
    logger.info("worker.started", store="pgvector", chunker=settings.chunker, embedder=settings.resolved_embedding_provider())
    worker.work(burst=burst, with_scheduler=True, logging_level="WARNING")
    logger.info("worker.stopped")


def _require_shared_store(settings: Settings) -> None:
    if settings.resolved_vector_store() != "pgvector":
        raise ValueError("JOB_QUEUE=redis needs DATABASE_URL: a Chroma directory supports one writing process.")


def _redis_url(settings: Settings) -> str:
    if not settings.redis_url:
        raise ValueError("JOB_QUEUE=redis needs REDIS_URL, for example redis://localhost:6379/0")
    return settings.redis_url


def _build(settings: Settings, execute: Execute) -> RedisJobQueue:
    _require_shared_store(settings)
    connection = Redis.from_url(
        _redis_url(settings),
        socket_connect_timeout=2,
        socket_timeout=5,
        health_check_interval=30,
        # One quick retry replaces a connection that a Redis restart closed. More would only delay the 503.
        retry=RedisRetry(NoBackoff(), 1),
    )
    return RedisJobQueue(connection, settings.max_queued_jobs)


JOB_QUEUES.register("redis", _build)
