"""Durable conversation memory for the agent (stdlib SQLite).

Each thread belongs to one tenant. A thread's turns survive process restarts,
so a follow-up question resolves against what was asked and answered before.
Every agent run also records its step trace, so an interrupted run leaves an
inspectable record of how far it got.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    thread_id TEXT NOT NULL,
    tenant TEXT NOT NULL,
    idx INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    citations TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    PRIMARY KEY (thread_id, idx)
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    tenant TEXT NOT NULL,
    question TEXT NOT NULL,
    status TEXT NOT NULL,
    steps TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);
"""


class ThreadOwnershipError(PermissionError):
    pass


@dataclass(frozen=True)
class Turn:
    role: str
    content: str
    citations: list[dict]


class ConversationMemory:
    def __init__(self, path: Path | str = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.executescript(_SCHEMA)
        self._lock = threading.Lock()

    def history(self, thread_id: str, tenant: str, last: int = 6) -> list[Turn]:
        self._check_owner(thread_id, tenant)
        with self._lock:
            rows = self._conn.execute(
                "SELECT role, content, citations FROM turns WHERE thread_id = ? ORDER BY idx DESC LIMIT ?",
                (thread_id, last),
            ).fetchall()
        return [Turn(role, content, json.loads(citations)) for role, content, citations in reversed(rows)]

    def append(self, thread_id: str, tenant: str, role: str, content: str, citations: list[dict] | None = None) -> None:
        self._check_owner(thread_id, tenant)
        with self._lock, self._conn:
            (count,) = self._conn.execute("SELECT COUNT(*) FROM turns WHERE thread_id = ?", (thread_id,)).fetchone()
            self._conn.execute(
                "INSERT INTO turns VALUES (?, ?, ?, ?, ?, ?, ?)",
                (thread_id, tenant, count, role, content, json.dumps(citations or []), _now()),
            )

    def record_run(self, run_id: str, thread_id: str, tenant: str, question: str, status: str, steps: list[str]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(run_id) DO UPDATE SET "
                "status = excluded.status, steps = excluded.steps, updated_at = excluded.updated_at",
                (run_id, thread_id, tenant, question, status, json.dumps(steps), _now()),
            )

    def run(self, run_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT thread_id, tenant, question, status, steps FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        if row is None:
            return None
        return {"thread_id": row[0], "tenant": row[1], "question": row[2], "status": row[3], "steps": json.loads(row[4])}

    def _check_owner(self, thread_id: str, tenant: str) -> None:
        with self._lock:
            row = self._conn.execute("SELECT tenant FROM turns WHERE thread_id = ? LIMIT 1", (thread_id,)).fetchone()
        if row is not None and row[0] != tenant:
            raise ThreadOwnershipError(f"thread {thread_id} belongs to another tenant")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
