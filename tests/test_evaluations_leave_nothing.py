"""An evaluation on Postgres removes its table and every record of it, also when it fails."""

import os
import uuid
from contextlib import ExitStack
from pathlib import Path

import psycopg
import pytest
from psycopg import conninfo, sql

from contextly.agent.evaluate import run_agent_eval
from contextly.app import ProductionRAG
from contextly.bench import run_benchmark
from contextly.compare import evaluate_chunker
from contextly.config import Settings
from contextly.domain import IncompleteCorpus
from contextly.optimize import _Variants
from contextly.sandbox import sandbox

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL is not set")


@pytest.fixture
def url():
    """A database of its own, so tables of other tests do not count."""
    server, name = os.environ["DATABASE_URL"], f"leftovers_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(server, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        yield conninfo.make_conninfo(server, dbname=name)
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def _state(url: str) -> list[list[tuple]]:
    with psycopg.connect(url) as conn:
        return [
            conn.execute(query).fetchall()
            for query in (
                "SELECT tablename FROM pg_tables WHERE tablename LIKE 'ctx%' ORDER BY 1",
                "SELECT name FROM contextly_collections ORDER BY 1",
                "SELECT name, revision FROM contextly_revisions ORDER BY 1",
                "SELECT collection, source, version FROM contextly_sources ORDER BY 1, 2",
            )
        ]


def _optimize(settings: Settings, corpus: Path, root: Path) -> None:
    with ExitStack() as stack:
        variants = _Variants(settings, corpus, stack, root, lambda _: None)
        variants.rag({})
        variants.rag({"chunker": "fixed"})


@pytest.mark.parametrize("damaged", [False, True], ids=["whole", "damaged"])
@pytest.mark.parametrize(
    "evaluate",
    [
        lambda settings, corpus, root: run_benchmark([settings], corpus, [], sandbox_root=root),
        lambda settings, corpus, root: evaluate_chunker(corpus, [], settings, "section"),
        lambda settings, corpus, root: run_agent_eval(settings, corpus, [], sandbox_root=root),
        _optimize,
    ],
    ids=["bench", "compare", "agent", "optimize"],
)
def test_an_evaluation_leaves_only_the_callers_documents(url, tmp_path, evaluate, damaged):
    settings = Settings(embedding_provider="local-hash", vector_store="pgvector", database_url=url, generator="extractive")
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "good.md").write_text("# Refunds\n\nWithin 30 days.\n", encoding="utf-8")
    own = ProductionRAG(settings)
    own.ingest(corpus)
    before = _state(url)
    assert len(before[0]) == 1
    if damaged:
        (corpus / "damaged.pdf").write_bytes(b"%PDF-1.4 broken")
        with pytest.raises(IncompleteCorpus):
            evaluate(settings, corpus, tmp_path / "sandboxes")
    else:
        evaluate(settings, corpus, tmp_path / "sandboxes")
    assert _state(url) == before
    assert not own.store._conn.closed and not own.store._write_conn.closed
    assert own.store.count() == 1


def _pgvector(url: str) -> Settings:
    return Settings(embedding_provider="local-hash", vector_store="pgvector", database_url=url, generator="extractive")


def test_an_interrupted_write_does_not_block_the_cleanup(url, tmp_path):
    """Ctrl-C in the middle of a statement leaves the connection inside its transaction."""
    ProductionRAG(_pgvector(url))
    before = _state(url)
    with sandbox(root=tmp_path / "sandboxes") as box:
        rag = ProductionRAG(box.settings(_pgvector(url)))
        rag.store._write_conn.execute("BEGIN")
        rag.store._write_conn.execute(sql.SQL("SELECT FROM {}").format(sql.Identifier(rag.store._table)))
    assert _state(url) == before


def test_another_session_cannot_hold_up_the_cleanup(url, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr("contextly.indexing.pgvector._DROP_WAIT", "200ms")
    limit = "-c idle_in_transaction_session_timeout=5000"  # so a cleanup without a limit fails here, and does not hang
    with psycopg.connect(url, options=limit) as other, sandbox(root=tmp_path / "sandboxes") as box:
        rag = ProductionRAG(box.settings(_pgvector(url)))
        other.execute(sql.SQL("SELECT FROM {}").format(sql.Identifier(rag.store._table)))
    assert "sandbox.drop_failed" in [record.message for record in caplog.records]


def test_the_cleanup_needs_no_connection_beyond_those_of_the_run(url, tmp_path):
    role = f"limited_{uuid.uuid4().hex[:8]}"
    ProductionRAG(_pgvector(url))
    before = _state(url)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'test' CONNECTION LIMIT 2").format(sql.Identifier(role)))
        admin.execute(sql.SQL("GRANT ALL ON SCHEMA public TO {}").format(sql.Identifier(role)))
        admin.execute(sql.SQL("GRANT ALL ON ALL TABLES IN SCHEMA public TO {}").format(sql.Identifier(role)))
        admin.execute(sql.SQL("GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO {}").format(sql.Identifier(role)))
        try:
            with sandbox(root=tmp_path / "sandboxes") as box:
                rag = ProductionRAG(box.settings(_pgvector(conninfo.make_conninfo(url, user=role, password="test"))))
            assert _state(url) == before
            assert rag.store._conn.closed
        finally:
            admin.execute(sql.SQL("DROP OWNED BY {0}; DROP ROLE {0}").format(sql.Identifier(role)))


def test_the_records_go_in_a_schema_other_than_public(url, tmp_path):
    with psycopg.connect(url) as admin:
        admin.execute("CREATE SCHEMA app")
    own = conninfo.make_conninfo(url, options="-csearch_path=app,public")
    ProductionRAG(_pgvector(own))
    before = _state(own)
    with sandbox(root=tmp_path / "sandboxes") as box:
        ProductionRAG(box.settings(_pgvector(own)))
    assert _state(own) == before


def test_a_run_that_also_used_chroma_cleans_up_postgres(url, tmp_path):
    ProductionRAG(_pgvector(url))
    before = _state(url)
    with sandbox(root=tmp_path / "sandboxes") as box:
        ProductionRAG(box.settings(_pgvector(url)))
        box.settings(Settings(vector_store="chroma", database_url=url))
    assert _state(url) == before


def test_a_run_that_never_opened_its_store_logs_no_failure(url, tmp_path, caplog):
    with sandbox(root=tmp_path / "sandboxes") as box:
        box.settings(_pgvector(url))
    assert not caplog.records
