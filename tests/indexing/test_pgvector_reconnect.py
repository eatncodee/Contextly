"""A store outlives its Postgres connections."""

import os
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient

from contextly.config import Settings
from contextly.interfaces.api import create_app
from contextly.resilience import TransientError

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL is not set")


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        embedding_provider="local-hash", vector_store="pgvector", database_url=os.environ["DATABASE_URL"],
        collection_name=f"reconnect_{uuid.uuid4().hex[:8]}", generator="extractive", upload_dir=tmp_path / "uploads",
    )
    opened = TestClient(create_app(settings), raise_server_exceptions=False)
    yield opened
    opened.app.state.rag.store.reset()  # type: ignore[attr-defined]


def _drop_connections(store) -> None:
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as admin:
        for conn in (store._conn, store._write_conn):
            admin.execute("SELECT pg_terminate_backend(%s, 5000)", (conn.info.backend_pid,))


def test_requests_work_again_after_postgres_closes_every_connection(client):
    store = client.app.state.rag.store
    _drop_connections(store)
    assert client.get("/documents").status_code == 200
    _drop_connections(store)
    assert client.post("/query", json={"question": "refunds"}).status_code == 200
    _drop_connections(store)
    assert store.delete_source("missing.md") == 0
    _drop_connections(store)
    assert client.post("/ingest", files={"file": ("a.md", b"# A\n\ntext")}).status_code == 202


def test_an_unreachable_database_answers_503(client, monkeypatch):
    store = client.app.state.rag.store
    _drop_connections(store)

    def refuse(dsn):
        raise TransientError("down")

    monkeypatch.setattr("contextly.indexing.pgvector._dial", refuse)
    for reply in (
        client.post("/query", json={"question": "refunds"}),
        client.post("/ingest", files={"file": ("a.md", b"# A")}),
        client.get("/documents"),
    ):
        assert (reply.status_code, reply.headers["retry-after"]) == (503, "30")
        assert reply.headers["x-request-id"]
    monkeypatch.undo()
    assert client.get("/documents").status_code == 200
