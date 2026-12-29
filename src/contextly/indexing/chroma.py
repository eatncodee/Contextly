"""Chroma collection backed by an HNSW approximate nearest-neighbor index."""

from __future__ import annotations

import fcntl
import itertools
import os
import shutil
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import chromadb

from contextly.config import Settings
from contextly.domain import Chunk, RetrievedChunk
from contextly.indexing.base import IndexMismatch, SourceForbidden, SourceState, WriteOutcome
from contextly.indexing.embeddings import Embedder
from contextly.indexing.filters import MetadataFilter

# Chroma has no transactions, so every write in this process takes one lock.
# Several processes writing one Chroma directory is not supported; use pgvector.
_WRITES = threading.RLock()
_READ_PAGE_SIZE = 2048


@dataclass
class _Ledger:
    """Write order of one collection, shared by every store this process opens on it.

    In memory only: a queue in this process does not outlive it either.
    """

    versions: Iterator[int] = field(default_factory=lambda: itertools.count(1))
    sources: dict[tuple[str, str], SourceState] = field(default_factory=dict)


_LEDGERS: dict[tuple[Path, str], _Ledger] = {}


class ChromaStore:
    def __init__(self, settings: Settings, embedder: Embedder) -> None:
        self.settings = settings
        self.embedder = embedder
        self._client: Any = None
        self._collection: Any = None
        key = (Path(settings.chroma_path).resolve(), settings.collection_name)
        self._ledger = _LEDGERS.setdefault(key, _Ledger())
        self._connect()

    def _connect(self) -> None:
        path = Path(self.settings.chroma_path)
        path.mkdir(parents=True, exist_ok=True)
        self._client = chromadb.PersistentClient(path=str(path))
        self._collection = self._open_collection()

    @property
    def client(self) -> Any:
        if self._client is None:
            self._connect()
        assert self._client is not None
        return self._client

    @property
    def collection(self) -> Any:
        if self._collection is None:
            self._connect()
        assert self._collection is not None
        return self._collection

    def _index_metadata(self) -> dict[str, str | int]:
        # `hnsw:*` keys configure Chroma's ANN index. Chroma may consume them
        # and omit them from the metadata read-back, so `ann_*` copies stay
        # visible for operators and tests.
        return {
            "hnsw:space": self.settings.hnsw_space,
            "hnsw:M": self.settings.hnsw_m,
            "hnsw:construction_ef": self.settings.hnsw_construction_ef,
            "hnsw:search_ef": self.settings.hnsw_search_ef,
            "ann_space": self.settings.hnsw_space,
            "ann_m": self.settings.hnsw_m,
            "ann_construction_ef": self.settings.hnsw_construction_ef,
            "ann_search_ef": self.settings.hnsw_search_ef,
            "embedding_provider": self.embedder.name,
            "embedding_dim": self.embedder.dim,
        }

    def _collection_names(self) -> list[str]:
        names: list[str] = []
        assert self._client is not None
        for item in self._client.list_collections():
            names.append(item if isinstance(item, str) else item.name)
        return names

    def _open_collection(self) -> Any:
        name = self.settings.collection_name
        existing = self._collection_names()
        metadata = self._index_metadata()
        assert self._client is not None
        if name not in existing:
            return self._client.create_collection(name=name, metadata=metadata)
        collection = self._client.get_collection(name=name)
        stored = collection.metadata or {}
        provider = stored.get("embedding_provider")
        width = stored.get("embedding_dim")
        if provider and provider != self.embedder.name:
            raise IndexMismatch(
                f"Collection '{name}' was built with embedder '{provider}', "
                f"not '{self.embedder.name}'. Use a new collection or re-ingest."
            )
        if width and int(width) != self.embedder.dim:
            raise IndexMismatch(
                f"Collection '{name}' has embedding dim {width}, "
                f"not {self.embedder.dim}."
            )
        return collection

    def index_metadata(self) -> dict:
        return dict(self.collection.metadata or {})

    def revision(self) -> int:
        try:
            return int(self._revision_file().read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            return 0

    def _bump(self) -> None:
        path = self._revision_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path.with_suffix(".lock"), "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            current = self.revision()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(str(current + 1), encoding="utf-8")
            os.replace(tmp, path)

    def _revision_file(self) -> Path:
        # Beside the index directory, not in it, so `reset` cannot rewind the counter.
        root = Path(self.settings.chroma_path)
        return root.with_name(f".{root.name}.{self.settings.collection_name}.revision")

    def count(self) -> int:
        return int(self.collection.count())

    def _records(self, where: dict | None, *, documents: bool = False) -> Iterator[tuple[str, dict, str]]:
        # Unbounded metadata reads can exceed SQLite's variable limit in Chroma.
        # Keep offsets stable while an upload or delete waits to change the collection.
        include = ["metadatas", "documents"] if documents else ["metadatas"]
        with _WRITES:
            offset = 0
            while True:
                page = self.collection.get(where=where, include=include, limit=_READ_PAGE_SIZE, offset=offset)
                ids = page["ids"]
                texts = page["documents"] if documents else [""] * len(ids)
                yield from zip(ids, page["metadatas"], texts, strict=True)
                if len(ids) < _READ_PAGE_SIZE:
                    return
                offset += len(ids)

    def list_sources(
        self, tenant: str | None = None, groups: tuple[str, ...] | None = None
    ) -> list[dict[str, str | int]]:
        """Group stored chunks by source file, under the same tenant/ACL predicate as search."""
        if self.count() == 0:
            return []
        where = MetadataFilter(tenant=tenant, groups=groups).to_where()
        grouped: dict[str, dict[str, str | int]] = {}
        for _, meta, _ in self._records(where):
            if not meta:
                continue
            source = str(meta.get("source") or "unknown")
            row = grouped.get(source)
            if row is None:
                row = {
                    "source": source,
                    "file_type": str(meta.get("file_type") or ""),
                    "chunks": 0,
                    "ingested_at": str(meta.get("ingested_at") or ""),
                }
                grouped[source] = row
            row["chunks"] = int(row["chunks"]) + 1
            ingested = str(meta.get("ingested_at") or "")
            if ingested >= str(row["ingested_at"]):
                row["ingested_at"] = ingested
                row["file_type"] = str(meta.get("file_type") or row["file_type"])
        return sorted(grouped.values(), key=lambda item: str(item["source"]))

    def upsert(self, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must be the same length")
        if not chunks:
            return
        with _WRITES:
            self.collection.upsert(
                ids=[chunk.id for chunk in chunks],
                documents=[chunk.text for chunk in chunks],
                metadatas=[chunk.metadata for chunk in chunks],
                embeddings=embeddings,
            )
            self._bump()

    def delete_source(
        self, source: str, tenant: str | None = None, groups: tuple[str, ...] | None = None
    ) -> int:
        if not source:
            return 0  # an empty filter would match every document
        # Taken before any wait: an upload accepted while this delete waits is newer and must win.
        version = self.next_version()
        where = MetadataFilter(source=source, tenant=tenant, groups=groups).to_where()
        with _WRITES:
            doomed: dict[str, str] = {}
            for chunk_id, meta, _ in self._records(where):
                owner = str((meta or {}).get("tenant_id") or "")
                current = self._ledger.sources.get((owner, source))
                if current is None or current.version <= version:
                    doomed[chunk_id] = owner
            if doomed:
                self.collection.delete(ids=list(doomed))
                self._bump()
                for owner in set(doomed.values()):
                    self._ledger.sources[(owner, source)] = SourceState(version, "")
            return len(doomed)

    def next_version(self) -> int:
        # Without `_WRITES`, so accepting an upload never waits for a write.
        return next(self._ledger.versions)

    def source_state(self, source: str, tenant: str) -> SourceState | None:
        return self._ledger.sources.get((tenant, source))

    def can_replace(self, source: str, tenant: str, groups: tuple[str, ...]) -> bool:
        owned = MetadataFilter(source=source, tenant=tenant).to_where()
        visible = MetadataFilter(source=source, tenant=tenant, groups=groups).to_where()

        def all_visible() -> bool:
            total = len(self.collection.get(where=owned, include=[]).get("ids") or [])
            return total == len(self.collection.get(where=visible, include=[]).get("ids") or [])

        if all_visible():
            return True
        with _WRITES:  # a write between the two reads looks like a hidden chunk
            return all_visible()

    def confirm_source(self, source: str, tenant: str, version: int, fingerprint: str) -> bool:
        with _WRITES:
            current = self._ledger.sources.get((tenant, source))
            if current is None or current.fingerprint != fingerprint or current.version > version:
                return False
            self._ledger.sources[(tenant, source)] = SourceState(version, fingerprint)
            return True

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
        with _WRITES:
            owned = MetadataFilter(source=source, tenant=tenant)
            existing = set(self.collection.get(where=owned.to_where(), include=[]).get("ids") or [])
            if writer_groups is not None and not self.can_replace(source, tenant, writer_groups):
                raise SourceForbidden(f"{source} exists with an ACL you cannot read")
            current = self._ledger.sources.get((tenant, source))
            if current is not None and current.version > version:
                return "superseded"
            if current is not None:
                # If a step below fails, the index matches neither fingerprint.
                self._ledger.sources[(tenant, source)] = SourceState(current.version, "")
            # New chunks first: a crash in between leaves the document searchable.
            self.upsert(chunks, embeddings)
            stale = existing - {chunk.id for chunk in chunks}
            if stale:
                self.collection.delete(ids=sorted(stale))
                self._bump()
            self._ledger.sources[(tenant, source)] = SourceState(version, fingerprint)
            return "indexed"

    def reset(self) -> Path:
        """Delete the on-disk Chroma directory. The next call reopens an empty HNSW index."""
        with _WRITES:
            path = Path(self.settings.chroma_path)
            # The whole directory goes, so every collection in it does too.
            for (directory, _), ledger in list(_LEDGERS.items()):
                if directory == path.resolve():
                    ledger.sources.clear()
            self._client = None
            self._collection = None
            _release_chroma_clients()
            if path.exists():
                shutil.rmtree(path)
            self._bump()
            return path

    def search(
        self,
        query: str,
        filters: MetadataFilter | None = None,
        candidate_k: int | None = None,
    ) -> list[RetrievedChunk]:
        total = self.count()
        if total == 0:
            return []
        limit = min(candidate_k or self.settings.candidate_k, total)
        where = filters.to_where() if filters else None
        result = self.collection.query(
            query_embeddings=[self.embedder.embed_query(query)],
            n_results=limit,
            where=where,
            include=["documents", "metadatas", "distances"],
        )
        ids = (result.get("ids") or [[]])[0]
        documents = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        hits: list[RetrievedChunk] = []
        for index, chunk_id in enumerate(ids):
            distance = float(distances[index]) if index < len(distances) else 1.0
            similarity = 1.0 - distance if self.settings.hnsw_space == "cosine" else -distance
            metadata = dict(metadatas[index] or {})
            hits.append(
                RetrievedChunk(
                    id=chunk_id,
                    text=documents[index] or "",
                    metadata=metadata,
                    score=similarity,
                )
            )
        return hits

    def scan(self, filters: MetadataFilter | None = None) -> list[RetrievedChunk]:
        where = filters.to_where() if filters else None
        return [
            RetrievedChunk(id=chunk_id, text=text or "", metadata=dict(meta or {}), score=0.0)
            for chunk_id, meta, text in self._records(where, documents=True)
        ]


def _release_chroma_clients() -> None:
    """Drop Chroma's process-wide client cache so the directory can be removed."""
    for module_name in (
        "chromadb.api.shared_system_client",
        "chromadb.api.client",
    ):
        try:
            module = __import__(module_name, fromlist=["SharedSystemClient"])
        except ImportError:
            continue
        shared = getattr(module, "SharedSystemClient", None)
        clear = getattr(shared, "clear_system_cache", None)
        if clear is not None:
            clear()
            return
