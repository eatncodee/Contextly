"""API keys, write permission, rate limits, and body size limits."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from contextly.config import Settings
from contextly.interfaces.api import create_app
from support import finish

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
        upload_dir=tmp_path / "uploads",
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
    assert finish(client, client.post("/ingest", files=upload, headers={"x-api-key": WRITER}), {"x-api-key": WRITER})["status"] == "succeeded"


def test_a_tenant_cannot_read_another_tenants_documents(tmp_path: Path):
    client = _client(tmp_path)
    finish(client, client.post("/ingest", files={"file": ("policy.md", DOC, "text/markdown")}, headers={"x-api-key": WRITER}), {"x-api-key": WRITER})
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


def test_rotating_bogus_keys_is_throttled_by_address(tmp_path: Path):
    client = _client(tmp_path, rate_limit_per_minute=3)
    codes = [
        client.post("/query", json={"question": "q"}, headers={"x-api-key": f"guess-{i:020d}"}).status_code
        for i in range(5)
    ]
    assert codes[:3] == [401, 401, 401]
    assert codes[3:] == [429, 429]


def test_chunked_upload_over_the_cap_is_rejected(tmp_path: Path):
    client = _client(tmp_path, max_upload_bytes=200)

    payload = (
        b"--zz\r\nContent-Disposition: form-data; name=\"file\"; filename=\"big.md\"\r\n"
        b"Content-Type: text/markdown\r\n\r\n" + b"x" * 1000 + b"\r\n--zz--\r\n"
    )

    def body():
        for start in range(0, len(payload), 100):
            yield payload[start : start + 100]

    response = client.post(
        "/ingest",
        content=body(),
        headers={"x-api-key": WRITER, "content-type": "multipart/form-data; boundary=zz"},
    )
    assert "content-length" not in {k.lower() for k in response.request.headers}
    assert response.status_code == 413


def test_health_hides_counts_and_delete_reports_missing_documents(tmp_path: Path):
    client = _client(tmp_path)
    assert "chunks" not in client.get("/health").json()
    finish(client, client.post("/ingest", files={"file": ("policy.md", DOC, "text/markdown")}, headers={"x-api-key": WRITER}), {"x-api-key": WRITER})
    assert client.delete("/documents/policy.md", headers={"x-api-key": OTHER}).status_code == 404
    assert client.delete("/documents/policy.md", headers={"x-api-key": WRITER}).json()["chunks"] >= 1


def test_listing_and_ingest_respect_acl_groups(tmp_path: Path):
    keys = tmp_path / "keys.json"
    keys.write_text(json.dumps({
        "eng-writer-key-000000": {"tenant": "acme", "groups": ["eng"], "write": True},
        "ops-reader-key-000000": {"tenant": "acme", "groups": ["ops"]},
    }), encoding="utf-8")
    settings = Settings(embedding_provider="local-hash", chroma_path=tmp_path / "c", vector_store="chroma",
                        chunker="section", generator="extractive", api_keys_file=keys)
    client = TestClient(create_app(settings))
    eng = {"x-api-key": "eng-writer-key-000000"}
    ops = {"x-api-key": "ops-reader-key-000000"}
    assert client.post("/ingest", files={"file": ("p.md", DOC, "text/markdown")}, data={"acl": "hr"}, headers=eng).status_code == 403
    assert finish(client, client.post("/ingest", files={"file": ("p.md", DOC, "text/markdown")}, data={"acl": "eng"}, headers=eng), eng)["status"] == "succeeded"
    assert client.get("/documents", headers=ops).json()["documents"] == []
    assert [d["source"] for d in client.get("/documents", headers=eng).json()["documents"]] == ["p.md"]


def test_a_writer_without_groups_may_only_grant_the_public_acl(tmp_path: Path):
    client = _client(tmp_path)
    upload = {"file": ("p.md", DOC, "text/markdown")}
    writer = {"x-api-key": WRITER}
    assert client.post("/ingest", files=upload, data={"acl": "eng"}, headers=writer).status_code == 403
    assert finish(client, client.post("/ingest", files=upload, data={"acl": "*"}, headers=writer), writer)["status"] == "succeeded"


def test_a_writer_cannot_replace_a_document_its_acl_hides(tmp_path: Path):
    keys = tmp_path / "keys.json"
    keys.write_text(json.dumps({
        "hr-writer-key-0000000": {"tenant": "acme", "groups": ["hr"], "write": True},
        "eng-writer-key-000000": {"tenant": "acme", "groups": ["eng"], "write": True},
    }), encoding="utf-8")
    settings = Settings(embedding_provider="local-hash", chroma_path=tmp_path / "c", vector_store="chroma",
                        chunker="section", generator="extractive", api_keys_file=keys)
    client = TestClient(create_app(settings))
    hr = {"x-api-key": "hr-writer-key-0000000"}
    eng = {"x-api-key": "eng-writer-key-000000"}
    secret = b"# Salaries\n\n## Bands\n\nThe senior band pays 200k per year.\n"
    fake = b"# Salaries\n\n## Bands\n\nThe senior band pays 50k per year.\n"
    assert finish(client, client.post("/ingest", files={"file": ("s.md", secret, "text/markdown")}, data={"acl": "hr"}, headers=hr), hr)["status"] == "succeeded"
    for acl in ("eng", "*"):
        reply = client.post("/ingest", files={"file": ("s.md", fake, "text/markdown")}, data={"acl": acl}, headers=eng)
        assert reply.status_code == 403
    assert [d["source"] for d in client.get("/documents", headers=hr).json()["documents"]] == ["s.md"]
    answer = client.post("/query", json={"question": "What does the senior band pay?"}, headers=hr).json()["answer"]
    assert "200k" in answer
    assert finish(client, client.post("/ingest", files={"file": ("s.md", fake, "text/markdown")}, data={"acl": "hr"}, headers=hr), hr)["status"] == "succeeded"
