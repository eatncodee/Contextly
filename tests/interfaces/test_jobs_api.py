"""POST /ingest answers 202 and GET /jobs/{id} reports the outcome, to the uploader only."""

import json
import threading

import pytest
from fastapi.testclient import TestClient

from contextly.config import Settings
from contextly.interfaces.api import create_app
from support import finish

ALICE, BOB, OTHER, TWIN = ({"x-api-key": f"{name}-key-0123456789abc"} for name in ("alice", "bob", "other", "twin"))


@pytest.fixture
def client(tmp_path):
    keys = tmp_path / "keys.json"
    keys.write_text(
        json.dumps(
            {
                ALICE["x-api-key"]: {"tenant": "acme", "name": "alice", "write": True},
                BOB["x-api-key"]: {"tenant": "acme", "name": "bob", "write": True},
                TWIN["x-api-key"]: {"tenant": "acme", "name": "alice", "write": True},
                OTHER["x-api-key"]: {"tenant": "globex", "name": "alice", "write": True},
            }
        ),
        encoding="utf-8",
    )
    settings = Settings(
        embedding_provider="local-hash", vector_store="chroma", chroma_path=tmp_path / "chroma", generator="extractive",
        upload_dir=tmp_path / "uploads", api_keys_file=keys, max_queued_jobs=1,
    )
    with TestClient(create_app(settings)) as opened:
        yield opened


def _upload(client, headers, text=b"# A\n\nRefunds take 14 days.", name="a.md"):
    return client.post("/ingest", files={"file": (name, text)}, headers=headers)


def test_the_reply_comes_before_the_work_and_the_job_reports_the_result(client):
    rag, gate = client.app.state.rag, threading.Event()
    embed = rag.embedder.embed_documents
    rag.embedder.embed_documents = lambda texts: gate.wait(10) and embed(texts)
    accepted = _upload(client, ALICE)
    assert accepted.status_code == 202
    assert client.get(accepted.json()["status_url"], headers=ALICE).json()["status"] in {"queued", "running"}
    assert client.get("/documents", headers=ALICE).json()["documents"] == []
    gate.set()
    job = finish(client, accepted, ALICE)
    assert job == {
        "job_id": accepted.json()["job_id"], "status": "succeeded", "filename": "a.md", "attempts": 1,
        "outcome": "indexed", "chunks_written": 1, "error": None,
    }
    assert finish(client, _upload(client, ALICE), ALICE)["outcome"] == "unchanged"
    assert list(rag.settings.upload_dir.iterdir()) == []


def test_only_the_key_that_uploaded_can_see_the_job(client):
    accepted = _upload(client, ALICE)
    finish(client, accepted, ALICE)
    url = accepted.json()["status_url"]
    assert [client.get(url, headers=who).status_code for who in (ALICE, BOB, OTHER, TWIN)] == [200, 404, 404, 404]
    assert client.get(url).status_code == 401
    assert client.get("/jobs/nope", headers=ALICE).status_code == 404


def test_a_damaged_file_is_accepted_then_fails_with_a_safe_message(client):
    job = finish(client, _upload(client, ALICE, b"%PDF-1.4 secret words", "a.pdf"), ALICE)
    assert job["status"] == "failed"
    assert job["error"] == {"code": "unreadable_file", "message": "The file is damaged or is not a valid file of its type."}


def test_a_full_queue_answers_503_and_keeps_no_file(client):
    rag, gate, started = client.app.state.rag, threading.Event(), threading.Event()
    embed = rag.embedder.embed_documents

    def slow(texts):
        started.set()
        gate.wait(10)
        return embed(texts)

    rag.embedder.embed_documents = slow
    first = _upload(client, ALICE)
    started.wait(10)
    second = _upload(client, ALICE, name="b.md")
    refused = _upload(client, ALICE, name="c.md")
    assert (refused.status_code, refused.headers["retry-after"]) == (503, "30")
    assert len(list(rag.settings.upload_dir.iterdir())) == 2
    gate.set()
    assert {finish(client, reply, ALICE)["status"] for reply in (first, second)} == {"succeeded"}


def test_following_a_job_does_not_use_up_the_request_limit(tmp_path):
    settings = Settings(
        embedding_provider="local-hash", vector_store="chroma", chroma_path=tmp_path / "chroma", generator="extractive",
        upload_dir=tmp_path / "uploads", rate_limit_per_minute=5,
    )
    with TestClient(create_app(settings)) as client:
        accepted = _upload(client, {})
        assert {client.get(accepted.json()["status_url"]).status_code for _ in range(20)} == {200}
        assert client.get("/documents").status_code == 200
