"""Sandboxes are removed on exit, on error, and by TTL when a process leaks them."""

from pathlib import Path

import pytest

from contextly.config import Settings
from contextly.resilience import TransientError
from contextly.sandbox import sandbox, sweep


def test_sandbox_is_removed_on_exit_and_on_error(tmp_path: Path):
    with sandbox(root=tmp_path) as box:
        assert box.path.is_dir()
        settings = box.settings(Settings())
        assert settings.chroma_path == box.path / "chroma"
        assert settings.collection_name == f"sbx_{box.id}"
        assert settings.query_log_path is None
    assert not box.path.exists()
    with pytest.raises(RuntimeError), sandbox(root=tmp_path) as failing:
        raise RuntimeError("boom")
    assert not failing.path.exists()


def test_the_directory_is_removed_when_the_database_cannot_be_reached(tmp_path: Path):
    base = Settings(vector_store="pgvector", database_url="postgresql://user:secret@127.0.0.1:1/none")
    with pytest.raises(TransientError), sandbox(root=tmp_path) as box:
        box.settings(base)
    assert not box.path.exists()
    assert "secret" not in repr(box)


def test_sweep_removes_only_expired_sandboxes(tmp_path: Path):
    now = [1000.0]
    leaked = sandbox(ttl_seconds=60, root=tmp_path, clock=lambda: now[0])
    box = leaked.__enter__()
    assert sweep(tmp_path, clock=lambda: 1030.0) == []
    assert sweep(tmp_path, clock=lambda: 1061.0) == [box.id]
    assert not box.path.exists()


def test_an_open_sandbox_is_renewed_and_survives_a_concurrent_sweep(tmp_path: Path):
    now = [0.0]
    with sandbox(ttl_seconds=2, root=tmp_path, clock=lambda: now[0]) as box:
        now[0] = 100.0
        import json
        import time

        deadline = time.time() + 5
        while time.time() < deadline:
            expires = json.loads((box.path / "sandbox.json").read_text())["expires_at"]
            if expires > 100:
                break
            time.sleep(0.1)
        assert sweep(tmp_path, clock=lambda: 101.0) == []
        assert box.path.exists()
