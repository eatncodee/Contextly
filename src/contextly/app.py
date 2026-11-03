"""Composition root for ingestion, retrieval, and evaluation.

The CLI and the HTTP API construct `ProductionRAG` and do not talk to the
index themselves.
"""

from __future__ import annotations

from pathlib import Path

from contextly.config import Settings
from contextly.evaluation.evaluator import HeuristicEvaluator, RagasEvaluator
from contextly.generation.generator import build_generator
from contextly.generation.pipeline import answer_question
from contextly.generation.reranker import HybridReranker
from contextly.generation.rewrite import build_rewriter
from contextly.indexing.embeddings import build_embedder
from contextly.indexing.filters import MetadataFilter
from contextly.indexing.base import open_store
from contextly.ingestion.pipeline import ingest_path
from contextly.ingestion.strategies import build_chunker
from contextly.domain import EvalReport, EvalSample, GenerationResult, IngestReport, RetrievedChunk
from contextly.observability import QueryObserver


class ProductionRAG:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self.embedder = build_embedder(self.settings)
        self.store = open_store(self.settings, self.embedder)
        self.reranker = HybridReranker(
            semantic_weight=self.settings.rerank_semantic_weight,
            bm25_weight=self.settings.rerank_bm25_weight,
            section_weight=self.settings.rerank_section_weight,
            mmr_lambda=self.settings.mmr_lambda,
        )
        self.generator = build_generator(self.settings)
        self.evaluator = HeuristicEvaluator(self.embedder)
        self.ragas_evaluator = RagasEvaluator(self.embedder)
        self.observer = QueryObserver(self.settings)
        self.chunker = build_chunker(self.settings.chunker, self.settings, self.embedder)
        self.rewriter = build_rewriter(self.settings)

    def reset(self) -> Path:
        """Drop the active collection. Chroma removes its directory. pgvector drops its table."""
        return self.store.reset()

    def ingest(self, path: Path) -> IngestReport:
        return ingest_path(
            path,
            store=self.store,
            embedder=self.embedder,
            chunk_size=self.settings.chunk_size,
            chunk_overlap=self.settings.chunk_overlap,
            chunker=self.chunker,
        )

    def query(
        self,
        question: str,
        filters: MetadataFilter | None = None,
        top_k: int | None = None,
    ) -> GenerationResult:
        result = answer_question(
            question,
            store=self.store,
            reranker=self.reranker,
            generator=self.generator,
            filters=filters,
            top_k=top_k or self.settings.top_k,
            candidate_k=self.settings.candidate_k,
            rewriter=self.rewriter,
        )
        self.observer.record(result)
        return result

    def evaluate_result(
        self,
        result: GenerationResult,
        ground_truth: str | None = None,
        relevant_section: str | None = None,
        relevant_chunk_ids: list[str] | None = None,
        evaluator: str = "heuristic",
    ) -> EvalReport:
        sample = EvalSample(
            question=result.question,
            answer=result.answer,
            contexts=[chunk.text for chunk in result.chunks],
            ground_truth=ground_truth,
            relevant_chunk_ids=relevant_chunk_ids or [],
            retrieved_chunk_ids=[chunk.id for chunk in result.chunks],
            relevant_section=relevant_section,
            retrieved_sections=_retrieved_sections(result.chunks),
        )
        return self._evaluator(evaluator).evaluate(sample)

    def evaluate(self, sample: EvalSample, evaluator: str = "heuristic") -> EvalReport:
        return self._evaluator(evaluator).evaluate(sample)

    def _evaluator(self, name: str):
        if name == "heuristic":
            return self.evaluator
        if name == "ragas":
            return self.ragas_evaluator
        raise ValueError(f"Unknown evaluator: {name}")


def _retrieved_sections(chunks: list[RetrievedChunk]) -> list[str]:
    sections: list[str] = []
    for chunk in chunks:
        sections.append(str(chunk.metadata.get("section_path", "")))
        titles = chunk.metadata.get("section_titles") or []
        if isinstance(titles, list):
            sections.extend(str(title) for title in titles)
    return sections
