"""The Redis queue with real worker processes, including ones that are killed.

Skipped unless REDIS_URL and DATABASE_URL are set; CI provides both. Each test
uses its own queue name and collection, so nothing else in Redis is touched.
"""

import os
import signal
import subprocess
import sys
import textwrap
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from contextly.config import Settings
from contextly.interfaces.api import create_app

pytestmark = pytest.mark.skipif(
    not (os.environ.get("REDIS_URL") and os.environ.get("DATABASE_URL")), reason="REDIS_URL and DATABASE_URL are not set"
)
CANARY = "zebrafinch"
DOC = b"# Policy\n\n## Refunds\n\nRefunds are allowed within 14 days.\n"

WORKER = """
    import os, signal, sys, time
    from pathlib import Path
    from contextly.config import Settings
    from contextly.jobs import redis_queue
    from contextly.logs import configure_logging
    configure_logging("INFO", "json")
    flag = Path(os.environ["TEST_DIR"]) / "flag"
    def once():
        if flag.exists():
            return False
        flag.touch()
        return True
    {patch}
    redis_queue.run_worker(
        Settings(
            embedding_provider="local-hash", vector_store="pgvector", database_url=os.environ["TEST_DATABASE_URL"],
            collection_name=os.environ["TEST_COLLECTION"], job_queue="redis", redis_url=os.environ["REDIS_URL"], upload_dir=Path(os.environ["TEST_DIR"]) / "uploads",
        ),
        burst={burst},
    )
"""


class Harness:
    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        from contextly.jobs import redis_queue

        self.module = redis_queue
        collection = f"test_{uuid.uuid4().hex[:8]}"
        self.dir = tmp_path
        self.workers: list[subprocess.Popen] = []
        self.accepted: list[str] = []
        monkeypatch.setattr(redis_queue, "RETRY_DELAYS", (1, 1, 1))
        self.settings = Settings(
            embedding_provider="local-hash", vector_store="pgvector", database_url=os.environ["DATABASE_URL"],
            collection_name=collection, generator="extractive", job_queue="redis",
            redis_url=os.environ["REDIS_URL"], upload_dir=tmp_path / "uploads", max_queued_jobs=3,
            rate_limit_per_minute=100_000,  # these tests poll fast, and all share one address
        )
        self.client = TestClient(create_app(self.settings), raise_server_exceptions=False)
        self.rag = self.client.app.state.rag  # type: ignore[attr-defined]
        self.name = self.rag.jobs._queue.name

    def upload(self, content: bytes = DOC, name: str = "a.md"):
        accepted = self.client.post("/ingest", files={"file": (name, content)})
        self.accepted += [accepted.json()["job_id"]] if accepted.status_code == 202 else []
        return accepted

    def job(self, accepted) -> dict:
        assert accepted.status_code == 202, accepted.text
        return self.client.get(accepted.json()["status_url"]).json()

    def worker(self, patch: str = "", burst: bool = True, database_url: str | None = None) -> subprocess.Popen:
        code = textwrap.dedent(WORKER).format(patch=textwrap.dedent(patch).strip(), burst=burst)
        env = {
            **os.environ, "TEST_DIR": str(self.dir), "TEST_COLLECTION": self.settings.collection_name,
            "TEST_DATABASE_URL": database_url or os.environ["DATABASE_URL"],
        }
        process = subprocess.Popen([sys.executable, "-c", code], env=env, stderr=subprocess.PIPE, text=True, start_new_session=True)
        self.workers.append(process)
        return process

    def run(self, patch: str = "") -> str:
        """One worker that exits when the queue is empty. Returns its log."""
        worker = self.worker(patch)
        _, err = worker.communicate(timeout=60)
        assert worker.returncode == 0, err
        return err

    def wait(self, accepted, *states: str, timeout: float = 40) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.job(accepted)
            if job["status"] in states:
                return job
            time.sleep(0.1)
        raise AssertionError(job)

    def texts(self) -> str:
        return " ".join(chunk.text for chunk in self.rag.store.scan())

    def close(self) -> None:
        for worker in self.workers:
            if worker.poll() is None:
                os.killpg(worker.pid, signal.SIGKILL)
                worker.wait()
        queue = self.rag.jobs._queue
        queue.connection.delete(f"contextly:open-jobs:{self.name}", f"contextly:stranded-jobs:{self.name}")
        for job_id in self.accepted:
            queue.connection.delete(f"contextly:job-result:{job_id}")
        queue.delete(delete_jobs=True)
        self.rag.store.reset()
        for connection in (self.rag.store._conn, self.rag.store._write_conn):  # type: ignore[attr-defined]
            connection.close()  # Postgres allows 100 by default, which one run of all these tests would use up

    def wait_until_no_uploads(self) -> None:
        """A worker deletes the file just after it stores the result."""
        deadline = time.monotonic() + 20
        while list(self.settings.upload_dir.iterdir()):
            assert time.monotonic() < deadline, "an upload was left on disk"
            time.sleep(0.05)

    def wait_for(self, name: str) -> None:
        """Until a worker's patch has created this file in `TEST_DIR`."""
        deadline = time.monotonic() + 30
        while not (self.dir / name).exists():
            assert time.monotonic() < deadline, f"no {name}"
            time.sleep(0.05)


