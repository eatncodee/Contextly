"""Phase 2: filter, semantic search, rerank, generate."""

from __future__ import annotations

from multiagent_ai.generation.generator import ExtractiveGenerator, GeminiGenerator
from multiagent_ai.generation.reranker import HybridReranker
from multiagent_ai.indexing.filters import MetadataFilter
from multiagent_ai.indexing.store import VectorStore
from multiagent_ai.models import GenerationResult


def answer_question(
    question: str,
    store: VectorStore,
    reranker: HybridReranker,
    generator: ExtractiveGenerator | GeminiGenerator,
    filters: MetadataFilter | None = None,
    top_k: int = 5,
    candidate_k: int = 20,
) -> GenerationResult:
    filters = filters or MetadataFilter()
    hits = store.search(question, filters=filters, candidate_k=candidate_k)
    ranked = reranker.rerank(question, hits, top_k=top_k)
    answer = generator.generate(question, ranked)
    return GenerationResult(
        question=question,
        answer=answer,
        chunks=ranked,
        filters=filters.as_dict(),
        generator=generator.name,
    )
