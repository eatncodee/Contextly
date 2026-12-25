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
    assert own.store.count() == 1