@pytest.fixture
def harness(tmp_path, monkeypatch):
    opened = Harness(tmp_path, monkeypatch)
    yield opened
    opened.close()


def test_a_worker_indexes_uploads_and_reports_each_outcome(harness):
    first, damaged = harness.upload(), harness.upload(b"%PDF-1.4 " + CANARY.encode(), "b.pdf")
    assert harness.job(first)["status"] == "queued"
    log = harness.run()
    assert harness.job(first) | {"job_id": ""} == {
        "job_id": "", "status": "succeeded", "filename": "a.md", "attempts": 1, "outcome": "indexed", "chunks_written": 1, "error": None,
    }
    assert (harness.job(damaged)["attempts"], harness.job(damaged)["error"]["code"]) == (1, "unreadable_file")
    again = harness.upload()
    harness.run()
    assert harness.job(again)["outcome"] == "unchanged"
    assert list(harness.settings.upload_dir.iterdir()) == []
    assert first.headers["x-request-id"] in log and CANARY not in log and "a.md" not in log
    answer = harness.client.post("/query", json={"question": "How many days are refunds allowed?"}).json()["answer"]
    assert "14 days" in answer


def test_uploads_run_in_any_order_but_the_latest_wins(harness):
    first, second = harness.upload(b"# A\n\nfirst"), harness.upload(b"# A\n\nsecond")
    queue = harness.rag.jobs._queue
    job_ids = queue.job_ids
    queue.connection.delete(queue.key)
    queue.connection.rpush(queue.key, *reversed(job_ids))
    harness.run()
    assert (harness.job(first)["outcome"], harness.job(second)["outcome"]) == ("superseded", "indexed")
    assert "second" in harness.texts() and "first" not in harness.texts()


def test_a_child_killed_before_or_after_writing_is_retried(harness):
    for name, patch in {
        "before.md": """
            from contextly.indexing.pgvector import PgVectorStore
            PgVectorStore._insert = lambda self, *a, real=PgVectorStore._insert: os.kill(os.getpid(), signal.SIGKILL) if once() else real(self, *a)
        """,
        "after.md": """
            run_job = redis_queue.run_job
            redis_queue.run_job = lambda *a: (run_job(*a), once() and os.kill(os.getpid(), signal.SIGKILL))[0]
        """,
    }.items():
        (harness.dir / "flag").unlink(missing_ok=True)
        accepted = harness.upload(name=name)
        worker = harness.worker(patch, burst=False)
        job = harness.wait(accepted, "succeeded", "failed")
        assert (job["status"], job["attempts"], job["outcome"], job["chunks_written"]) == ("succeeded", 2, "indexed", 1), name
        worker.terminate()
        worker.communicate(timeout=20)
    assert harness.rag.store.count() == 2


def test_a_job_whose_whole_worker_died_goes_to_another_worker(harness):
    accepted = harness.upload()
    worker = harness.worker(
        """
        from contextly.indexing.embeddings import HashEmbedder
        HashEmbedder.embed_documents = lambda self, texts: (flag.touch(), time.sleep(60))
        """,
        burst=False,
    )
    deadline = time.monotonic() + 30
    while not (harness.dir / "flag").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    for pid in _tree(worker.pid):
        os.kill(pid, signal.SIGKILL)
    worker.wait()
    assert harness.job(accepted)["status"] == "running"
    # Pretend the dead worker's heartbeat and scheduler lock ran out, instead of waiting 90 seconds.
    from rq.scheduler import RQScheduler

    queue = harness.rag.jobs._queue
    queue.connection.delete(RQScheduler.get_locking_key(harness.name))
    queue.started_job_registry.cleanup(timestamp=time.time() + 200)
    assert harness.job(accepted)["status"] == "retrying"
    harness.worker(burst=False)
    job = harness.wait(accepted, "succeeded", "failed")
    assert (job["status"], job["attempts"], job["outcome"]) == ("succeeded", 2, "indexed")


def test_a_dead_workers_job_restarts_within_three_minutes(harness):
    """Too slow to wait for here; `scripts/crash_test.py` measures it."""
    worker = harness.module._build_worker(harness.settings)
    heartbeat_runs_out = worker.job_monitoring_interval + 60
    between_queue_and_start = harness.module.STRANDED_SECONDS
    abandoned_cleanup = harness.module.CLEANUP_LOCK_SECONDS
    first_retry = 10  # the fixture shortens RETRY_DELAYS
    assert worker.maintenance_interval < worker.dequeue_timeout  # every wake looks
    assert heartbeat_runs_out + between_queue_and_start + abandoned_cleanup + 3 * worker.dequeue_timeout + first_retry < 180
    queue = worker.queues[0]
    assert queue.acquire_maintenance_lock() and not queue.acquire_maintenance_lock()
    registry_lock = queue.started_job_registry.cleanup_lock_key
    queue.connection.set(registry_lock, 1, ex=300)
    worker.run_maintenance_tasks()
    # Both can be left behind by a worker killed while holding them.
    assert queue.connection.ttl(queue.registry_cleaning_key) <= abandoned_cleanup
    assert queue.connection.ttl(registry_lock) <= abandoned_cleanup
    queue.connection.delete(registry_lock)
    queue.release_maintenance_lock()


