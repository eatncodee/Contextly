"""Phase 2: optional rewrite, filtered retrieval, rerank, generate."""

from __future__ import annotations

import time
from dataclasses import replace

from contextly.domain import Citation, GenerationResult, RetrievedChunk
from contextly.generation.abstain import AbstentionPolicy
from contextly.generation.generator import NO_INFORMATION, GeneratedAnswer, Generator
from contextly.generation.reranker import Reranker
from contextly.generation.rewrite import QueryRewriter
from contextly.indexing.filters import MetadataFilter
from contextly.retrieval.base import Retriever


def answer_question(
    question: str,
    retriever: Retriever,
    reranker: Reranker,
    generator: Generator,
    filters: MetadataFilter | None = None,
    top_k: int = 5,
    candidate_k: int = 20,
    rewriter: QueryRewriter | None = None,
    pipeline: dict[str, str] | None = None,
    abstention: AbstentionPolicy | None = None,
) -> GenerationResult:
    filters = filters or MetadataFilter()
    clock = _Stopwatch()
    variants = rewriter.rewrite(question) if rewriter is not None else [question]
    if not variants:
        variants = [question]
    clock.lap("rewrite")
    hits = _retrieve_variants(retriever, variants, filters, candidate_k)
    clock.lap("retrieve")
    ranked = expand_parents(reranker.rerank(question, hits, top_k=top_k))
    clock.lap("rerank")
    if abstention is not None and abstention.should_abstain(question, ranked):
        generated = GeneratedAnswer(NO_INFORMATION, [], meta={"guard": f"abstained:{abstention.name}"})
    else:
        generated = generator.generate(question, ranked)
    clock.lap("generate")
    by_id = {chunk.id: chunk for chunk in ranked}
    citations = [
        Citation.from_chunk(by_id[chunk_id])
        for chunk_id in generated.used_ids
        if chunk_id in by_id
    ]
    stages = {**(pipeline or {}), **generated.meta}
    if generated.prompt:
        stages["prompt"] = generated.prompt
    return GenerationResult(
        question=question,
        answer=generated.text,
        chunks=ranked,
        filters=filters.as_dict(),
        generator=generator.name,
        rewrites=variants,
        citations=citations,
        pipeline=stages,
        timings_ms=clock.laps,
        candidates=len(hits),
        candidate_pool=expand_parents(hits),
    )


def expand_parents(chunks: list[RetrievedChunk]) -> list[RetrievedChunk]:
    """Replace child hits with their parent text, once per parent."""
    kept: list[RetrievedChunk] = []
    seen: set[str] = set()
    for chunk in chunks:
        parent_id = str(chunk.metadata.get("parent_id") or "")
        parent_text = str(chunk.metadata.get("parent_text") or "")
        if parent_id and parent_text:
            if parent_id in seen:
                continue
            seen.add(parent_id)
            section = str(chunk.metadata.get("section_path") or "")
            text = f"[{section}]\n{parent_text}" if section else parent_text
            chunk = replace(chunk, text=text)
        kept.append(chunk)
    return kept


def _retrieve_variants(
    retriever: Retriever,
    variants: list[str],
    filters: MetadataFilter,
    candidate_k: int,
) -> list[RetrievedChunk]:
    best: dict[str, RetrievedChunk] = {}
    order: list[str] = []
    for variant in variants:
        for hit in retriever.retrieve(variant, filters, candidate_k):
            current = best.get(hit.id)
            if current is None:
                best[hit.id] = hit
                order.append(hit.id)
            elif hit.score > current.score:
                best[hit.id] = hit
    ranked = sorted((best[chunk_id] for chunk_id in order), key=lambda hit: hit.score, reverse=True)
    return ranked[:candidate_k]


class _Stopwatch:
    def __init__(self) -> None:
        self.laps: dict[str, float] = {}
        self._start = self._last = time.perf_counter()

    def lap(self, stage: str) -> None:
        now = time.perf_counter()
        self.laps[stage] = round((now - self._last) * 1000, 3)
        self.laps["total"] = round((now - self._start) * 1000, 3)
        self._last = now
