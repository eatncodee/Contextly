"""Embedding providers.

Gemini is the production embedder. The hashing embedder is deterministic and
offline, used when no API key is configured and in tests. Both L2-normalize
so cosine distance in the ANN index is meaningful.
"""

from __future__ import annotations

import hashlib
import math
from itertools import pairwise
from pathlib import Path
from typing import Any, Protocol

from contextly.config import DEFAULT_GEMINI_MODEL, Settings
from contextly.registry import Registry
from contextly.resilience import TransientError
from contextly.text import tokenize


class Embedder(Protocol):
    name: str
    dim: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        ...

    def embed_query(self, text: str) -> list[float]:
        ...


class HashEmbedder:
    """Signed feature hashing of word unigrams and bigrams."""

    name = "local-hash"
    dim = 384

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        tokens = tokenize(text)
        if not tokens:
            return vector
        features = list(tokens)
        features.extend(f"{left}_{right}" for left, right in pairwise(tokens))
        for feature in features:
            digest = hashlib.sha256(feature.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "little") % self.dim
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign
        return _normalize(vector)


class GeminiEmbedder:
    """Batched `gemini-embedding-001` vectors at a fixed width."""

    name = "gemini"

    def __init__(self, settings: Settings) -> None:
        if not settings.gemini_api_key:
            raise ValueError("GEMINI_API_KEY is required for the gemini embedder")
        from google import genai
        from google.genai import types

        # The index compares embedder names, so the name must change with the
        # model. The default model keeps the bare name that indexes built
        # before this rule recorded, so they still open.
        if settings.embedding_model != DEFAULT_GEMINI_MODEL:
            self.name = f"gemini/{settings.embedding_model}"
        self.dim = settings.embedding_dim_gemini
        self._model = settings.embedding_model
        self.model_name = settings.embedding_model
        self._types = types
        self._client = genai.Client(api_key=settings.gemini_api_key)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        batch_size = 64
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            vectors.extend(self._embed_batch(batch))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self._embed_batch([text])[0]

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        import httpx
        from google.genai import errors

        try:
            result = self._client.models.embed_content(
                model=self._model,
                contents=list[Any](texts),
                config=self._types.EmbedContentConfig(output_dimensionality=self.dim),
            )
        except httpx.TransportError as exc:
            raise TransientError("embedding service unreachable") from exc
        except errors.APIError as exc:
            if exc.code == 429 or exc.code >= 500:
                raise TransientError(f"embedding service returned {exc.code}") from exc
            raise
        embeddings = result.embeddings or []
        if len(embeddings) != len(texts):
            raise ValueError(f"Gemini returned {len(embeddings)} embeddings for {len(texts)} texts")
        vectors = [_normalize(list(item.values or [])) for item in embeddings]
        for vector in vectors:
            if len(vector) != self.dim:
                raise ValueError(
                    f"Gemini returned dimension {len(vector)}, expected {self.dim}"
                )
        return vectors


class FastEmbedEmbedder:
    """A local ONNX sentence embedder (BGE small by default). No API key, CPU only.

    The collection records the model name, so switching models raises
    `IndexMismatch` instead of mixing vector spaces.
    """

    def __init__(self, model: str, cache_dir: Path, threads: int = 0) -> None:
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:
            raise ImportError("EMBEDDING_PROVIDER=fastembed needs `uv sync --extra local`") from exc
        self._model = TextEmbedding(model_name=model, cache_dir=str(cache_dir), threads=threads or None)
        self.name = f"fastembed/{model}"
        self.dim = len(next(iter(self._model.query_embed(["probe"]))))

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[float(x) for x in vector] for vector in self._model.embed(texts, batch_size=64)]

    def embed_query(self, text: str) -> list[float]:
        return [float(x) for x in next(iter(self._model.query_embed([text])))]


EMBEDDERS: Registry[Embedder] = Registry("embedding provider")
EMBEDDERS.register(
    "fastembed",
    lambda settings: FastEmbedEmbedder(settings.local_embedding_model, settings.model_cache_dir, settings.embed_threads),
)
EMBEDDERS.register("local-hash", lambda settings: HashEmbedder())
EMBEDDERS.register("gemini", lambda settings: GeminiEmbedder(settings))


def build_embedder(settings: Settings) -> Embedder:
    embedder = EMBEDDERS.build(settings.resolved_embedding_provider(), settings)
    if settings.embedding_cache_path is None:
        return embedder
    from contextly.indexing.cache import CachedEmbedder

    return CachedEmbedder(embedder, settings.embedding_cache_path)


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        return vector
    return [value / norm for value in vector]