def _tree(pid: int) -> list[int]:
    """A worker and its descendants. RQ puts each job in its own session, so a group kill misses them."""
    children = Path(f"/proc/{pid}/task/{pid}/children").read_text(encoding="utf-8").split()
    return [pid, *(found for child in children for found in _tree(int(child)))]


def test_an_unreachable_database_is_retried_and_then_reported(harness):
    accepted = harness.upload(CANARY.encode())
    harness.worker(burst=False, database_url="postgresql://postgres:x@127.0.0.1:1/none")
    job = harness.wait(accepted, "failed")
    assert (job["attempts"], job["error"]["code"]) == (4, "dependency_unavailable")
    harness.wait_until_no_uploads()


def test_a_job_that_runs_too_long_is_stopped_and_not_repeated(harness, monkeypatch):
    monkeypatch.setattr(harness.module, "JOB_TIMEOUT_SECONDS", 1)
    accepted = harness.upload()
    harness.run(
        """
        from contextly.indexing.embeddings import HashEmbedder
        HashEmbedder.embed_documents = lambda self, texts: time.sleep(30)
        """
    )
    job = harness.job(accepted)
    assert (job["status"], job["attempts"], job["error"]["code"]) == ("failed", 1, "timeout")


def test_redis_never_holds_document_text_or_error_messages(harness):
    accepted = harness.upload(f"# A\n\n{CANARY}".encode())
    harness.worker(
        f"""
        from contextly.indexing.embeddings import HashEmbedder
        def fail(self, texts):
            raise ConnectionError("{CANARY} " + texts[0])
        HashEmbedder.embed_documents = fail
        """,
        burst=False,
    )
    harness.wait(accepted, "failed")
    connection = harness.rag.jobs._queue.connection
    stored = b""
    for key in connection.scan_iter(f"*{accepted.json()['job_id']}*"):
        stored += connection.dump(key)
    assert stored and CANARY.encode() not in stored


def test_a_full_queue_answers_503(harness):
    assert [harness.upload(name=f"{i}.md").status_code for i in range(4)] == [202, 202, 202, 503]
    assert len(list(harness.settings.upload_dir.iterdir())) == 3


def test_without_redis_uploads_answer_503_and_queries_still_work(harness, tmp_path):
    from dataclasses import replace

    settings = replace(harness.settings, redis_url="redis://127.0.0.1:1/0", upload_dir=tmp_path / "down")
    client = TestClient(create_app(settings), raise_server_exceptions=False)
    refused = client.post("/ingest", files={"file": ("a.md", DOC)})
    assert (refused.status_code, refused.headers["retry-after"]) == (503, "30")
    assert client.get(f"/jobs/{uuid.uuid4().hex}").status_code == 503
    assert client.post("/query", json={"question": "refunds"}).status_code == 200
    assert client.get("/health").status_code == 200
    assert not (tmp_path / "down").exists() or list((tmp_path / "down").iterdir()) == []


def test_unknown_and_malformed_job_ids_are_404(harness):
    for job_id in (uuid.uuid4().hex, "x", "a:b", "%20", "*"):
        assert harness.client.get(f"/jobs/{job_id}").status_code == 404


def test_redis_needs_a_store_that_several_processes_can_write(tmp_path):
    with pytest.raises(ValueError, match="DATABASE_URL"):
        create_app(Settings(embedding_provider="local-hash", vector_store="chroma", chroma_path=tmp_path / "c", job_queue="redis", redis_url="redis://x"))


FAST = "redis_queue.IDLE_WAKE_SECONDS, redis_queue.MAINTENANCE_SECONDS, redis_queue.STRANDED_SECONDS = 1, 0, 2"


@pytest.mark.parametrize("status", ["queued", "scheduled", "started"])
def test_a_job_that_rq_no_longer_holds_is_restarted(harness, status):
    """RQ marks a job as scheduled before it schedules it. A crash or an outage in between dropped the job for good."""
    accepted = harness.upload()
    queue, job_id = harness.rag.jobs._queue, accepted.json()["job_id"]
    queue.remove(job_id)
    queue.connection.hset(f"rq:job:{job_id}", "status", status)
    if status == "queued":  # taken off the queue by a worker that died before starting it
        queue.connection.rpush(queue.intermediate_queue_key, job_id)
    harness.worker(FAST, burst=False)
    job = harness.wait(accepted, "succeeded", "failed")
    assert (job["status"], job["attempts"], job["outcome"]) == ("succeeded", 2, "indexed")
    assert queue.connection.llen(queue.intermediate_queue_key) == 0


def test_several_workers_restart_a_lost_job_once(harness):
    """With one retry left, a second restart saw none left and failed a job that was already waiting again."""
    from concurrent.futures import ThreadPoolExecutor

    workers = [harness.module._build_worker(harness.settings) for _ in range(4)]
    job_id = harness.upload().json()["job_id"]
    queue = harness.rag.jobs._queue
    for _ in range(100):
        queue.connection.delete(queue.key)
        queue.connection.hset(f"contextly:stranded-jobs:{harness.name}", job_id, time.time() - 60)
        queue.connection.hset(f"rq:job:{job_id}", mapping={"status": "started", "retries_left": 1})
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda worker: harness.module._reconcile(worker, worker.queues[0], harness.settings.upload_dir), workers))
        assert queue.job_ids == [job_id]
        assert queue.connection.hget(f"rq:job:{job_id}", "status") == b"queued"


