"""Dense, sparse, and hybrid retrieval over one small index."""

from pathlib import Path

import pytest

from contextly.config import Settings
from contextly.domain import Chunk
from contextly.indexing.chroma import ChromaStore
from contextly.indexing.embeddings import HashEmbedder
from contextly.indexing.filters import MetadataFilter
from contextly.retrieval.base import DenseRetriever, HybridRetriever, SparseRetriever, build_retriever

TEXTS = {
    "refund": ("billing.md", "Refunds", "Customers can request a refund within 30 days of purchase."),
    "remote": ("hr.md", "Remote Work", "Employees may work remotely two days per week."),
    "error": ("ops.md", "Errors", "Error code E4521 means the payment gateway timed out."),
}


@pytest.fixture
def store(tmp_path: Path) -> ChromaStore:
    settings = Settings(embedding_provider="local-hash", chroma_path=tmp_path / "chroma", vector_store="chroma")
    embedder = HashEmbedder()
    store = ChromaStore(settings, embedder)
    chunks = [
        Chunk(
            id=key,
            text=f"[{section}]\n{body}",
            body=body,
            metadata={"source": source, "section_title": section, "section_titles": [section.lower()]},
        )
        for key, (source, section, body) in TEXTS.items()
    ]
    store.upsert(chunks, embedder.embed_documents([chunk.text for chunk in chunks]))
    return store


def test_sparse_finds_a_rare_exact_token(store: ChromaStore):
    hits = SparseRetriever(store).retrieve("what is E4521", MetadataFilter(), k=3)
    assert hits[0].id == "error"
    assert hits[0].score == 1.0
    assert hits[0].signals["bm25"] > 0
    assert all(hit.score > 0 for hit in hits)


def test_sparse_respects_the_store_filter(store: ChromaStore):
    hits = SparseRetriever(store).retrieve("refund remote error", MetadataFilter(source="hr.md"), k=3)
    assert [hit.id for hit in hits] == ["remote"]


def test_sparse_cache_is_dropped_on_invalidate(store: ChromaStore):
    retriever = SparseRetriever(store)
    assert retriever.retrieve("refund", MetadataFilter(), k=3)
    store.delete_source("billing.md")
    assert retriever.retrieve("refund", MetadataFilter(), k=3)
    retriever.invalidate()
    assert retriever.retrieve("refund", MetadataFilter(), k=3) == []


def test_dense_records_its_similarity_signal(store: ChromaStore):
    hits = DenseRetriever(store).retrieve("refund within 30 days", MetadataFilter(), k=3)
    assert hits[0].id == "refund"
    assert hits[0].signals["dense"] == hits[0].score


def test_hybrid_fuses_both_lists_with_rrf(store: ChromaStore):
    hybrid = HybridRetriever(DenseRetriever(store), SparseRetriever(store), rrf_k=60)
    hits = hybrid.retrieve("E4521 refund", MetadataFilter(), k=3)
    ids = [hit.id for hit in hits]
    assert {"error", "refund"} <= set(ids)
    assert hits[0].score == 1.0
    assert all("rrf" in hit.signals for hit in hits)


def test_registry_builds_each_retriever(store: ChromaStore):
    for name in ("dense", "bm25", "hybrid"):
        assert build_retriever(Settings(retriever=name), store).name == name
