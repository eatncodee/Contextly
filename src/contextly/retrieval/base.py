"""The retriever port and its implementations.

A retriever turns a query and a metadata filter into scored candidates. The
filter is always evaluated inside the store: dense search pushes it into the
ANN probe, and sparse search builds its BM25 index over `store.scan(filters)`.

Every hit records what each retriever thought of it in `signals`, so the
reranker and the query log can see the raw dense and lexical scores.
"""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from dataclasses import replace
from typing import Protocol

from contextly.config import Settings
from contextly.domain import RetrievedChunk
from contextly.indexing.base import VectorIndex
from contextly.indexing.filters import MetadataFilter
from contextly.registry import Registry
from contextly.retrieval.bm25 import BM25Index


class Retriever(Protocol):
    name: str

    def retrieve(self, query: str, filters: MetadataFilter, k: int) -> list[RetrievedChunk]: ...

    def invalidate(self) -> None:
        """Drop any cache built from the store. Called after ingest and reset."""
        ...


class DenseRetriever:
    """ANN search over the vector index. Score is cosine similarity."""

    name = "dense"

    def __init__(self, store: VectorIndex) -> None:
        self._store = store

    def retrieve(self, query: str, filters: MetadataFilter, k: int) -> list[RetrievedChunk]:
        hits = self._store.search(query, filters=filters, candidate_k=k)
        return [replace(hit, signals={**hit.signals, "dense": hit.score}) for hit in hits]

    def invalidate(self) -> None:
        return None


class SparseRetriever:
    """BM25 over every chunk that passes the filter.

    Score is BM25 divided by the best BM25 for the query, so it lies in
    [0, 1] like the dense score. The raw value is kept in `signals["bm25"]`.
    The index for each filter is cached until `invalidate`.
    """

    name = "bm25"

    max_cached = 32

    def __init__(self, store: VectorIndex, k1: float = 1.5, b: float = 0.75) -> None:
        self._store = store
        self._k1 = k1
        self._b = b
        self._cache: OrderedDict[str, tuple[int, list[RetrievedChunk], BM25Index]] = OrderedDict()
        self._lock = threading.Lock()

    def retrieve(self, query: str, filters: MetadataFilter, k: int) -> list[RetrievedChunk]:
        pool, index = self._index(filters)
        if not pool:
            return []
        raw = index.scores(query)
        best = max(raw) or 1.0
        ranked = sorted(
            (
                (score, chunk)
                for score, chunk in zip(raw, pool, strict=True)
                if score > 0
            ),
            key=lambda item: item[0],
            reverse=True,
        )[:k]
        return [
            replace(chunk, score=score / best, signals={**chunk.signals, "bm25": score})
            for score, chunk in ranked
        ]

    def invalidate(self) -> None:
        with self._lock:
            self._cache.clear()

    def _index(self, filters: MetadataFilter) -> tuple[list[RetrievedChunk], BM25Index]:
        """BM25 postings for this filter, rebuilt when any process has written to the store.

        The revision is read before the scan and stored with the result, so a
        write that lands during the scan leaves an entry that is already stale
        and is rebuilt on the next query. At most `max_cached` filters are kept.
        """
        key = json.dumps(filters.as_dict(), sort_keys=True)
        with self._lock:
            revision = self._store.revision()
            cached = self._cache.get(key)
            if cached is not None and cached[0] == revision:
                self._cache.move_to_end(key)
                return cached[1], cached[2]
            pool = self._store.scan(filters)
            index = BM25Index.from_texts([chunk.text for chunk in pool], k1=self._k1, b=self._b)
            self._cache[key] = (revision, pool, index)
            self._cache.move_to_end(key)
            while len(self._cache) > self.max_cached:
                self._cache.popitem(last=False)
            return pool, index


class HybridRetriever:
    """Reciprocal rank fusion of dense and sparse results.

    RRF scores a chunk by `sum(1 / (rrf_k + rank))` across the two lists. It
    needs no score calibration between cosine and BM25, which is why it is
    the standard fusion for hybrid search. Score is normalized so the top
    hit is 1. The dense similarity is kept in `signals["dense"]` when the
    chunk came back from the ANN probe.
    """

    name = "hybrid"

    def __init__(self, dense: Retriever, sparse: Retriever, rrf_k: int = 60) -> None:
        self._dense = dense
        self._sparse = sparse
        self._rrf_k = rrf_k

    def retrieve(self, query: str, filters: MetadataFilter, k: int) -> list[RetrievedChunk]:
        fused: dict[str, float] = {}
        chunks: dict[str, RetrievedChunk] = {}
        for hits in (self._dense.retrieve(query, filters, k), self._sparse.retrieve(query, filters, k)):
            for rank, hit in enumerate(hits, start=1):
                fused[hit.id] = fused.get(hit.id, 0.0) + 1.0 / (self._rrf_k + rank)
                current = chunks.get(hit.id)
                signals = {**(current.signals if current else {}), **hit.signals}
                chunks[hit.id] = replace(hit, signals=signals)
        if not fused:
            return []
        best = max(fused.values())
        ordered = sorted(fused, key=lambda chunk_id: fused[chunk_id], reverse=True)[:k]
        return [
            replace(
                chunks[chunk_id],
                score=fused[chunk_id] / best,
                signals={**chunks[chunk_id].signals, "rrf": fused[chunk_id]},
            )
            for chunk_id in ordered
        ]

    def invalidate(self) -> None:
        self._dense.invalidate()
        self._sparse.invalidate()


RETRIEVERS: Registry[Retriever] = Registry("retriever")
RETRIEVERS.register("dense", lambda settings, store: DenseRetriever(store))
RETRIEVERS.register("bm25", lambda settings, store: SparseRetriever(store))
RETRIEVERS.register(
    "hybrid",
    lambda settings, store: HybridRetriever(DenseRetriever(store), SparseRetriever(store), rrf_k=settings.rrf_k),
)


def build_retriever(settings: Settings, store: VectorIndex) -> Retriever:
    return RETRIEVERS.build(settings.retriever, settings, store)