def test_an_ended_job_that_is_delivered_again_does_not_run(harness):
    """A worker frozen while waiting, or an upload whose confirmation was lost, delivers a job twice."""
    accepted = harness.upload()
    harness.run()
    queue, job_id, before = harness.rag.jobs._queue, accepted.json()["job_id"], harness.job(accepted)
    queue.connection.rpush(queue.key, job_id)
    log = harness.run()
    assert queue.count == 0 and queue.connection.llen(queue.intermediate_queue_key) == 0
    assert harness.job(accepted) == before and "job.started" not in log


def test_a_job_that_finishes_after_being_given_up_on_does_not_run_again(harness):
    accepted = harness.upload()
    queue, job_id = harness.rag.jobs._queue, accepted.json()["job_id"]
    patch = """
    from contextly.indexing.embeddings import HashEmbedder
    embed = HashEmbedder.embed_documents
    HashEmbedder.embed_documents = lambda self, texts: (flag.touch(), time.sleep(2), embed(self, texts))[2]
    """.replace("\n    ", "\n")
    worker = harness.worker(FAST + patch, burst=False)
    deadline = time.monotonic() + 30
    while not (harness.dir / "flag").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    queue.connection.zadd(queue.scheduled_job_registry.key, {job_id: time.time() + 4})  # another worker's retry
    before = harness.wait(accepted, "succeeded", "failed")
    time.sleep(5)
    worker.terminate()
    _, log = worker.communicate(timeout=20)
    assert log.count('"job.started"') == 1 and harness.job(accepted) == before


def test_a_permanent_error_keeps_its_reason_if_the_child_dies_before_reporting_it(harness):
    accepted = harness.upload(b"%PDF-1.4 broken", "b.pdf")
    patch = """
    run_job = redis_queue.run_job
    def report(*args):
        try:
            return run_job(*args)
        except Exception:
            if once():
                os.kill(os.getpid(), signal.SIGKILL)
            raise
    redis_queue.run_job = report
    """.replace("\n    ", "\n")
    harness.worker(FAST + patch, burst=False)
    job = harness.wait(accepted, "succeeded", "failed")
    assert (job["attempts"], job["error"]["code"]) == (2, "unreadable_file")


def test_a_finished_job_left_in_a_list_is_not_run_or_failed_again(harness):
    accepted = harness.upload(b"%PDF-1.4 broken", "b.pdf")
    harness.run()
    queue, before = harness.rag.jobs._queue, harness.job(accepted)
    queue.connection.rpush(queue.intermediate_queue_key, accepted.json()["job_id"])
    harness.worker(FAST, burst=False)
    deadline = time.monotonic() + 20
    while queue.connection.llen(queue.intermediate_queue_key) and time.monotonic() < deadline:
        time.sleep(0.1)
    time.sleep(3)
    assert queue.connection.llen(queue.intermediate_queue_key) == 0
    assert harness.job(accepted) == before


def test_a_job_whose_worker_dies_every_time_fails_and_leaves_no_file(harness):
    accepted = harness.upload()
    harness.worker(
        FAST
        + """
    from contextly.indexing.embeddings import HashEmbedder
    HashEmbedder.embed_documents = lambda self, texts: os.kill(os.getpid(), signal.SIGKILL)
    """.replace("\n    ", "\n"),
        burst=False,
    )
    job = harness.wait(accepted, "failed")
    assert (job["attempts"], job["error"]["code"]) == (4, "worker_lost")
    harness.wait_until_no_uploads()


def test_reconciling_keeps_files_of_waiting_and_just_stored_uploads(harness):
    waiting = harness.upload().json()["job_id"]
    folder = harness.settings.upload_dir
    for name, age in (("a" * 32, 60), ("b" * 32, 2 * harness.module.ORPHANED_SECONDS), ("not-ours", 1e7)):
        (folder / name).mkdir()
        os.utime(folder / name, (time.time() - age,) * 2)
    os.utime(folder / waiting, (0, 0))
    worker = harness.module._build_worker(harness.settings)
    harness.module._reconcile(worker, worker.queues[0], folder)
    assert {path.name for path in folder.iterdir()} == {waiting, "a" * 32, "not-ours"}


def test_a_child_stuck_in_native_code_is_reported_as_a_timeout(harness, monkeypatch):
    from rq.utils import now

    accepted = harness.upload()
    worker = harness.module._build_worker(harness.settings)
    job = worker.queues[0].fetch_job(accepted.json()["job_id"])
    worker.queues[0].remove(job.id)
    job.started_at = now() - __import__("datetime").timedelta(seconds=harness.module.JOB_TIMEOUT_SECONDS + 61)
    worker.handle_work_horse_killed(job, 1, 9, None)  # what RQ calls after its parent process kills the child
    worker.handle_job_failure(job, worker.queues[0], exc_string="killed")
    found = harness.job(accepted)
    assert (found["status"], found["attempts"], found["error"]["code"]) == ("failed", 1, "timeout")


