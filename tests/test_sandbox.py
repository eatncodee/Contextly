"""Sandboxes are removed on exit, on error, and by TTL when a process leaks them."""

from pathlib import Path

import pytest

from contextly.config import Settings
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


def test_on_close_runs_before_removal(tmp_path: Path):
    seen: list[bool] = []
    with sandbox(root=tmp_path, on_close=lambda box: seen.append(box.path.exists())):
        pass
    assert seen == [True]


def test_sweep_removes_only_expired_sandboxes(tmp_path: Path):
    now = [1000.0]
    leaked = sandbox(ttl_seconds=60, root=tmp_path, clock=lambda: now[0])
    box = leaked.__enter__()
    assert sweep(tmp_path, clock=lambda: 1030.0) == []
    assert sweep(tmp_path, clock=lambda: 1061.0) == [box.id]
    assert not box.path.exists()
