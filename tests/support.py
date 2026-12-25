"""Helpers shared by tests that go through the HTTP API."""

import time

from fastapi.testclient import TestClient


def finish(client: TestClient, accepted, headers: dict | None = None, timeout: float = 20) -> dict:
    """Wait for an accepted upload's job to end and return its status."""
    assert accepted.status_code == 202, accepted.text
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(accepted.json()["status_url"], headers=headers).json()
        if job["status"] in {"succeeded", "failed"}:
            return job
        time.sleep(0.02)
    raise AssertionError(f"job did not finish: {job}")