@pytest.mark.parametrize("name", ["os.system", "contextly.jobs.redis_queue.run_worker"])
def test_a_worker_runs_no_other_function_named_in_redis(harness, tmp_path, name):
    from rq import Queue

    marker = tmp_path / "ran"
    queue = Queue(harness.name, connection=harness.rag.jobs._queue.connection, serializer="json")
    # Looks like one of our jobs in every other way, so that only the function name can give it away.
    job = queue.enqueue(name, f"touch {marker}", job_id=uuid.uuid4().hex, meta={"owner": "x", "source": "a.md", "retries": 0})
    queue.connection.hset(job.key, "success_callback_name", "os.abort")
    harness.run()
    assert not marker.exists() and job.get_status() == "failed"


def test_a_job_cannot_point_a_worker_at_another_file(harness, tmp_path):
    from rq import Queue

    victim = tmp_path / "victim" / "secret.md"
    victim.parent.mkdir()
    victim.write_text(CANARY, encoding="utf-8")
    queue = Queue(harness.name, connection=harness.rag.jobs._queue.connection, serializer="json")
    payload = {
        "job_id": "../victim", "path": str(victim), "source": "secret.md", "tenant": "public", "acl": ["*"], "writer_groups": None,
        "version": 99, "owner": "x", "request_id": "r",
    }
    for job_id in (uuid.uuid4().hex, "victim"):
        queue.enqueue(harness.module.execute, kwargs={"payload": payload}, job_id=job_id, meta={"owner": "x", "source": "secret.md", "retries": 0})
    harness.run()
    assert victim.exists() and CANARY not in harness.texts()


def test_a_worker_outlives_a_redis_outage_during_a_job(harness):
    """A proxy stands in for Redis, so that the outage does not touch other tests."""
    from support import TcpProxy

    with TcpProxy(os.environ["REDIS_URL"]) as proxy:
        accepted = harness.upload()
        patch = f"""
        redis_queue.HEARTBEAT_SECONDS = 1
        os.environ["REDIS_URL"] = {proxy.url!r}
        from contextly.indexing.embeddings import HashEmbedder
        embed = HashEmbedder.embed_documents
        HashEmbedder.embed_documents = lambda self, texts: (flag.touch(), time.sleep(4), embed(self, texts))[2]
        """
        worker = harness.worker(patch, burst=False)
        deadline = time.monotonic() + 30
        while not (harness.dir / "flag").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        proxy.stop()
        time.sleep(2.5)  # over several heartbeats, and back before the job ends
        assert worker.poll() is None
        proxy.start()
        job = harness.wait(accepted, "succeeded", "failed")
        assert (job["status"], job["attempts"]) == ("succeeded", 1)
        assert worker.poll() is None
        worker.terminate()
        worker.communicate(timeout=20)
        assert worker.returncode == 0


def test_a_worker_started_before_redis_waits_for_it(harness):
    from support import TcpProxy

    with TcpProxy(os.environ["REDIS_URL"]) as proxy:
        accepted = harness.upload()
        proxy.stop()
        worker = harness.worker(f'redis_queue.RECONNECT_SECONDS = 0.2; os.environ["REDIS_URL"] = {proxy.url!r}', burst=False)
        time.sleep(3)
        assert worker.poll() is None
        proxy.start()
        assert harness.wait(accepted, "succeeded", "failed")["status"] == "succeeded"
        time.sleep(1)
        proxy.stop()
        worker.terminate()
        worker.communicate(timeout=20)  # Redis being away must not keep a worker from stopping


def test_a_malformed_redis_address_does_not_print_its_password(harness):
    from dataclasses import replace

    with pytest.raises(ValueError) as refused:
        harness.module._connect(replace(harness.settings, redis_url="redis://:S3cr/et@host:6379/0"))
    assert "S3cr" not in str(refused.value) and refused.value.__cause__ is None


SECOND_ATTEMPT = """
from contextly.indexing.embeddings import HashEmbedder
from contextly.ingestion.loaders import UnreadableFile
embed, here = HashEmbedder.embed_documents, Path(os.environ["TEST_DIR"])
def wait(name):
    while not (here / name).exists():
        time.sleep(0.02)
def attempt(self, texts):
    if once():
        wait("end-first")
        {first}
    else:
        (here / "second").touch()
        wait("end-second")
        {second}
    return embed(self, texts)
HashEmbedder.embed_documents = attempt
"""


