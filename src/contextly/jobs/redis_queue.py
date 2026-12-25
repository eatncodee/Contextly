"""Uploads queued in Redis and run by separate worker processes, using RQ.

Redis holds the job record, never the document: the API and the workers share
`UPLOAD_DIR`. Payloads are JSON, and a worker runs `execute` and no other
function, because RQ would import and call any name it finds in Redis. Whoever
can write to Redis can still forge jobs, so it must not be reachable by others.

A worker forks a child per job, so a crash or a stuck parser ends that child
only. RQ alone can lose a job when a process or Redis stops at the wrong
moment, so every worker also runs `_reconcile`, which restarts any unfinished
job that RQ no longer holds and deletes uploads whose job is over.

RQ can also run a job twice at once, because a worker cut off from Redis is
taken for dead, and it lets the later attempt overwrite the earlier one's
status. So a job's result is what `_record` stored first, not what RQ says.
"""

from __future__ import annotations

import contextlib
import json
import math
import multiprocessing
import os
import re
import shutil
import signal
import time
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError, ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError
from redis.retry import Retry as RedisRetry
from rq import Queue, Retry, Worker, get_current_job
from rq.exceptions import NoSuchJobError, StopRequested, TimeoutFormatError
from rq.intermediate_queue import IntermediateQueue
from rq.job import Job
from rq.timeouts import BaseTimeoutException
from rq.utils import now as rq_now
from rq.worker import WorkerStatus

