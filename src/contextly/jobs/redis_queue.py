"""Uploads queued in Redis and run by separate worker processes, using RQ.

Redis holds the job record, never the document: the API and the workers share
`UPLOAD_DIR`. Payloads are JSON, and a worker runs `execute` and no other
function, because RQ would import and call any name it finds in Redis. Whoever
can write to Redis can still forge jobs, so it must not be reachable by others.

A worker forks a child per job, so a crash or a stuck parser ends that child
only. RQ alone can lose a job when a process or Redis stops at the wrong
moment, so every worker also runs `_reconcile`, which restarts any unfinished
job that RQ no longer holds and deletes uploads whose job is over.
"""

from __future__ import annotations

import contextlib
import math
import os
import re
import shutil
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.retry import Retry as RedisRetry
from rq import Queue, Retry, Worker, get_current_job
from rq.exceptions import NoSuchJobError, StopRequested
from rq.intermediate_queue import IntermediateQueue
from rq.job import Job
from rq.timeouts import BaseTimeoutException
from rq.utils import as_text
from rq.utils import now as rq_now
from rq.worker import WorkerStatus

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
from contextly.jobs.runner import IndexParts, run_job, upload_path
from contextly.logs import get_logger, log_context
from contextly.redis_client import connect

logger = get_logger(__name__)

JOB_TIMEOUT_SECONDS = 600
KEEP_SECONDS = 7 * 24 * 3600
HEARTBEAT_SECONDS = 10  # RQ gives up on a job 60 seconds after a missed heartbeat
# RQ looks for dead workers' jobs only when an idle worker wakes, by default every 405 seconds.
IDLE_WAKE_SECONDS = 10
MAINTENANCE_SECONDS = 5  # shorter than the wake, so that every wake looks
# How long a job may be in none of RQ's lists. Taking a job off the queue passes through this for milliseconds.
STRANDED_SECONDS = 15
# RQ's own locks last up to 15 minutes, so a worker killed while cleaning up would stop all recovery that long.
CLEANUP_LOCK_SECONDS = 30
# A stored upload without a job: the API died before queueing it, or Redis lost its data.
ORPHANED_SECONDS = 24 * 3600
RECONNECT_SECONDS = 2

_STATES: dict[str, JobState] = {"started": "running", "scheduled": "retrying", "failed": "failed", "stopped": "failed", "canceled": "failed"}


_ENDED = frozenset({"finished", "failed", "stopped", "canceled"})
_WAITING = frozenset({"created", "queued", "deferred", "scheduled", "rate_limited", "ready_to_enqueue"})


def _retried(job: Job) -> int:
    """Taken from RQ's counter. `meta` cannot count: the worker saves its own older copy over the child's."""
    return int(job.meta["retries"]) - int(job.retries_left or 0)


class RetryLater(RuntimeError):
    """Tells RQ to retry. Holds the error's type only: RQ stores the traceback text in Redis."""