@pytest.mark.parametrize(
    ("first", "second", "retries_left", "expected"),
    [
        ("pass", "raise ConnectionError", 1, ("succeeded", None)),
        ("pass", "raise ConnectionError", 3, ("succeeded", None)),
        ("pass", "os.kill(os.getpid(), signal.SIGKILL)", 1, ("succeeded", None)),
        ("raise UnreadableFile('x')", "pass", 3, ("failed", "unreadable_file")),
    ],
)
def test_the_first_attempt_to_end_decides_the_result(harness, first, second, retries_left, expected):
    """A worker that lost Redis for a minute is taken for dead, and its job runs twice at the same time."""
    accepted = harness.upload()
    queue, job_id = harness.rag.jobs._queue, accepted.json()["job_id"]
    queue.connection.hset(f"rq:job:{job_id}", "retries_left", retries_left)
    patch = FAST + SECOND_ATTEMPT.format(first=first, second=second)
    harness.worker(patch, burst=False)
    harness.wait_for("flag")
    queue.started_job_registry.cleanup(timestamp=time.time() + 200)  # gives up on the first attempt
    harness.worker(patch, burst=False)
    harness.wait_for("second")
    (harness.dir / "end-first").touch()
    job = harness.wait(accepted, "succeeded", "failed")
    assert (job["status"], (job["error"] or {}).get("code")) == expected
    (harness.dir / "end-second").touch()
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        assert harness.job(accepted) == job
        time.sleep(0.02)
    assert list(harness.settings.upload_dir.iterdir()) == []


def test_a_job_given_up_on_stays_failed_if_its_last_attempt_wakes_up(harness):
    accepted = harness.upload()
    queue = harness.rag.jobs._queue
    queue.connection.hset(f"rq:job:{accepted.json()['job_id']}", "retries_left", 0)
    worker = harness.worker(FAST + SECOND_ATTEMPT.format(first="pass", second="pass"), burst=False)
    harness.wait_for("flag")
    queue.started_job_registry.cleanup(timestamp=time.time() + 200)
    job = harness.job(accepted)
    assert (job["status"], job["error"]["code"]) == ("failed", "worker_lost")
    (harness.dir / "end-first").touch()
    time.sleep(3)
    worker.terminate()
    worker.communicate(timeout=20)
    assert harness.job(accepted) == job


def _bad_entry(harness, kind: str) -> None:
    queue, bad_id = harness.rag.jobs._queue, uuid.uuid4().hex
    connection, bad_key = queue.connection, f"rq:job:{bad_id}"
    fields = {"data": b"x", "origin": harness.name, "status": "started", "retries_left": 1, "meta": "{}"}
    if kind == "queued id":
        connection.lpush(queue.key, b"\xff\xfe")
    elif kind == "open id":
        connection.sadd(f"contextly:open-jobs:{harness.name}", b"\xff\xfe")
    elif kind == "started id":
        connection.zadd(queue.started_job_registry.key, {b"\xff:1": 1, bad_id: 1})
    elif kind == "scheduled id":
        connection.zadd(queue.scheduled_job_registry.key, {b"\xff": 1})
    elif kind == "wrong type":
        connection.sadd(f"contextly:open-jobs:{harness.name}", bad_id)
        connection.set(bad_key, "x", ex=600)
    else:
        connection.sadd(f"contextly:open-jobs:{harness.name}", bad_id)
        connection.hset(bad_key, mapping=fields | ({"status": "bogus"} if kind != "meta" else {}))
        connection.expire(bad_key, 600)
        if kind == "started job":
            connection.zadd(queue.started_job_registry.key, {f"{bad_id}:1": 1})
        elif kind == "scheduled job":
            connection.zadd(queue.scheduled_job_registry.key, {bad_id: 1})


@pytest.mark.parametrize("lost", ["started", "scheduled"])
@pytest.mark.parametrize("kinds", [("queued id", "open id", "wrong type", "meta"), ("started id", "started job"), ("scheduled id", "scheduled job")])
def test_a_job_nobody_can_read_does_not_hold_up_the_others(harness, kinds, lost):
    """RQ's cleanup and its scheduler, like our own check, stopped at the first broken entry, on every worker."""
    accepted = harness.upload()
    queue, job_id = harness.rag.jobs._queue, accepted.json()["job_id"]
    queue.remove(job_id)
    queue.connection.hset(f"rq:job:{job_id}", "status", lost)
    if lost == "started":
        queue.connection.zadd(queue.started_job_registry.key, {f"{job_id}:1": 1})
    else:
        queue.connection.zadd(queue.scheduled_job_registry.key, {job_id: 1})
    for kind in kinds:
        _bad_entry(harness, kind)
    harness.worker(FAST + "; redis_queue.CLEANUP_LOCK_SECONDS = 2; redis_queue.RECONNECT_SECONDS = 0.2", burst=False)
    assert harness.wait(accepted, "succeeded", "failed", timeout=30)["status"] == "succeeded"
    deadline = time.monotonic() + 15
    keys = f"contextly:open-jobs:{harness.name}", queue.intermediate_queue_key, queue.started_job_registry.key, queue.scheduled_job_registry.key
    while queue.connection.exists(*keys) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not queue.connection.exists(*keys)


