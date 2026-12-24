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
    redis_queue.QUEUE_NAME = os.environ["TEST_QUEUE"]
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
            collection_name=os.environ["TEST_COLLECTION"], job_queue="redis", redis_url=os.environ["REDIS_URL"],
        ),
        burst={burst},
    )
"""


class Harness:
    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        from contextly.jobs import redis_queue

        self.module = redis_queue
        self.name = f"test-{uuid.uuid4().hex[:8]}"
        self.dir = tmp_path
        self.workers: list[subprocess.Popen] = []
        monkeypatch.setattr(redis_queue, "QUEUE_NAME", self.name)
        monkeypatch.setattr(redis_queue, "RETRY_DELAYS", (1, 1, 1))
        self.settings = Settings(
            embedding_provider="local-hash", vector_store="pgvector", database_url=os.environ["DATABASE_URL"],
            collection_name=self.name.replace("-", "_"), generator="extractive", job_queue="redis",
            redis_url=os.environ["REDIS_URL"], upload_dir=tmp_path / "uploads", max_queued_jobs=3,
        )
        self.client = TestClient(create_app(self.settings), raise_server_exceptions=False)
        self.rag = self.client.app.state.rag  # type: ignore[attr-defined]

    def upload(self, content: bytes = DOC, name: str = "a.md"):
        return self.client.post("/ingest", files={"file": (name, content)})

    def job(self, accepted) -> dict:
        assert accepted.status_code == 202, accepted.text
        return self.client.get(accepted.json()["status_url"]).json()

    def worker(self, patch: str = "", burst: bool = True, database_url: str | None = None) -> subprocess.Popen:
        code = textwrap.dedent(WORKER).format(patch=textwrap.dedent(patch).strip(), burst=burst)
        env = {
            **os.environ, "TEST_QUEUE": self.name, "TEST_DIR": str(self.dir), "TEST_COLLECTION": self.settings.collection_name,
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
        self.rag.jobs._queue.delete(delete_jobs=True)
        self.rag.store.reset()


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
            discard = redis_queue.run_job.__globals__["discard"]
            redis_queue.run_job.__globals__["discard"] = lambda job: (discard(job), once() and os.kill(os.getpid(), signal.SIGKILL))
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
    between_queue_and_start = 60
    first_retry = 10  # the fixture shortens RETRY_DELAYS
    assert worker.maintenance_interval < worker.dequeue_timeout  # every wake looks
    assert heartbeat_runs_out + between_queue_and_start + 2 * worker.dequeue_timeout + first_retry < 180
    queue = worker.queues[0]
    assert queue.acquire_maintenance_lock() and not queue.acquire_maintenance_lock()
    assert queue.connection.ttl(queue.registry_cleaning_key) <= 30  # left behind by a worker killed while holding it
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
    assert list(harness.settings.upload_dir.iterdir()) == []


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
