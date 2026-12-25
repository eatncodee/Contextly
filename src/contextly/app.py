"""Composition root for ingestion, retrieval, and evaluation.

The CLI and the HTTP API construct `ProductionRAG` and do not talk to the
index themselves.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from contextly.config import Settings, load_settings
from contextly.domain import EvalReport, EvalSample, GenerationResult, IngestReport, RetrievedChunk
from contextly.evaluation.evaluator import HeuristicEvaluator, RagasEvaluator
from contextly.generation.abstain import build_abstention
from contextly.generation.freshness import freshness_warnings
from contextly.generation.generator import build_generator
from contextly.generation.pipeline import answer_question
from contextly.generation.reranker import build_reranker
from contextly.generation.rewrite import build_rewriter
from contextly.indexing.base import open_store
from contextly.indexing.embeddings import build_embedder
from contextly.indexing.filters import PUBLIC_ACL, MetadataFilter
from contextly.ingestion.loaders import document_id
from contextly.ingestion.pipeline import DEFAULT_TENANT, ingest_path, source_lock
from contextly.ingestion.strategies import build_chunker
from contextly.logs import get_logger
from contextly.observability import QueryObserver
from contextly.retrieval.base import build_retriever
from contextly.security import Principal, scope

logger = get_logger(__name__)


class ProductionRAG:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        self.embedder = build_embedder(self.settings)
        self.store = open_store(self.settings, self.embedder)
        self.retriever = build_retriever(self.settings, self.store)
        self.reranker = build_reranker(self.settings)
        self.generator = build_generator(self.settings)
        self.abstention = build_abstention(self.settings)
        self.evaluator = HeuristicEvaluator(self.embedder)
        self.ragas_evaluator = RagasEvaluator(self.embedder, self.settings)
        self.observer = QueryObserver(self.settings)
        self.chunker = build_chunker(self.settings.chunker, self.settings, self.embedder)
        self.rewriter = build_rewriter(self.settings)
        logger.info(
            "app.ready",
            profile=self.settings.profile or "env",
            store=self.settings.resolved_vector_store(),
            embedder=self.embedder.name,
            chunker=self.chunker.name,
            retriever=self.retriever.name,
            reranker=self.reranker.name,
            generator=self.generator.name,
        )

    def describe(self) -> dict[str, str]:
        """Which implementation runs each stage. Recorded on every answer."""
        return {
            "profile": self.settings.profile or "env",
            "embedder": self.embedder.name,
            "chunker": self.chunker.name,
            "retriever": self.retriever.name,
            "query_rewrite": self.rewriter.name,
            "reranker": self.reranker.name,
            "generator": self.generator.name,
            "abstention": self.abstention.name,
        }

    def reset(self) -> Path:
        """Drop the active collection. Chroma removes its directory. pgvector drops its table."""
        path = self.store.reset()
        logger.warning("index.reset", store=self.settings.resolved_vector_store())
        self.retriever.invalidate()
        return path

    def ingest(
        self,
        path: Path,
        tenant: str = DEFAULT_TENANT,
        acl: Sequence[str] = (PUBLIC_ACL,),
        writer_groups: tuple[str, ...] | None = None,
    ) -> IngestReport:
        try:
            return ingest_path(
                path,
                store=self.store,
                embedder=self.embedder,
                chunk_size=self.settings.chunk_size,
                chunk_overlap=self.settings.chunk_overlap,
                chunker=self.chunker,
                tenant=tenant,
                acl=acl,
                writer_groups=writer_groups,
            )
        finally:
            self.retriever.invalidate()

    def delete_source(self, source: str, principal: Principal | None = None) -> int:
        """Delete a source's chunks the principal can read. `None` deletes across every tenant."""
        tenant = principal.tenant if principal else None
        groups = principal.groups if principal else None
        with source_lock(tenant or DEFAULT_TENANT, source):
            deleted = self.store.delete_source(source, tenant=tenant, groups=groups)
        self.retriever.invalidate()
        logger.info("source.deleted", doc_id=document_id(source), tenant=tenant or "all", chunks=deleted)
        return deleted

    def query(
        self,
        question: str,
        filters: MetadataFilter | None = None,
        top_k: int | None = None,
        principal: Principal | None = None,
        request_id: str | None = None,
    ) -> GenerationResult:
        """Answer `question`. With a `principal`, only its tenant's permitted chunks are searched."""
        if principal is not None:
            filters = scope(filters, principal)
        result = answer_question(
            question,
            retriever=self.retriever,
            reranker=self.reranker,
            generator=self.generator,
            filters=filters,
            top_k=top_k or self.settings.top_k,
            candidate_k=self.settings.candidate_k,
            rewriter=self.rewriter,
            pipeline=self.describe(),
            abstention=self.abstention,
        )
        cited_ids = {citation.chunk_id for citation in result.citations}
        result.warnings = freshness_warnings(
            [chunk for chunk in result.chunks if chunk.id in cited_ids], self.settings.stale_after_days
        )
        self.observer.record(result, request_id=request_id)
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