@pytest.mark.parametrize("place", ["queued", "started", "scheduled"])
def test_a_job_that_rq_still_holds_is_left_alone(harness, monkeypatch, place):
    """Otherwise any job that runs for 15 seconds would be started a second time."""
    monkeypatch.setattr(harness.module, "STRANDED_SECONDS", 0)
    job_id = harness.upload().json()["job_id"]
    queue = harness.rag.jobs._queue
    if place != "queued":
        queue.remove(job_id)
        entry, registry = (f"{job_id}:1", queue.started_job_registry) if place == "started" else (job_id, queue.scheduled_job_registry)
        queue.connection.zadd(registry.key, {entry: time.time() + 60})
    queue.connection.hset(f"rq:job:{job_id}", "status", place)
    worker = harness.module._build_worker(harness.settings)
    for _ in range(3):
        harness.module._reconcile(worker, worker.queues[0], harness.settings.upload_dir)
    assert queue.connection.hget(f"rq:job:{job_id}", "retries_left") == b"3"
    assert queue.job_ids == ([job_id] if place == "queued" else [])


def test_checking_for_lost_jobs_costs_the_same_for_any_number_of_waiting_jobs(harness, monkeypatch):
    from redis.connection import Connection

    queue = harness.rag.jobs._queue
    worker = harness.module._build_worker(harness.settings)
    sent = []
    send = Connection.send_packed_command
    monkeypatch.setattr(Connection, "send_packed_command", lambda self, *a, **k: (sent.append(1), send(self, *a, **k))[1])

    def round_trips() -> int:
        sent.clear()
        harness.module._reconcile(worker, worker.queues[0], harness.settings.upload_dir)
        return len(sent)

    harness.upload()
    one = round_trips()
    for _ in range(50):
        job_id = uuid.uuid4().hex
        queue.enqueue(harness.module.execute, job_id=job_id, meta={"owner": "x", "source": "a.md", "retries": 0})
        queue.connection.sadd(f"contextly:open-jobs:{harness.name}", job_id)
    assert round_trips() == one


def test_an_idle_worker_has_no_thread_that_can_delay_its_stop(harness):
    """RQ listens for remote commands on a thread. Stopping it took 60 seconds in about 1 of 40 stops, and each outage leaked one."""
    worker = harness.module._build_worker(harness.settings)
    worker.subscribe()
    try:
        assert worker.pubsub_thread is None
    finally:
        worker.unsubscribe()


@pytest.mark.skipif(not Path("/proc/self/ns/pid_for_children").exists(), reason="needs Linux")
def test_a_stop_request_works_before_redis_was_ever_reached(harness):
    """As a container's first process, a worker ignores SIGTERM until it installs a handler."""
    code = "; redis_queue.RECONNECT_SECONDS = 60; os.environ['REDIS_URL'] = 'redis://127.0.0.1:1/0'"
    code += "; signal.signal(signal.SIGTERM, signal.SIG_IGN); (flag.parent / 'up').touch()"
    worker = harness.worker(FAST + code, burst=False)
    harness.wait_for("up")
    time.sleep(2)
    worker.terminate()
    worker.communicate(timeout=10)
    assert worker.returncode == 0


def test_a_worker_calls_back_nobody_named_in_redis(harness, monkeypatch):
    accepted = harness.upload()
    job = harness.module._build_worker(harness.settings).queues[0].fetch_job(accepted.json()["job_id"])
    for name in ("success", "failure", "stopped"):
        setattr(job, f"_{name}_callback_name", "os.abort")
    assert (job.success_callback, job.failure_callback, job.stopped_callback) == (None, None, None)
    from rq.job import Job

    monkeypatch.setattr(Job, "send_webhooks", lambda *a, **k: pytest.fail("sent"))
    job.send_webhooks("finished")


def test_redis_errors_do_not_reach_a_running_job(harness, monkeypatch):
    from redis.exceptions import ConnectionError as Gone
    from rq import Worker

    def gone(*args, **kwargs):
        raise Gone("away")

    worker = harness.module._build_worker(harness.settings)
    monkeypatch.setattr(Worker, "maintain_heartbeats", gone)
    monkeypatch.setattr(Worker, "set_shutdown_requested_date", gone)
    worker.maintain_heartbeats(None, None)
    worker.set_shutdown_requested_date()


def test_an_idle_worker_that_missed_its_signal_stops_at_the_next_heartbeat(harness, monkeypatch):
    from rq.exceptions import StopRequested

    worker = harness.module._build_worker(harness.settings)
    monkeypatch.setattr(type(worker), "stopping", True)
    worker._state = "idle"
    with pytest.raises(StopRequested):
        worker.heartbeat()


def test_rqs_own_cleanup_of_half_taken_jobs_is_off(harness):
    job_id = harness.upload().json()["job_id"]
    queue = harness.rag.jobs._queue
    queue.remove(job_id)
    queue.connection.rpush(queue.intermediate_queue_key, job_id)
    worker = harness.module._build_worker(harness.settings)
    seen = queue.intermediate_queue.get_first_seen_key(job_id)
    queue.connection.set(seen, time.time() - 120, ex=600)
    worker.queues[0].intermediate_queue.cleanup(worker, worker.queues[0])
    queue.connection.delete(seen)
    assert queue.connection.lrange(queue.intermediate_queue_key, 0, -1) == [job_id.encode()]


