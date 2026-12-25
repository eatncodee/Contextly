"""Stored uploads: which names are accepted, and which leftovers are swept."""

import os
import time

import pytest

from contextly.app import ProductionRAG, _sweep_uploads
from contextly.config import Settings
from contextly.ingestion.loaders import InvalidFilename, load_bytes
from contextly.jobs.base import JobResult
from contextly.jobs.local import LocalJobQueue
from contextly.security import Principal


def _aged(path, seconds):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")
    for item in (path, path.parent):
        os.utime(item, (time.time() - seconds, time.time() - seconds))
    return path


def test_the_sweep_removes_old_uploads_and_nothing_else(tmp_path):
    old = _aged(tmp_path / ("a" * 32) / "upload.md", 1000)
    kept = [
        _aged(tmp_path / ("b" * 32) / "upload.md", 10),
        _aged(tmp_path / "chroma" / "chroma.sqlite3", 1000),
        _aged(tmp_path / "logs" / "upload.md", 1000),
        _aged(tmp_path / ("c" * 32) / "notes.md", 1000),
        _aged(tmp_path / "file.md", 1000),
    ]
    _sweep_uploads(tmp_path, 100)
    assert not old.parent.exists()
    assert all(path.exists() for path in kept)
    _sweep_uploads(tmp_path / "missing", 100)


@pytest.mark.parametrize("name", ["a\0b.md", "a\nb.md", "x" * 300 + ".md", "\ud800.md"])
def test_names_that_cannot_be_stored_are_refused(tmp_path, name):
    rag = ProductionRAG(
        Settings(embedding_provider="local-hash", vector_store="chroma", chroma_path=tmp_path / "c", upload_dir=tmp_path / "u")
    )
    with pytest.raises(InvalidFilename):
        rag.submit_upload(name, b"# A", Principal())


def test_nul_characters_are_removed_from_text():
    assert load_bytes("a.txt", b"a\0b").pages[0].text == "ab"


def test_an_upload_still_running_at_shutdown_leaves_no_file(tmp_path, monkeypatch):
    import threading

    from test_local_queue import _job, _wait

    release = threading.Event()
    queue = LocalJobQueue(lambda job: release.wait(10) and JobResult("indexed", 1), 5)
    queue.enqueue(_job("slow", tmp_path))
    _wait(queue, "slow", "running")
    assert queue._thread is not None
    monkeypatch.setattr(queue._thread, "join", lambda timeout: None)  # the 30 seconds are over
    queue.close()
    release.set()
    assert not (tmp_path / "slow").exists()
