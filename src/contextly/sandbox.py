"""Disposable index environments with a time-to-live.

An eval run, a benchmark, or a test ingests into a sandbox instead of the
caller's collection. The sandbox is removed when the `with` block exits,
including on an exception. While a sandbox is open, a heartbeat renews its
expiry, so a run longer than the TTL is never swept by a concurrent run. A
process that dies stops the heartbeat and leaves a manifest that expires;
`sweep` removes every expired sandbox directory, and opening a new sandbox
sweeps first, so leaked local indexes cannot accumulate. A pgvector table is
dropped on exit too; one leaked by a killed process is not swept and must be
dropped by hand.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from contextly.config import Settings
from contextly.indexing.base import drop_temporary_collection
from contextly.logs import get_logger

logger = get_logger(__name__)

DEFAULT_ROOT = Path(".sandboxes")
MANIFEST = "sandbox.json"


@dataclass(frozen=True)
class Sandbox:
    id: str
    path: Path
    expires_at: float
    used: list[Settings] = field(default_factory=list, compare=False, repr=False)

    def settings(self, base: Settings) -> Settings:
        """`base` pointed at this sandbox's own Chroma directory and collection, removed on exit."""
        own = replace(
            base,
            chroma_path=self.path / "chroma",
            collection_name=f"sbx_{self.id}",
            query_log_path=None,
        )
        self.used.append(own)
        return own


@contextmanager
def sandbox(
    ttl_seconds: float = 3600,
    root: Path = DEFAULT_ROOT,
    clock: Callable[[], float] = time.time,
) -> Iterator[Sandbox]:
    """Yield a fresh sandbox and always remove it afterwards."""
    sweep(root, clock=clock)
    box = _create(root, ttl_seconds, clock)
    stop = threading.Event()
    beat = threading.Thread(target=_heartbeat, args=(box, ttl_seconds, clock, stop), daemon=True)
    beat.start()
    try:
        yield box
    finally:
        stop.set()
        try:
            for settings in {(item.resolved_vector_store(), item.database_url): item for item in box.used}.values():
                drop_temporary_collection(settings)
        finally:
            shutil.rmtree(box.path, ignore_errors=True)


def sweep(root: Path = DEFAULT_ROOT, clock: Callable[[], float] = time.time) -> list[str]:
    """Delete every sandbox past its expiry. Returns the removed ids."""
    if not root.is_dir():
        return []
    removed: list[str] = []
    now = clock()
    for folder in root.iterdir():
        manifest = folder / MANIFEST
        if not folder.is_dir():
            continue
        try:
            expires = float(json.loads(manifest.read_text(encoding="utf-8"))["expires_at"])
        except (OSError, ValueError, KeyError):
            # No readable manifest: treat an old folder as leaked, a new one as being created.
            expires = folder.stat().st_mtime + 3600
        if expires <= now:
            shutil.rmtree(folder, ignore_errors=True)
            removed.append(folder.name)
            logger.info("sandbox.expired", sandbox=folder.name)
    return removed


def _heartbeat(box: Sandbox, ttl_seconds: float, clock: Callable[[], float], stop: threading.Event) -> None:
    while not stop.wait(max(1.0, ttl_seconds / 4)):
        _write_manifest(box.path, box.id, clock(), clock() + ttl_seconds)


def _write_manifest(path: Path, box_id: str, created: float, expires: float) -> None:
    manifest = path / MANIFEST
    tmp = manifest.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps({"id": box_id, "created_at": created, "expires_at": expires}), encoding="utf-8")
        os.replace(tmp, manifest)
    except OSError:
        return  # the sandbox was removed while the heartbeat was writing


def _create(root: Path, ttl_seconds: float, clock: Callable[[], float]) -> Sandbox:
    box_id = uuid.uuid4().hex[:12]
    path = root / box_id
    path.mkdir(parents=True)
    created = clock()
    box = Sandbox(id=box_id, path=path, expires_at=created + ttl_seconds)
    _write_manifest(path, box_id, created, box.expires_at)
    return box
