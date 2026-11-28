"""API keys, write permission, rate limits, and body size limits."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from contextly.config import Settings
from contextly.interfaces.api import create_app

READER = "reader-key-0123456789"
WRITER = "writer-key-0123456789"
OTHER = "other-tenant-key-0123"


def _client(tmp_path: Path, **overrides) -> TestClient:
    keys = tmp_path / "keys.json"
    keys.write_text(
        json.dumps(
            {
                READER: {"tenant": "acme", "groups": ["eng"]},
                WRITER: {"tenant": "acme", "write": True},
                OTHER: {"tenant": "globex", "write": True},
            }
        ),
        encoding="utf-8",
    )
    settings = Settings(
        embedding_provider="local-hash",
        chroma_path=tmp_path / "chroma",
        vector_store="chroma",
        chunker="section",
        generator="extractive",
        api_keys_file=keys,
        **overrides,
    )
    return TestClient(create_app(settings))


DOC = b"# Policy\n\n## Refunds\n\nRefunds are allowed within 14 days.\n"


def test_keys_are_required_and_writes_need_permission(tmp_path: Path):
    client = _client(tmp_path)
    assert client.post("/query", json={"question": "refunds"}).status_code == 401
    assert client.post("/query", json={"question": "refunds"}, headers={"x-api-key": "wrong-key-0000000000"}).status_code == 401
    upload = {"file": ("policy.md", DOC, "text/markdown")}
    assert client.post("/ingest", files=upload, headers={"x-api-key": READER}).status_code == 403
    assert client.post("/ingest", files=upload, headers={"x-api-key": WRITER}).status_code == 200


def test_a_tenant_cannot_read_another_tenants_documents(tmp_path: Path):
    client = _client(tmp_path)
    client.post("/ingest", files={"file": ("policy.md", DOC, "text/markdown")}, headers={"x-api-key": WRITER})
    mine = client.post("/query", json={"question": "How many days are refunds allowed?"}, headers={"x-api-key": READER})
    assert "14 days" in mine.json()["answer"]
    assert mine.headers["x-request-id"] == mine.json()["request_id"]
    theirs = client.post("/query", json={"question": "How many days are refunds allowed?"}, headers={"x-api-key": OTHER})
    assert theirs.json()["citations"] == []
    assert client.get("/documents", headers={"x-api-key": OTHER}).json()["documents"] == []


def test_rate_limit_and_body_size_are_enforced(tmp_path: Path):
    client = _client(tmp_path, rate_limit_per_minute=2, max_upload_bytes=64)
    codes = [client.post("/query", json={"question": "q"}, headers={"x-api-key": READER}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    big = client.post("/ingest", files={"file": ("big.md", b"x" * 500, "text/markdown")}, headers={"x-api-key": WRITER})
    assert big.status_code == 413
