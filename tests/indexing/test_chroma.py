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
