"""The Chroma adapter records embedder identity and can be deleted on disk."""

from pathlib import Path

from contextly.config import Settings
from contextly.domain import Chunk
from contextly.indexing.base import IndexMismatch, open_store
from contextly.indexing.chroma import ChromaStore
from contextly.indexing.embeddings import HashEmbedder


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        gemini_api_key=None,
        embedding_provider="local-hash",
        chroma_path=tmp_path / "chroma",
        vector_store="chroma",
        collection_name="docs",
    )


def test_open_store_returns_chroma_when_no_database_url_is_set(tmp_path: Path):
    store = open_store(_settings(tmp_path), HashEmbedder())
    assert isinstance(store, ChromaStore)


def test_a_different_embedding_width_is_rejected(tmp_path: Path):
    settings = _settings(tmp_path)
    store = ChromaStore(settings, HashEmbedder())
    chunk = Chunk(
        id="c1",
        text="[Doc]\nRefunds within 30 days.",
        body="Refunds within 30 days.",
        metadata={"source": "notes.md", "file_type": "md", "ingested_at": "2026-11-03T00:00:00Z"},
    )
    store.upsert([chunk], [HashEmbedder().embed_query(chunk.text)])
    assert store.count() == 1

    class WideEmbedder(HashEmbedder):
        dim = 32

    try:
        ChromaStore(settings, WideEmbedder())
        raised = False
    except IndexMismatch:
        raised = True
    assert raised


def test_reset_removes_the_chroma_directory(tmp_path: Path):
    settings = _settings(tmp_path)
    store = ChromaStore(settings, HashEmbedder())
    assert settings.chroma_path.exists()
    removed = store.reset()
    assert removed == settings.chroma_path
    assert not settings.chroma_path.exists()


def test_switching_gemini_models_at_the_same_width_is_a_mismatch(tmp_path: Path):
    import pytest

    pytest.importorskip("google.genai")
    from contextly.indexing.embeddings import GeminiEmbedder

    old = Settings(gemini_api_key="test-key", chroma_path=tmp_path / "chroma", vector_store="chroma",
                   collection_name="docs", embedding_model="text-embedding-004")
    new = Settings(gemini_api_key="test-key", chroma_path=tmp_path / "chroma", vector_store="chroma",
                   collection_name="docs", embedding_model="gemini-embedding-001")
    first, second = GeminiEmbedder(old), GeminiEmbedder(new)
    assert first.dim == second.dim and first.name != second.name
    ChromaStore(old, first)
    with pytest.raises(IndexMismatch):
        ChromaStore(new, second)


def test_paged_reads_keep_every_visible_chunk_once(tmp_path: Path, monkeypatch):
    from contextly.indexing import chroma
    from contextly.indexing.filters import MetadataFilter

    monkeypatch.setattr(chroma, "_READ_PAGE_SIZE", 2)
    store = ChromaStore(_settings(tmp_path), HashEmbedder())
    chunks = [
        Chunk(str(i), f"text {i}", f"text {i}", {"source": "notes.md", "tenant_id": tenant})
        for i, tenant in enumerate(("a", "b", "a", "a", "b", "a", "b"))
    ]
    store.upsert(chunks, store.embedder.embed_documents([chunk.text for chunk in chunks]))
    get = store.collection.get
    offsets = []

    def bounded_get(**kwargs):
        assert kwargs["limit"] == 2
        assert kwargs["where"] == {"tenant_id": "a"}
        offsets.append(kwargs["offset"])
        return get(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(store.collection, "get", bounded_get)
        hits = store.scan(MetadataFilter(tenant="a"))
        assert sorted((hit.id, hit.text) for hit in hits) == [(str(i), f"text {i}") for i in (0, 2, 3, 5)]
        assert store.list_sources(tenant="a")[0]["chunks"] == 4
        assert offsets == [0, 2, 4] * 2
    assert len(store.scan()) == 7
    assert store.delete_source("notes.md", tenant="a") == 4
    assert {hit.id for hit in store.scan()} == {"1", "4", "6"}
