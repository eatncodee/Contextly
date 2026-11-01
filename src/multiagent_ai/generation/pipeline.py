"""Phase 2: optional rewrite, filter, semantic search, rerank, generate."""

from __future__ import annotations

from dataclasses import replace

from multiagent_ai.generation.generator import ExtractiveGenerator, GeminiGenerator
from multiagent_ai.generation.reranker import HybridReranker
from multiagent_ai.generation.rewrite import QueryRewriter
from multiagent_ai.indexing.filters import MetadataFilter
from multiagent_ai.indexing.store import VectorStore
from multiagent_ai.models import Citation, GenerationResult, RetrievedChunk


def answer_question(
    question: str,
    store: VectorStore,
    reranker: HybridReranker,
    generator: ExtractiveGenerator | GeminiGenerator,
    filters: MetadataFilter | None = None,
    top_k: int = 5,
    candidate_k: int = 20,
    rewriter: QueryRewriter | None = None,
) -> GenerationResult:
    filters = filters or MetadataFilter()
    variants = rewriter.rewrite(question) if rewriter is not None else [question]
    if not variants:
        variants = [question]
    hits = _search_variants(store, variants, filters, candidate_k)
    ranked = expand_parents(reranker.rerank(question, hits, top_k=top_k))
    generated = generator.generate(question, ranked)
    by_id = {chunk.id: chunk for chunk in ranked}
    citations = [
        Citation.from_chunk(by_id[chunk_id])
        for chunk_id in generated.used_ids
        if chunk_id in by_id
    ]
    return GenerationResult(
        question=question,
        answer=generated.text,
        chunks=ranked,
        filters=filters.as_dict(),
        generator=generator.name,
        rewrites=variants,
        citations=citations,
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


def _search_variants(
    store: VectorStore,
    variants: list[str],
    filters: MetadataFilter,
    candidate_k: int,
) -> list[RetrievedChunk]:
    best: dict[str, RetrievedChunk] = {}
    order: list[str] = []
    for variant in variants:
        for hit in store.search(variant, filters=filters, candidate_k=candidate_k):
            current = best.get(hit.id)
            if current is None:
                best[hit.id] = hit
                order.append(hit.id)
            elif hit.score > current.score:
                best[hit.id] = hit
    ranked = sorted((best[chunk_id] for chunk_id in order), key=lambda hit: hit.score, reverse=True)
    return ranked[:candidate_k]
