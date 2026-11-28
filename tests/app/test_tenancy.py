"""Tenant and ACL isolation is enforced in the store filter, and ingest failures are isolated."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.domain import RetrievedChunk
from contextly.generation.freshness import freshness_warnings
from contextly.indexing.filters import MetadataFilter
from contextly.security import Principal


def _rag(tmp_path: Path) -> ProductionRAG:
    return ProductionRAG(
        Settings(
            embedding_provider="local-hash",
            chroma_path=tmp_path / "chroma",
            vector_store="chroma",
            chunker="section",
            generator="extractive",
            top_k=3,
        )
    )


def _doc(folder: Path, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "policy.md").write_text(f"# Policy\n\n## Refunds\n\n{text}\n", encoding="utf-8")
    return folder


def test_tenants_with_the_same_source_name_never_see_or_delete_each_other(tmp_path: Path):
    rag = _rag(tmp_path)
    rag.ingest(_doc(tmp_path / "acme", "Acme refunds are allowed within 14 days."), tenant="acme")
    rag.ingest(_doc(tmp_path / "globex", "Globex refunds are allowed within 60 days."), tenant="globex")
    assert rag.store.count() == 2

    acme = Principal(tenant="acme")
    answer = rag.query("How many days are refunds allowed?", principal=acme)
    assert "14 days" in answer.answer and "60" not in answer.answer
    assert {chunk.metadata["tenant_id"] for chunk in answer.chunks} == {"acme"}

    spoofed = rag.query("refunds days", filters=MetadataFilter(tenant="globex"), principal=acme)
    assert all(chunk.metadata["tenant_id"] == "acme" for chunk in spoofed.chunks)

    rag.delete_source("policy.md", principal=acme)
    assert rag.store.count() == 1
    assert [row["source"] for row in rag.store.list_sources(tenant="globex")] == ["policy.md"]


def test_acl_groups_restrict_chunks_inside_a_tenant(tmp_path: Path):
    rag = _rag(tmp_path)
    rag.ingest(_doc(tmp_path / "hr", "Salary bands are reviewed every March."), tenant="acme", acl=["hr"])
    outsider = rag.query("When are salary bands reviewed?", principal=Principal(tenant="acme", groups=("eng",)))
    assert outsider.chunks == []
    assert outsider.citations == []
    insider = rag.query("When are salary bands reviewed?", principal=Principal(tenant="acme", groups=("hr",)))
    assert "March" in insider.answer


def test_delete_only_removes_chunks_the_caller_can_read(tmp_path: Path):
    rag = _rag(tmp_path)
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "hr.md").write_text("# HR\n\n## Pay\n\nSalaries are reviewed every March.\n", encoding="utf-8")
    (docs / "eng.md").write_text("# Eng\n\n## Deploy\n\nDeploys happen on Fridays.\n", encoding="utf-8")
    rag.ingest(docs / "hr.md", tenant="acme", acl=["hr"])
    rag.ingest(docs / "eng.md", tenant="acme", acl=["eng"])
    before = rag.store.count()
    assert before >= 2

    eng = Principal(tenant="acme", groups=("eng",))
    assert rag.delete_source("hr.md", principal=eng) == 0
    assert rag.store.count() == before
    removed = rag.delete_source("eng.md", principal=eng)
    assert removed >= 1
    assert rag.store.count() == before - removed
    assert [row["source"] for row in rag.store.list_sources(tenant="acme")] == ["hr.md"]


def test_a_failing_file_is_reported_and_keeps_its_old_version(tmp_path: Path):
    rag = _rag(tmp_path)
    corpus = _doc(tmp_path / "docs", "Refunds are allowed within 30 days.")
    rag.ingest(corpus)
    before = rag.store.count()

    class Exploding:
        name = rag.embedder.name
        dim = rag.embedder.dim

        def embed_documents(self, texts):
            raise RuntimeError("embedding service down")

        def embed_query(self, text):
            return rag.embedder.embed_query(text)

    (corpus / "policy.md").write_text("# Policy\n\nRewritten text.\n", encoding="utf-8")
    from contextly.ingestion.pipeline import ingest_path

    report = ingest_path(corpus, rag.store, Exploding(), 800, 120, chunker=rag.chunker)
    assert report.failed == [{"source": "policy.md", "error": "RuntimeError: embedding service down"}]
    assert rag.store.count() == before


def test_freshness_flags_old_sources_and_deprecated_passages():
    now = datetime(2026, 11, 27, tzinfo=UTC)
    old = RetrievedChunk(
        "a", "[S]\nUse the v2 API.", {"source": "old.md", "doc_updated_at": (now - timedelta(days=400)).isoformat()}, 0.9
    )
    deprecated = RetrievedChunk(
        "b", "[S]\nThe flag was removed in v1.27.", {"source": "new.md", "doc_updated_at": now.isoformat()}, 0.9
    )
    warnings = freshness_warnings([old, deprecated], stale_after_days=365, now=now)
    assert len(warnings) == 2
    assert "old.md was last updated" in warnings[0] and "400 days" in warnings[0]
    assert "removed in v1.27" in warnings[1]
    assert freshness_warnings([replace(old, metadata={"source": "x"})], 365, now) == []


@pytest.mark.parametrize("groups", [(), ("eng",)])
def test_public_acl_is_visible_to_every_member_of_the_tenant(tmp_path: Path, groups):
    rag = _rag(tmp_path)
    rag.ingest(_doc(tmp_path / "pub", "Office hours are 9 to 5."), tenant="acme")
    assert rag.query("office hours", principal=Principal(tenant="acme", groups=groups)).chunks
