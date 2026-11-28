"""Rerank ANN candidates with BM25, section overlap, and a diversity pass."""

from __future__ import annotations

import math
from collections import Counter

from contextly.domain import RetrievedChunk
from contextly.text import token_overlap, tokenize


class HybridReranker:
    """Rescore a small candidate set. The ANN index already did recall.

    `semantic_weight`, `bm25_weight`, and `section_weight` should sum to 1.
    `mmr_lambda` closer to 1 prefers relevance. Closer to 0 prefers diversity.
    """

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
        bm25_scores = self._bm25(query, [hit.text for hit in hits])
        bm25_norm = _minmax(bm25_scores)
        rescored: list[RetrievedChunk] = []
        for hit, lexical in zip(hits, bm25_norm, strict=True):
            section = str(hit.metadata.get("section_title", ""))
            section_score = token_overlap(query, section)
            combined = (
                self.semantic_weight * _clamp01(hit.score)
                + self.bm25_weight * lexical
                + self.section_weight * section_score
            )
            rescored.append(
                RetrievedChunk(
                    id=hit.id,
                    text=hit.text,
                    metadata=hit.metadata,
                    score=hit.score,
                    rerank_score=combined,
                )
            )
        rescored.sort(key=lambda hit: hit.rerank_score or 0.0, reverse=True)
        # Drop neighbors that are far below the best score. A tiny corpus
        # otherwise fills top_k with chunks the query barely touched.
        strong = _relative_cutoff(rescored, ratio=0.45)
        return _mmr(strong, top_k, self.mmr_lambda)

    def _bm25(self, query: str, documents: list[str]) -> list[float]:
        tokenized = [tokenize(document) for document in documents]
        query_tokens = tokenize(query)
        doc_count = len(tokenized)
        if doc_count == 0 or not query_tokens:
            return [0.0] * doc_count
        avg_len = sum(len(tokens) for tokens in tokenized) / doc_count or 1.0
        document_frequency: Counter[str] = Counter()
        for tokens in tokenized:
            document_frequency.update(set(tokens))
        scores: list[float] = []
        for tokens in tokenized:
            frequencies = Counter(tokens)
            length = len(tokens) or 1
            score = 0.0
            for term in query_tokens:
                if term not in frequencies:
                    continue
                df = document_frequency[term]
                idf = math.log(1 + (doc_count - df + 0.5) / (df + 0.5))
                freq = frequencies[term]
                denom = freq + self.k1 * (1 - self.b + self.b * length / avg_len)
                score += idf * (freq * (self.k1 + 1)) / denom
            scores.append(score)
        return scores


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
