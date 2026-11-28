"""Cached vectors are reused across instances and match fresh ones exactly."""

from pathlib import Path

from contextly.indexing.cache import CachedEmbedder
from contextly.indexing.embeddings import HashEmbedder


class Counting(HashEmbedder):
    def __init__(self) -> None:
        self.calls = 0

    def embed_documents(self, texts):
        self.calls += len(texts)
        return super().embed_documents(texts)


def test_second_pass_makes_no_embedding_calls_and_returns_identical_vectors(tmp_path: Path):
    inner = Counting()
    first = CachedEmbedder(inner, tmp_path / "cache.db")
    fresh = first.embed_documents(["alpha beta", "gamma delta", "alpha beta"])
    assert inner.calls == 3
    assert fresh[0] == fresh[2]

    again = CachedEmbedder(inner, tmp_path / "cache.db")
    cached = again.embed_documents(["gamma delta", "alpha beta"])
    assert inner.calls == 3
    assert again.hits == 2 and again.misses == 0
    assert cached == [fresh[1], fresh[0]]
    assert again.name == inner.name and again.dim == inner.dim


def test_models_do_not_share_vectors(tmp_path: Path):
    class Other(Counting):
        name = "other-model"

    a, b = Counting(), Other()
    CachedEmbedder(a, tmp_path / "cache.db").embed_documents(["same text"])
    CachedEmbedder(b, tmp_path / "cache.db").embed_documents(["same text"])
    assert a.calls == 1 and b.calls == 1


def test_same_provider_name_with_a_different_model_or_width_is_not_reused(tmp_path: Path):
    class Gemini768(Counting):
        name = "gemini"
        model_name = "models/a"

    class GeminiOther(Counting):
        name = "gemini"
        model_name = "models/b"

    first, second = Gemini768(), GeminiOther()
    CachedEmbedder(first, tmp_path / "cache.db").embed_documents(["shared text"])
    CachedEmbedder(second, tmp_path / "cache.db").embed_documents(["shared text"])
    assert first.calls == 1 and second.calls == 1