def test_a_worker_stops_even_if_its_scheduler_process_misses_the_signal(harness):
    """A signal within a millisecond of the fork is lost, and RQ then waited for ever."""
    patch = """
    from rq.scheduler import RQScheduler
    real = RQScheduler.request_stop
    RQScheduler.request_stop = lambda self, *a: real(self, *a) if not once() else None
    """.replace("\n    ", "\n")
    worker = harness.worker(FAST + patch, burst=False)
    connection = harness.rag.jobs._queue.connection
    deadline = time.monotonic() + 30
    while len(_tree(worker.pid)) < 2 or not connection.smembers(f"rq:workers:{harness.name}"):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    time.sleep(2)
    family = _tree(worker.pid)
    worker.terminate()
    worker.communicate(timeout=15)
    assert worker.returncode == 0 and (harness.dir / "flag").exists()
    assert not [pid for pid in family if Path(f"/proc/{pid}").exists()]


def test_a_stop_before_rq_can_clean_up_leaves_no_process(harness):
    patch = """
    from rq import Worker
    Worker._install_signal_handlers = lambda self: (flag.touch(), time.sleep(60))  # just after the scheduler has started
    """.replace("\n    ", "\n")
    worker = harness.worker(FAST + patch, burst=False)
    harness.wait_for("flag")
    family = _tree(worker.pid)
    worker.terminate()
    worker.communicate(timeout=15)
    assert len(family) == 2 and not [pid for pid in family if Path(f"/proc/{pid}").exists()]


def test_a_stop_during_the_fork_leaves_no_process(harness):
    patch = """
    from multiprocessing.popen_fork import Popen
    launch = Popen._launch
    def signalled(self, process):
        launch(self, process)
        (flag.parent / "child").write_text(str(self.pid))
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(0.1)
    Popen._launch = signalled
    """.replace("\n    ", "\n")
    worker = harness.worker(FAST + patch, burst=False)
    worker.communicate(timeout=30)
    child = (harness.dir / "child").read_text(encoding="utf-8")
    assert worker.returncode == 0 and not Path(f"/proc/{child}").exists()


def test_a_broken_time_does_not_stop_recovery(harness):
    accepted, other = harness.upload(), harness.upload(name="b.md")
    queue = harness.rag.jobs._queue
    for upload in (accepted, other):
        job_id = upload.json()["job_id"]
        queue.remove(job_id)
        queue.connection.hset(f"rq:job:{job_id}", "status", "started")
    queue.connection.hset(f"contextly:stranded-jobs:{harness.name}", accepted.json()["job_id"], "x")
    harness.worker(FAST, burst=False)
    for upload in (accepted, other):
        assert harness.wait(upload, "succeeded", "failed")["status"] == "succeeded"


def test_a_short_outage_does_not_lose_the_result_of_the_last_attempt(harness):
    from support import TcpProxy

    with TcpProxy(os.environ["REDIS_URL"]) as proxy:
        accepted = harness.upload()
        harness.rag.jobs._queue.connection.hset(f"rq:job:{accepted.json()['job_id']}", "retries_left", 0)
        patch = f"""
        os.environ["REDIS_URL"] = {proxy.url!r}
        record = redis_queue._record
        redis_queue._record = lambda *a: (once() and time.sleep(0.5), record(*a))[1]
        """
        harness.worker(patch, burst=False)
        harness.wait_for("flag")
        proxy.stop()
        time.sleep(2)
        proxy.start()
        assert harness.wait(accepted, "succeeded", "failed")["status"] == "succeeded"


def test_a_result_outlives_the_record_that_says_the_job_never_ended(harness):
    accepted = harness.upload()
    job_id, connection = accepted.json()["job_id"], harness.rag.jobs._queue.connection
    # What a worker leaves behind if it dies just after the job stored its result.
    harness.module._record(connection, job_id, {"status": "succeeded", "outcome": "indexed", "chunks_written": 1, "attempts": 1})
    connection.hset(f"rq:job:{job_id}", "status", "started")
    harness.rag.jobs._queue.remove(job_id)
    assert connection.ttl(f"contextly:job-result:{job_id}") == -1  # no worker may run for a week
    worker = harness.module._build_worker(harness.settings)
    harness.module._reconcile(worker, worker.queues[0], harness.settings.upload_dir)
    assert harness.job(accepted)["status"] == "succeeded"
    assert list(harness.settings.upload_dir.iterdir()) == []
    assert 0 < connection.ttl(f"rq:job:{job_id}") < connection.ttl(f"contextly:job-result:{job_id}")


@pytest.mark.parametrize("stored", ["[1]", '"x"', "{broken", '{"status": "failed", "attempts": 1, "error_code": "made_up"}', '{"other": 1}'])
def test_a_forged_result_is_404(harness, stored):
    accepted = harness.upload()
    harness.rag.jobs._queue.connection.set(f"contextly:job-result:{accepted.json()['job_id']}", stored)
    assert harness.client.get(accepted.json()["status_url"]).status_code == 404


def test_a_queued_job_without_an_owner_is_dropped_and_the_next_one_runs(harness):
    queue = harness.rag.jobs._queue
    job_id = uuid.uuid4().hex
    queue.enqueue(harness.module.execute, job_id=job_id, meta={})
    accepted = harness.upload()
    log = harness.run()
    assert harness.job(accepted)["status"] == "succeeded"
    assert "job.unreadable" in log and "worker.redis_unavailable" not in log and queue.connection.ttl(f"rq:job:{job_id}") > 0
