"""The reranker port: rescore retrieved candidates and keep `top_k`."""

from __future__ import annotations

import math
from dataclasses import replace
from pathlib import Path
from typing import Protocol

from contextly.config import Settings
from contextly.domain import RetrievedChunk
from contextly.generation.score_cache import CachedScorer, PairScorer, scorer_identity
from contextly.registry import Registry
from contextly.retrieval.bm25 import BM25Index
from contextly.text import token_overlap


class Reranker(Protocol):
    name: str

    def rerank(self, query: str, hits: list[RetrievedChunk], top_k: int) -> list[RetrievedChunk]: ...


class PassthroughReranker:
    """Keep the retriever's order. The baseline every other reranker is measured against."""

    name = "none"

    def rerank(self, query: str, hits: list[RetrievedChunk], top_k: int) -> list[RetrievedChunk]:
        ordered = sorted(hits, key=lambda hit: hit.score, reverse=True)[: max(top_k, 0)]
        return [replace(hit, rerank_score=hit.score) for hit in ordered]


class HybridReranker:
    """Rescore a small candidate set. The ANN index already did recall.

    `semantic_weight`, `bm25_weight`, and `section_weight` should sum to 1.
    `mmr_lambda` closer to 1 prefers relevance. Closer to 0 prefers diversity.
    The semantic term is the dense similarity when the retriever recorded
    one, otherwise the retriever's own score.
    """

    name = "hybrid"

    def __init__(
        self,
        semantic_weight: float = 0.60,
        bm25_weight: float = 0.30,
        section_weight: float = 0.10,
        mmr_lambda: float = 0.7,
        k1: float = 1.5,
        b: float = 0.75,
    ) -> None:
        self.semantic_weight = semantic_weight
        self.bm25_weight = bm25_weight
        self.section_weight = section_weight
        self.mmr_lambda = mmr_lambda
        self.k1 = k1
        self.b = b

    def rerank(
        self,
        query: str,
        hits: list[RetrievedChunk],
        top_k: int,
    ) -> list[RetrievedChunk]:
        if not hits or top_k <= 0:
            return []
        bm25_scores = BM25Index.from_texts([hit.text for hit in hits], k1=self.k1, b=self.b).scores(query)
        bm25_norm = _minmax(bm25_scores)
        rescored: list[RetrievedChunk] = []
        for hit, lexical in zip(hits, bm25_norm, strict=True):
            section = str(hit.metadata.get("section_title", ""))
            section_score = token_overlap(query, section)
            semantic = hit.signals.get("dense", hit.score)
            combined = (
                self.semantic_weight * _clamp01(semantic)
                + self.bm25_weight * lexical
                + self.section_weight * section_score
            )
            rescored.append(replace(hit, rerank_score=combined))
        rescored.sort(key=lambda hit: hit.rerank_score or 0.0, reverse=True)
        # Drop neighbors that are far below the best score. A tiny corpus
        # otherwise fills top_k with chunks the query barely touched.
        strong = _relative_cutoff(rescored, ratio=0.45)
        return _mmr(strong, top_k, self.mmr_lambda)


def _minmax(values: list[float]) -> list[float]:
    if not values:
        return []
    low = min(values)
    high = max(values)
    if high == low:
        return [0.0 for _ in values]
    return [(value - low) / (high - low) for value in values]


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _relative_cutoff(hits: list[RetrievedChunk], ratio: float) -> list[RetrievedChunk]:
    if not hits:
        return []
    best = hits[0].rerank_score or 0.0
    if best <= 0:
        return hits[:1]
    kept = [hit for hit in hits if (hit.rerank_score or 0.0) >= best * ratio]
    return kept or hits[:1]


def _mmr(hits: list[RetrievedChunk], top_k: int, lambda_mult: float) -> list[RetrievedChunk]:
    """Drop near-duplicate overlap chunks after the relevance sort."""
    selected: list[RetrievedChunk] = []
    pool = list(hits)
    while pool and len(selected) < top_k:
        best_index = 0
        best_value = -1e9
        for index, candidate in enumerate(pool):
            relevance = candidate.rerank_score or 0.0
            redundancy = 0.0
            if selected:
                redundancy = max(token_overlap(candidate.text, chosen.text) for chosen in selected)
            value = lambda_mult * relevance - (1 - lambda_mult) * redundancy
            if value > best_value:
                best_value = value
                best_index = index
        selected.append(pool.pop(best_index))
    return selected


class CrossEncoderReranker:
    """Score each (query, chunk) pair jointly with a local cross-encoder.

    Slower than the hybrid scorer (one model pass per candidate) and usually
    more precise, because the model reads the query and passage together
    instead of comparing two independent vectors.
    """

    name = "cross-encoder"

    def __init__(self, model: str, cache_dir: Path, score_cache: Path | None = None) -> None:
        try:
            from fastembed.rerank.cross_encoder import TextCrossEncoder
        except ImportError as exc:
            raise ImportError("RERANKER=cross-encoder needs `uv sync --extra local`") from exc
        encoder = TextCrossEncoder(model_name=model, cache_dir=str(cache_dir))
        self._model: PairScorer = encoder
        if score_cache:
            identity = scorer_identity(Path(encoder.model._model_dir), Path(__file__))  # type: ignore[attr-defined]
            self._model = CachedScorer(encoder, identity, score_cache)

    def rerank(self, query: str, hits: list[RetrievedChunk], top_k: int) -> list[RetrievedChunk]:
        if not hits or top_k <= 0:
            return []
        # A batch is padded to its longest passage. On the CPUs we measured, padding costs more than batching saves.
        logits = list(self._model.rerank(query, [hit.text for hit in hits], batch_size=1))
        scored = [
            replace(hit, rerank_score=_sigmoid(logit), signals={**hit.signals, "cross_encoder": float(logit)})
            for hit, logit in zip(hits, logits, strict=True)
        ]
        scored.sort(key=lambda hit: hit.rerank_score or 0.0, reverse=True)
        return scored[:top_k]


def _sigmoid(value: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-50.0, min(50.0, float(value)))))


RERANKERS: Registry[Reranker] = Registry("reranker")
RERANKERS.register(
    "cross-encoder",
    lambda settings: CrossEncoderReranker(
        settings.cross_encoder_model, settings.model_cache_dir, settings.rerank_cache_path
    ),
)
RERANKERS.register("none", lambda settings: PassthroughReranker())
RERANKERS.register(
    "hybrid",
    lambda settings: HybridReranker(
        semantic_weight=settings.rerank_semantic_weight,
        bm25_weight=settings.rerank_bm25_weight,
        section_weight=settings.rerank_section_weight,
        mmr_lambda=settings.mmr_lambda,
    ),
)


def build_reranker(settings: Settings) -> Reranker:
    return RERANKERS.build(settings.reranker, settings)
