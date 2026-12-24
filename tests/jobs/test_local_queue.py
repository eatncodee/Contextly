"""The in-process queue: states, retries, limits, and shutdown."""

import threading
import time

import pytest

from contextly.jobs.base import IngestJob, JobFailed, JobResult, QueueFull, QueueUnavailable
from contextly.jobs.local import LocalJobQueue
from contextly.resilience import TransientError


def _job(name: str, tmp_path) -> IngestJob:
    folder = tmp_path / name
    folder.mkdir()
    (folder / "upload.md").write_text("x", encoding="utf-8")
    return IngestJob(name, str(folder / "upload.md"), "a.md", "t", ("*",), None, 1, "t/k", "r")


def _wait(queue: LocalJobQueue, job_id: str, *states: str):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status = queue.status(job_id)
        if status is not None and status.status in states:
            return status
        time.sleep(0.005)
    raise AssertionError(f"{job_id} is {queue.status(job_id)}")


def test_a_temporary_failure_is_retried_until_it_works(tmp_path):
    calls = []

    def execute(job):
        calls.append(job.job_id)
        if len(calls) < 3:
            raise TransientError("down")
        return JobResult("indexed", 2)

    queue = LocalJobQueue(execute, 10, delays=(0.01, 0.01, 0.01))
    queue.enqueue(_job("a", tmp_path))
    status = _wait(queue, "a", "succeeded", "failed")
    assert (status.status, status.attempts, status.outcome, status.chunks_written) == ("succeeded", 3, "indexed", 2)


def test_retries_end_and_then_the_upload_is_removed(tmp_path):
    def execute(job):
        raise TransientError("down")

    queue = LocalJobQueue(execute, 10, delays=(0.01, 0.01, 0.01))
    queue.enqueue(_job("a", tmp_path))
    status = _wait(queue, "a", "failed")
    assert (status.attempts, status.error_code) == (4, "dependency_unavailable")
    assert not (tmp_path / "a").exists()


def test_a_final_failure_is_not_retried_and_does_not_stop_the_queue(tmp_path):
    def execute(job):
        if job.job_id == "a":
            raise JobFailed("unreadable_file")
        return JobResult("indexed", 1)

    queue = LocalJobQueue(execute, 10)
    queue.enqueue(_job("a", tmp_path))
    queue.enqueue(_job("b", tmp_path))
    failed = _wait(queue, "a", "failed")
    assert (failed.attempts, failed.error_code) == (1, "unreadable_file")
    assert _wait(queue, "b", "succeeded").chunks_written == 1


def test_a_retrying_job_does_not_hold_up_the_next_one(tmp_path):
    def execute(job):
        if job.job_id == "a":
            raise TransientError("down")
        return JobResult("indexed", 1)

    queue = LocalJobQueue(execute, 10, delays=(60,))
    queue.enqueue(_job("a", tmp_path))
    queue.enqueue(_job("b", tmp_path))
    _wait(queue, "b", "succeeded")
    assert _wait(queue, "a", "retrying").attempts == 1
    queue.close()
    assert not (tmp_path / "a").exists()


def test_the_queue_refuses_work_when_full_and_after_closing(tmp_path):
    gate, started = threading.Event(), threading.Event()

    def execute(job):
        started.set()
        gate.wait(5)
        return JobResult("indexed", 1)

    queue = LocalJobQueue(execute, max_queued=1)
    queue.enqueue(_job("running", tmp_path))
    started.wait(5)
    queue.enqueue(_job("waiting", tmp_path))
    with pytest.raises(QueueFull):
        queue.check_capacity()
    with pytest.raises(QueueFull):
        queue.enqueue(_job("extra", tmp_path))
    gate.set()
    queue.close()
    assert queue.status("running").status == "succeeded"
    with pytest.raises(QueueUnavailable):
        queue.check_capacity()


def test_old_finished_statuses_are_forgotten(tmp_path):
    queue = LocalJobQueue(lambda job: JobResult("indexed", 1), 100)
    queue.max_finished = 3
    for name in "abcde":
        queue.enqueue(_job(name, tmp_path))
    _wait(queue, "e", "succeeded")
    assert [queue.status(name) is None for name in "abcde"] == [True, True, False, False, False]