class RedisJobQueue:
    name = "redis"
    orphaned_after_seconds: float = math.inf  # workers clean up, because they can ask Redis whether a job still waits

    def __init__(self, connection: Redis, queue_name: str, max_queued: int) -> None:
        self._connection = connection
        self._max_queued = max_queued
        self._queue = Queue(queue_name, connection=connection, serializer="json")

    def check_capacity(self) -> None:
        """Approximate under concurrent uploads: a burst can pass by the number of requests in flight."""
        try:
            waiting = self._queue.count + self._queue.scheduled_job_registry.get_job_count(cleanup=False)
        except RedisError as exc:
            raise QueueUnavailable("Redis is not reachable") from exc
        if waiting >= self._max_queued:
            raise QueueFull(f"{waiting} jobs are already waiting")

    def enqueue(self, job: IngestJob) -> None:
        # The worker works out the path itself, so that no job can name a file outside UPLOAD_DIR.
        payload = {name: value for name, value in asdict(job).items() if name != "path"}
        try:
            pipeline = self._connection.pipeline()
            self._queue.enqueue(
                execute,
                kwargs={"payload": payload},
                job_id=job.job_id,
                description="ingest",  # RQ's default description is the call with its arguments, filename included
                meta={"owner": job.owner, "source": job.source, "retries": len(RETRY_DELAYS)},
                retry=Retry(max=len(RETRY_DELAYS), interval=list(RETRY_DELAYS)),
                job_timeout=JOB_TIMEOUT_SECONDS,
                result_ttl=KEEP_SECONDS,
                failure_ttl=KEEP_SECONDS,
                pipeline=pipeline,
            )
            pipeline.sadd(_open_key(self._queue), job.job_id)  # after `enqueue`, which opens the transaction
            pipeline.execute()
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
    facts = {
        "job_id": current.id,
        "path": str(upload_path(settings, current.id, payload["source"])),
        "acl": tuple(payload["acl"]),
        "writer_groups": None if groups is None else tuple(groups),
    }
    job = IngestJob(**{**payload, **facts})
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


class _IngestOnlyJob(Job):
    """Ignores every function, callback, and webhook named in Redis except `execute`."""

    @property
    def func(self):
        if self.func_name != f"{execute.__module__}.{execute.__name__}":
            raise PermissionError("this worker runs ingest jobs only")
        return execute

    @property
    def success_callback(self) -> None:
        return None

    @property
    def failure_callback(self) -> None:
        return None

    @property
    def stopped_callback(self) -> None:
        return None

    def send_webhooks(self, *args: Any, **kwargs: Any) -> None:
        return None


class _NoCleanup(IntermediateQueue):
    def cleanup(self, *args: Any) -> None:
        """Left to `_reconcile`: RQ's version can restart or fail a job that already finished."""


class _WorkerQueue(Queue):
    @property
    def intermediate_queue(self) -> IntermediateQueue:
        return _NoCleanup(self.key, connection=self.connection)

    def acquire_maintenance_lock(self) -> bool:
        return bool(self.connection.set(self.registry_cleaning_key, 1, nx=True, ex=CLEANUP_LOCK_SECONDS))


class _IngestWorker(Worker):
    upload_dir: Path
    stopping = False  # on the class, because `run_worker` builds a new worker after an outage

    def request_stop(self, signum: Any, frame: Any) -> None:
        _IngestWorker.stopping = True  # RQ's own flag stays unset when the worker is idle
        super().request_stop(signum, frame)

    def heartbeat(self, *args: Any, **kwargs: Any) -> None:
        # The signal arrives as an exception, which redis-py swallows if it is handling a lost connection.
        if self.stopping and self.get_state() != WorkerStatus.BUSY:
            raise StopRequested
        super().heartbeat(*args, **kwargs)

    def set_shutdown_requested_date(self) -> None:
        with contextlib.suppress(RedisError):  # informational, and must not end the running job
            super().set_shutdown_requested_date()

    def run_maintenance_tasks(self) -> None:
        queue = self.queues[0]
        self.connection.expire(queue.started_job_registry.cleanup_lock_key, CLEANUP_LOCK_SECONDS, lt=True)
        super().run_maintenance_tasks()
        _reconcile(self, queue, self.upload_dir)

    def maintain_heartbeats(self, job: Job, execution: Any) -> None:
        try:
            super().maintain_heartbeats(job, execution)
        except RedisError as exc:
            # The job does not need Redis until it ends, so an outage must not cost the work done so far.
            logger.warning("worker.redis_unavailable", error_type=type(exc).__name__)

    def execute_job(self, job: Job, queue: Queue) -> None:
        # Redis can deliver a job twice: to a worker that was frozen while waiting, or after a lost confirmation.
        if _statuses(self.connection, [job.id])[job.id] not in _ENDED:
            super().execute_job(job, queue)
            if _statuses(self.connection, [job.id])[job.id] not in _ENDED:
                return
        _forget(queue, job.id, self.upload_dir)

    def handle_job_success(self, job: Job, queue: Queue, *args: Any, **kwargs: Any) -> None:
        super().handle_job_success(job, queue, *args, **kwargs)
        # Another worker schedules a retry if it took this one for dead.
        queue.connection.zrem(queue.scheduled_job_registry.key, job.id)

    def handle_work_horse_killed(self, job: Job, *args: Any) -> None:
        if job.started_at and (rq_now() - job.started_at).total_seconds() > float(job.timeout or JOB_TIMEOUT_SECONDS):
            # Stuck in native code, where the child's own time limit cannot interrupt it. It would get stuck again.
            job.meta |= {"error": ("timeout", _retried(job) + 1), "retries": _retried(job)}  # keeps the attempt count
            job.save_meta()
            job.retries_left = 0


