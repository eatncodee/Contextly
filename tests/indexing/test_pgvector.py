"""PgVectorStore against a real Postgres+pgvector.

Skipped unless DATABASE_URL points at a database with the vector extension;
CI provides one as a service container.
"""

import os
import uuid
from pathlib import Path

import pytest

from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.security import Principal

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL is not set")


def _rag(tmp_path: Path) -> ProductionRAG:
    return ProductionRAG(
        Settings(
            embedding_provider="local-hash",
            vector_store="pgvector",
            database_url=os.environ["DATABASE_URL"],
            collection_name=f"pytest_{uuid.uuid4().hex[:8]}",
            generator="extractive",
            top_k=3,
            chroma_path=tmp_path / "chroma",
        )
    )


def _doc(folder: Path, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "policy.md").write_text(f"# Policy\n\n## Refunds\n\n{text}\n", encoding="utf-8")
    return folder


def test_pgvector_connect_ingest_query_and_acl_scoped_delete(tmp_path: Path):
    rag = _rag(tmp_path)
    rag.ingest(_doc(tmp_path / "acme", "Acme refunds are allowed within 14 days."), tenant="acme", acl=["hr"])
    rag.ingest(_doc(tmp_path / "globex", "Globex refunds are allowed within 60 days."), tenant="globex")
    assert rag.store.count() == 2

    acme = rag.query("How many days are refunds allowed?", principal=Principal(tenant="acme", groups=("hr",)))
    assert "14 days" in acme.answer and "60" not in acme.answer

    outsider = Principal(tenant="acme", groups=("eng",))
    assert rag.delete_source("policy.md", principal=outsider) == 0
    assert rag.store.count() == 2
    assert rag.delete_source("policy.md", principal=Principal(tenant="acme", groups=("hr",))) >= 1
    assert rag.store.count() == 1
    assert [row["source"] for row in rag.store.list_sources(tenant="globex")] == ["policy.md"]
