"""The index port. Adapters live in `chroma` and `pgvector`.

Callers ask `open_store` for a collection. They do not construct a database
client. Both adapters raise `IndexMismatch` when the embedder or the vector
width does not match the collection.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from contextly.config import Settings
from contextly.domain import Chunk, RetrievedChunk
from contextly.indexing.embeddings import Embedder
from contextly.indexing.filters import MetadataFilter
from contextly.logs import get_logger

logger = get_logger(__name__)


class IndexMismatch(RuntimeError):
    pass


class SourceForbidden(PermissionError):
    """The tenant holds chunks of this source that the writer cannot read."""


type WriteOutcome = Literal["indexed", "superseded"]


@dataclass(frozen=True)
class SourceState:
    """What the index holds for one source: the version that wrote it, and that write's fingerprint."""

    version: int
    fingerprint: str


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
        """Delete a source's chunks visible to `tenant`/`groups`. Returns the count removed.

        A delete that removes something takes a new version, so an upload
        accepted before it cannot bring the document back.
        """
        ...

    def next_version(self) -> int:
        """A number larger than every earlier one, taken when an upload is accepted."""
        ...

    def source_state(self, source: str, tenant: str) -> SourceState | None:
        ...

    def can_replace(self, source: str, tenant: str, groups: tuple[str, ...]) -> bool:
        """Whether `groups` can read every current chunk of the source."""
        ...

    def confirm_source(self, source: str, tenant: str, version: int, fingerprint: str) -> bool:
        """True when the index already holds this fingerprint, which now counts as written by `version`.

        Moving the version forward matters: an older upload with different
        content may still be queued, and must not win over this one.
        """
        ...

    def replace_source(
        self,
        source: str,
        tenant: str,
        chunks: list[Chunk],
        embeddings: list[list[float]],
        version: int,
        fingerprint: str = "",
        writer_groups: tuple[str, ...] | None = None,
    ) -> WriteOutcome:
        """Swap a source's chunks for `chunks`, unless a later version or delete already won.

        With `writer_groups`, a source whose current chunks the writer cannot
        all read raises `SourceForbidden`. The check and the swap are one step,
        so nothing can change the ACL in between.
        """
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


def drop_temporary_collection(settings: Settings) -> None:
    """Remove a collection made for one run. On Chroma it is a directory, which its owner deletes.

    A failure is logged, not raised: it must not replace the results of the run,
    or the error that ended it.
    """
    if settings.resolved_vector_store() == "pgvector" and settings.database_url:
        from contextly.indexing.pgvector import drop_table

        try:
            drop_table(settings.database_url, settings.collection_name)
        except Exception:
            logger.exception("sandbox.drop_failed", sandbox=settings.collection_name)