def _queue_name(settings: Settings) -> str:
    """One queue per collection, so that deployments sharing a Redis never index each other's uploads."""
    return f"contextly-ingest-{settings.collection_name}"


def _open_key(queue: Queue) -> str:
    """Every accepted job that `_reconcile` has not yet seen finished."""
    return f"contextly:open-jobs:{queue.name}"


def _stranded_key(queue: Queue) -> str:
    """When each unfinished job was first seen in none of RQ's lists."""
    return f"contextly:stranded-jobs:{queue.name}"


def _forget(queue: Queue, job_id: str, upload_dir: Path) -> None:
    """Clean up after a job that ended. RQ keeps its record, so its status can still be read."""
    queue.connection.srem(_open_key(queue), job_id)
    queue.connection.hdel(_stranded_key(queue), job_id)
    queue.connection.lrem(queue.intermediate_queue_key, 0, job_id)
    if re.fullmatch(r"[0-9a-f]{32}", job_id):
        shutil.rmtree(upload_dir / job_id, ignore_errors=True)


def _statuses(connection: Redis, job_ids: list[str]) -> dict[str, str | None]:
    pipeline = connection.pipeline(transaction=False)
    for job_id in job_ids:
        pipeline.hget(Job.key_for(job_id), "status")
    return {job_id: value.decode() if value else None for job_id, value in zip(job_ids, pipeline.execute(), strict=True)}


# Only the worker whose reading is still current gets the job.
_CLAIM = "return redis.call('HGET', KEYS[1], ARGV[1]) == ARGV[2] and redis.call('HDEL', KEYS[1], ARGV[1]) or 0"


def _reconcile(worker: Worker, queue: Queue, upload_dir: Path) -> None:
    """Restart jobs that RQ dropped, and delete uploads whose job is over.

    Several workers may do this at once, so one must claim a job before it
    restarts it. Two restarts would use up two of the job's attempts.
    """
    connection, open_key = queue.connection, _open_key(queue)
    stranded_key = _stranded_key(queue)
    folders = {path.name: path for path in upload_dir.glob("*") if re.fullmatch(r"[0-9a-f]{32}", path.name)}
    listed = [*connection.smembers(open_key), *connection.lrange(queue.intermediate_queue_key, 0, -1)]
    job_ids = sorted({as_text(job_id) for job_id in listed} | folders.keys())
    if not job_ids:
        return
    # Status, lists, status: a job unfinished both times and in no list between was not just moving on.
    before = _statuses(connection, job_ids)
    snapshot = connection.pipeline(transaction=True)
    snapshot.lrange(queue.key, 0, -1)
    snapshot.zrange(queue.started_job_registry.key, 0, -1)
    snapshot.zrange(queue.scheduled_job_registry.key, 0, -1)
    held = {entry.decode().split(":")[0] for entries in snapshot.execute() for entry in entries}
    after = _statuses(connection, job_ids)
    for job_id in job_ids:
        status, folder = after[job_id], folders.get(job_id)
        if status is None or status in _ENDED:
            if status is not None or folder is None or _age(folder) > ORPHANED_SECONDS:
                _forget(queue, job_id, upload_dir)
        elif before[job_id] is None or job_id in held:
            connection.hdel(stranded_key, job_id)
        else:
            connection.hsetnx(stranded_key, job_id, time.time())
            since = connection.hget(stranded_key, job_id)
            if since and time.time() - float(since) >= STRANDED_SECONDS and connection.eval(_CLAIM, 1, stranded_key, job_id, since):
                _restart(worker, queue, job_id)