from contextly.config import Settings
from contextly.indexing.base import open_store
from contextly.indexing.embeddings import build_embedder
from contextly.ingestion.strategies import build_chunker
from contextly.jobs.base import (
    ERROR_MESSAGES,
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
from contextly.resilience import RetryPolicy, call_with_retry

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
# The work is done by then, so wait up to about 30 seconds for Redis before giving it up.
RECORD_RETRY = RetryPolicy(max_attempts=6, base_delay=1.0, max_delay=16.0)

_STATES: dict[str, JobState] = {"started": "running", "scheduled": "retrying"}
_ENDED = frozenset({"finished", "failed", "stopped", "canceled"})
_WAITING = frozenset({"created", "queued", "deferred", "scheduled", "rate_limited", "ready_to_enqueue"})
# An entry in one of RQ's lists. Its registry of started jobs adds the execution's id.
_ENTRY = re.compile(rb"([0-9a-f]{32})(:[\w-]+)?")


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
            job = _load(self._connection, job_id)
            if job is None:
                return None
            common: dict[str, Any] = {"job_id": job_id, "owner": job.meta["owner"], "source": job.meta["source"]}
            result = _result(job)
            if result is not None:
                return _stored_status(common, result)
        except _Unreadable:
            return None
        except RedisError as exc:
            raise QueueUnavailable("Redis is not reachable") from exc
        state = str(job.get_status(refresh=False).value)
        attempts = _retried(job) + (state not in _WAITING)
        waiting: JobState = "retrying" if attempts else "queued"
        return JobStatus(**common, attempts=attempts, status=_STATES.get(state, waiting))

    def close(self) -> None:
        self._connection.close()


_worker_settings: Settings | None = None


def execute(payload: dict[str, Any]) -> None:
    """Run one attempt inside a worker's child process.

    A final failure is recorded, not raised, because raising is how RQ is told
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
            done = run_job(job, settings, lambda: _open_index(settings))
            result = {"status": "succeeded", "outcome": done.outcome, "chunks_written": done.chunks_written}
        except JobFailed as exc:
            result = {"status": "failed", "error_code": "timeout" if _timed_out(exc) else exc.code}
        except Exception as exc:
            current.meta["error"] = ("dependency_unavailable", attempt)
            current.save_meta()
            if not current.retries_left:
                logger.exception("job.failed", reason="dependency_unavailable")
            raise RetryLater(type(exc).__name__) from None
        call_with_retry(
            lambda: _record(current.connection, current.id, result | {"attempts": attempt}),
            RECORD_RETRY,
            is_transient=lambda exc: isinstance(exc, (RedisConnectionError, RedisTimeoutError)),
        )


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


class _Unreadable(ValueError):
    """An entry in Redis that is not one of our jobs."""


@contextlib.contextmanager
def _untrusted() -> Iterator[None]:
    """Tells a broken entry, which will never work, from Redis being unavailable."""
    try:
        yield
    except (ArithmeticError, AttributeError, LookupError, TypeError, ValueError, TimeoutFormatError) as exc:
        raise _Unreadable(type(exc).__name__) from None
    except ResponseError as exc:
        if not _is_wrong_type(exc):
            raise
        raise _Unreadable("wrong type") from None


def _is_wrong_type(exc: ResponseError) -> bool:
    return str(exc).startswith("WRONGTYPE")


@_untrusted()
def _load(connection: Redis, job_id: str) -> Job | None:
    try:
        job = _IngestOnlyJob.fetch(job_id, connection=connection, serializer="json")
    except NoSuchJobError:
        return None
    if not {"owner", "source"} <= job.meta.keys():
        raise _Unreadable("no owner")
    _retried(job)
    return job


def _result_key(job_id: str) -> str:
    return f"contextly:job-result:{job_id}"


def _record(connection: Redis, job_id: str, result: dict[str, Any]) -> dict[str, Any]:
    """Store how a job ended, unless an earlier attempt already did. Returns the result that counts."""
    key = _result_key(job_id)
    if connection.set(key, json.dumps(result), nx=True):  # `_forget` sets when it expires
        return result
    return json.loads(connection.get(key) or json.dumps(result))


@_untrusted()
def _result(job: Job) -> dict[str, Any] | None:
    """How the job ended, or None while it has not. If RQ gave up on it, this records that."""
    stored = job.connection.get(_result_key(job.id))
    if stored:
        return json.loads(stored)
    if job.get_status(refresh=False) not in _ENDED:
        return None
    attempts = _retried(job) + 1
    # A killed process records nothing, so no error noted by the last attempt means it was lost.
    noted, during = job.meta.get("error") or ("", 0)
    error = noted if during == attempts else "worker_lost"
    return _record(job.connection, job.id, {"status": "failed", "error_code": error, "attempts": attempts})


@_untrusted()
def _stored_status(common: dict[str, Any], result: dict[str, Any]) -> JobStatus:
    found = JobStatus(**common, **result)
    if found.error_code is not None and found.error_code not in ERROR_MESSAGES:
        raise _Unreadable("unknown error code")
    return found


def _ended(connection: Redis, job_id: str) -> bool:
    job = _load(connection, job_id)
    return job is not None and _result(job) is not None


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
    forking = False

    def request_stop(self, signum: Any, frame: Any) -> None:
        _IngestWorker.stopping = True  # RQ's own flag stays unset when the worker is idle
        if not self.forking:
            super().request_stop(signum, frame)

    def _start_scheduler(self, *args: Any, **kwargs: Any) -> None:
        with _finish_forking():
            super()._start_scheduler(*args, **kwargs)

    def subscribe(self) -> None:
        """Nobody sends workers commands through Redis, and stopping the listener could take RQ 60 seconds."""

    def heartbeat(self, *args: Any, **kwargs: Any) -> None:
        # The signal arrives as an exception, which redis-py swallows if it is handling a lost connection.
        if self.stopping and self.get_state() != WorkerStatus.BUSY:
            raise StopRequested
        super().heartbeat(*args, **kwargs)

    def set_shutdown_requested_date(self) -> None:
        with contextlib.suppress(RedisError):  # informational, and must not end the running job
            super().set_shutdown_requested_date()

    def stop_scheduler(self) -> None:
        _stop_scheduler()

    def run_maintenance_tasks(self) -> None:
        queue = self.queues[0]
        self.connection.expire(queue.started_job_registry.cleanup_lock_key, CLEANUP_LOCK_SECONDS, lt=True)
        _discard_unreadable(queue, self.upload_dir)
        with _finish_forking():  # it starts the scheduler again if that died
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
        try:
            if not _ended(self.connection, job.id):
                super().execute_job(job, queue)
                if not _ended(self.connection, job.id):
                    return
        except _Unreadable:
            logger.warning("job.unreadable", job_id=job.id)
        _forget(queue, job.id, self.upload_dir)

    def handle_work_horse_killed(self, job: Job, *args: Any) -> None:
        if job.started_at and (rq_now() - job.started_at).total_seconds() > float(job.timeout or JOB_TIMEOUT_SECONDS):
            # Stuck in native code, where the child's own time limit cannot interrupt it. It would get stuck again.
            job.meta |= {"error": ("timeout", _retried(job) + 1), "retries": _retried(job)}  # keeps the attempt count
            job.save_meta()
            job.retries_left = 0


@contextlib.contextmanager
def _finish_forking() -> Iterator[None]:
    """Hold back a stop request, whose exception would make this process lose track of a child it just forked."""
    _IngestWorker.forking = True
    try:
        yield
    finally:
        _IngestWorker.forking = False
    if _IngestWorker.stopping:
        raise StopRequested


def _queue_name(settings: Settings) -> str:
    """One queue per collection, so that deployments sharing a Redis never index each other's uploads."""
    return f"contextly-ingest-{settings.collection_name}"


def _open_key(queue: Queue) -> str:
    """Every accepted job that `_reconcile` has not yet seen finished."""
    return f"contextly:open-jobs:{queue.name}"


def _stranded_key(queue: Queue) -> str:
    """When each unfinished job was first seen in none of RQ's lists."""
    return f"contextly:stranded-jobs:{queue.name}"


def _discard(queue: Queue, entry: str | bytes) -> None:
    """Take an entry out of every list, ours and RQ's."""
    pipeline = queue.connection.pipeline()
    pipeline.srem(_open_key(queue), entry)
    pipeline.lrem(queue.key, 0, entry)  # type: ignore[arg-type]
    pipeline.lrem(queue.intermediate_queue_key, 0, entry)  # type: ignore[arg-type]
    pipeline.zrem(queue.scheduled_job_registry.key, entry)
    pipeline.zrem(queue.started_job_registry.key, entry)
    pipeline.execute()


def _forget(queue: Queue, job_id: str, upload_dir: Path) -> None:
    """Clean up after a job that is over. Its status can still be read until RQ's record expires."""
    _discard(queue, job_id)
    queue.connection.hdel(_stranded_key(queue), job_id)
    # The result must outlive RQ's record, which alone would say that the job never ended.
    queue.connection.expire(_result_key(job_id), KEEP_SECONDS + 3600)
    queue.connection.expire(Job.key_for(job_id), KEEP_SECONDS)
    if _ENTRY.fullmatch(job_id.encode()):
        shutil.rmtree(upload_dir / job_id, ignore_errors=True)


def _discard_unreadable(queue: Queue, upload_dir: Path) -> None:
    """RQ's cleanup and its scheduler stop at the first job they cannot read, and leave all others waiting."""
    connection: Any = queue.connection
    started = connection.zrange(queue.started_job_registry.key, 0, -1)
    due = connection.zrangebyscore(queue.scheduled_job_registry.key, "-inf", time.time())
    for entry, has_execution in [*((entry, True) for entry in started), *((entry, False) for entry in due)]:
        found = _ENTRY.fullmatch(entry)
        if found is None or bool(found[2]) != has_execution:
            _discard(queue, entry)
            continue
        try:
            _load(connection, found[1].decode())
        except _Unreadable:
            logger.warning("job.unreadable", job_id=found[1].decode())
            _discard(queue, entry)
            _forget(queue, found[1].decode(), upload_dir)


def _phases(connection: Redis, job_ids: list[str]) -> dict[str, str | None]:
    """`open`, `ended`, `unreadable`, or None for a job that Redis does not know."""
    pipeline = connection.pipeline(transaction=False)
    for job_id in job_ids:
        pipeline.hget(Job.key_for(job_id), "status")
        pipeline.exists(_result_key(job_id))
    replies = pipeline.execute(raise_on_error=False)
    return {job_id: _phase(*replies[2 * i : 2 * i + 2]) for i, job_id in enumerate(job_ids)}


def _phase(status: Any, has_result: Any) -> str | None:
    for reply in (status, has_result):
        if isinstance(reply, ResponseError) and not _is_wrong_type(reply):
            raise reply
    if status is None:
        return None
    known = status.decode(errors="replace") if isinstance(status, bytes) else ""
    if known in _ENDED or (has_result and known):
        return "ended"
    return "open" if known == "started" or known in _WAITING else "unreadable"


# Only the worker whose reading is still current gets the job.
_CLAIM = "return redis.call('HGET', KEYS[1], ARGV[1]) == ARGV[2] and redis.call('HDEL', KEYS[1], ARGV[1]) or 0"


def _reconcile(worker: Worker, queue: Queue, upload_dir: Path) -> None:
    """Restart jobs that RQ dropped, and delete uploads whose job is over.

    Several workers may do this at once, so one must claim a job before it
    restarts it. Two restarts would use up two of the job's attempts.
    """
    connection: Any = queue.connection
    stranded_key = _stranded_key(queue)
    folders = {path.name: path for path in upload_dir.glob("*") if re.fullmatch(r"[0-9a-f]{32}", path.name)}
    job_ids = set(folders)
    for entry in [*connection.smembers(_open_key(queue)), *connection.lrange(queue.intermediate_queue_key, 0, -1)]:
        if re.fullmatch(rb"[0-9a-f]{32}", entry):
            job_ids.add(entry.decode())
        else:
            _discard(queue, entry)
    if not job_ids:
        return
    ordered = sorted(job_ids)
    # Phase, lists, phase: a job unfinished both times and in no list between was not just moving on.
    before = _phases(connection, ordered)
    snapshot = connection.pipeline(transaction=True)
    snapshot.lrange(queue.key, 0, -1)
    snapshot.zrange(queue.started_job_registry.key, 0, -1)
    snapshot.zrange(queue.scheduled_job_registry.key, 0, -1)
    held = {entry.split(b":")[0].decode(errors="replace") for entries in snapshot.execute() for entry in entries}
    after = _phases(connection, ordered)
    accounted_for = []
    for job_id in ordered:
        phase, folder = after[job_id], folders.get(job_id)
        try:
            if phase is None:
                if folder is None or _age(folder) > ORPHANED_SECONDS:
                    _forget(queue, job_id, upload_dir)
            elif phase == "ended":
                _ended(connection, job_id)  # records the result of a job that RQ gave up on
                _forget(queue, job_id, upload_dir)
            elif phase == "unreadable":
                raise _Unreadable
            elif before[job_id] is None or job_id in held:
                accounted_for.append(job_id)
            elif _claim_stranded(connection, stranded_key, job_id):
                _restart(worker, queue, job_id)
        except _Unreadable:
            logger.warning("job.unreadable", job_id=job_id)
            _forget(queue, job_id, upload_dir)
    if accounted_for:
        connection.hdel(stranded_key, *accounted_for)


def _claim_stranded(connection: Redis, stranded_key: str, job_id: str) -> bool:
    connection.hsetnx(stranded_key, job_id, time.time())
    since = connection.hget(stranded_key, job_id)
    try:
        if not since or time.time() - float(since) < STRANDED_SECONDS:
            return False
    except ValueError:
        connection.hdel(stranded_key, job_id)  # the next look starts counting again
        return False
    return bool(connection.eval(_CLAIM, 1, stranded_key, job_id, since))


def _age(path: Path) -> float:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return 0.0


def _restart(worker: Worker, queue: Queue, job_id: str) -> None:
    job = _load(queue.connection, job_id)
    if job is None:
        raise _Unreadable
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
    with contextlib.suppress(StopRequested):
        # RQ installs its handlers only once it has reached Redis, and a container's first process ignores SIGTERM until then.
        for wanted in (signal.SIGTERM, signal.SIGINT):
            signal.signal(wanted, _stop)
        logger.info("worker.started", store="pgvector", chunker=settings.chunker, embedder=settings.resolved_embedding_provider())
        # RQ's loop also returns when it loses Redis, and only a signal should end this process.
        while not _IngestWorker.stopping:
            try:
                _build_worker(settings).work(burst=burst, with_scheduler=True, logging_level="WARNING")
            except RedisError as exc:
                if burst:
                    raise
                logger.warning("worker.redis_unavailable", error_type=type(exc).__name__)
            if burst or _IngestWorker.stopping:
                break
            time.sleep(RECONNECT_SECONDS)
    _stop_scheduler()  # still there if the signal came before RQ was ready to clean up
    logger.info("worker.stopped")


def _stop(signum: Any, frame: Any) -> None:
    _IngestWorker.stopping = True
    if not _IngestWorker.forking:
        raise StopRequested


def _stop_scheduler() -> None:
    """RQ asks once and then waits for ever, but a process that has just been forked can miss a signal."""
    for process in multiprocessing.active_children():
        while process.is_alive():
            process.terminate()
            process.join(1)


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
