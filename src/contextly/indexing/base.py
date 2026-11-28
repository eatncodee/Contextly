"""The index port. Adapters live in `chroma` and `pgvector`.

Callers ask `open_store` for a collection. They do not construct a database
client. Both adapters raise `IndexMismatch` when the embedder or the vector
width does not match the collection.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from contextly.config import Settings
from contextly.domain import Chunk, RetrievedChunk
from contextly.indexing.embeddings import Embedder
from contextly.indexing.filters import MetadataFilter


class IndexMismatch(RuntimeError):
    pass


class VectorIndex(Protocol):
    def index_metadata(self) -> dict:
        ...

    def count(self) -> int:
        ...

    def list_sources(
        self, tenant: str | None = None, groups: tuple[str, ...] | None = None
    ) -> list[dict[str, str | int]]:
        ...

    def upsert(self, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
        ...

    def delete_source(
        self, source: str, tenant: str | None = None, groups: tuple[str, ...] | None = None
    ) -> int:
        """Delete a source's chunks visible to `tenant`/`groups`. Returns the count removed."""
        ...

    def reset(self) -> Path:
        ...

    def search(
        self,
        query: str,
        filters: MetadataFilter | None = None,
        candidate_k: int | None = None,
    ) -> list[RetrievedChunk]:
        ...

    def revision(self) -> int:
        """A counter every write increments, visible to other processes. Caches key on it."""
        ...

    def scan(self, filters: MetadataFilter | None = None) -> list[RetrievedChunk]:
        """Every chunk that passes `filters`, evaluated inside the store. Score is 0."""
        ...


def open_store(settings: Settings, embedder: Embedder) -> VectorIndex:
    """Open pgvector when `DATABASE_URL` is set, otherwise the local Chroma index."""
    if settings.resolved_vector_store() == "pgvector":
        from contextly.indexing.pgvector import PgVectorStore

        return PgVectorStore(settings, embedder)
    from contextly.indexing.chroma import ChromaStore

    return ChromaStore(settings, embedder)