def _age(path: Path) -> float:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return 0.0


def _restart(worker: Worker, queue: Queue, job_id: str) -> None:
    job = queue.fetch_job(job_id)
    if job is None:
        return
    logger.warning("job.recovered", job_id=job_id)
    if job.retries_left:
        job.retries_left -= 1
        pipeline = queue.connection.pipeline()
        pipeline.lrem(queue.intermediate_queue_key, 0, job_id)
        queue._enqueue_job(job, pipeline=pipeline)
        pipeline.execute()
    else:
        worker.handle_job_failure(job, queue, exc_string="lost")


def _build_worker(settings: Settings) -> _IngestWorker:
    worker = _IngestWorker(
        [_queue_name(settings)],
        # No socket timeout: RQ sets its own to fit how long it blocks waiting for a job.
        connection=_connect(settings, health_check_interval=30),
        serializer="json",
        job_class=_IngestOnlyJob,
        queue_class=_WorkerQueue,
        worker_ttl=IDLE_WAKE_SECONDS + 15,  # RQ wakes 15 seconds before this runs out
        maintenance_interval=MAINTENANCE_SECONDS,
        job_monitoring_interval=HEARTBEAT_SECONDS,
        log_job_description=False,
    )
    worker.upload_dir = settings.upload_dir.resolve()
    return worker


def run_worker(settings: Settings, burst: bool = False) -> None:
    """Take jobs until stopped. SIGTERM finishes the running job first."""
    global _worker_settings
    _worker_settings = settings
    if settings.job_queue != "redis":
        raise ValueError("`contextly worker` needs JOB_QUEUE=redis")
    _require_shared_store(settings)
    os.nice(10)  # someone is waiting for a query, nobody for an upload
    logger.info("worker.started", store="pgvector", chunker=settings.chunker, embedder=settings.resolved_embedding_provider())
    # RQ's loop also returns when it loses Redis, and only a signal should end this process.
    while True:
        try:
            _build_worker(settings).work(burst=burst, with_scheduler=True, logging_level="WARNING")
        except RedisError as exc:
            if burst:
                raise
            logger.warning("worker.redis_unavailable", error_type=type(exc).__name__)
        except StopRequested:
            break
        if burst or _IngestWorker.stopping:
            break
        try:
            time.sleep(RECONNECT_SECONDS)
        except StopRequested:  # raised by the handler RQ installed
            break
    logger.info("worker.stopped")


def _require_shared_store(settings: Settings) -> None:
    if settings.resolved_vector_store() != "pgvector":
        raise ValueError("JOB_QUEUE=redis needs DATABASE_URL: a Chroma directory supports one writing process.")


def _connect(settings: Settings, **options: Any) -> Redis:
    if not settings.redis_url:
        raise ValueError("JOB_QUEUE=redis needs REDIS_URL, for example redis://localhost:6379/0")
    return connect(settings.redis_url, **options)


def _build(settings: Settings, execute: Execute) -> RedisJobQueue:
    _require_shared_store(settings)
    connection = _connect(
        settings,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
        # Replaces a connection that a Redis restart closed. Not after a timeout, which would only delay the 503.
        retry=RedisRetry(NoBackoff(), 1, supported_errors=(RedisConnectionError,)),
    )
    return RedisJobQueue(connection, _queue_name(settings), settings.max_queued_jobs)


JOB_QUEUES.register("redis", _build)
