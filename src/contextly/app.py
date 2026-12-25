"""Composition root for ingestion, retrieval, and evaluation.

The CLI and the HTTP API construct `ProductionRAG` and do not talk to the
index themselves.
"""

from __future__ import annotations

import contextlib
import re
import threading
import time
import uuid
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
from contextly.indexing.base import SourceForbidden, open_store
from contextly.indexing.embeddings import build_embedder
from contextly.indexing.filters import PUBLIC_ACL, MetadataFilter
from contextly.ingestion.loaders import check_filename, document_id, file_type_for
from contextly.ingestion.pipeline import DEFAULT_TENANT, ingest_path
from contextly.ingestion.strategies import build_chunker
from contextly.jobs.base import IngestJob, JobQueue, JobResult, JobStatus, build_job_queue
from contextly.jobs.runner import IndexParts, discard, run_job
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
        self._jobs: JobQueue | None = None
        self._jobs_lock = threading.Lock()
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

    @property
    def jobs(self) -> JobQueue:
        """The upload queue, opened on first use so one-shot commands never start it."""
        with self._jobs_lock:
            if self._jobs is None:
                self._jobs = build_job_queue(self.settings, self.run_job)
                _sweep_uploads(self.settings.upload_dir, self._jobs.orphaned_after_seconds)
            return self._jobs

    def submit_upload(
        self,
        source: str,
        content: bytes,
        principal: Principal,
        acl: Sequence[str] = (PUBLIC_ACL,),
        writer_groups: tuple[str, ...] | None = None,
        request_id: str = "",
    ) -> str:
        """Store an upload, queue it, and return its job id.

        Anything that can be refused now is refused now. The version taken here
        is what makes the latest upload win, whatever order the jobs finish in.
        """
        check_filename(source)
        file_type_for(Path(source))
        if writer_groups is not None and not self.store.can_replace(source, principal.tenant, writer_groups):
            raise SourceForbidden(f"{source} exists with an ACL you cannot read")
        self.jobs.check_capacity()
        job_id = uuid.uuid4().hex
        folder = self.settings.upload_dir.resolve() / job_id
        # Stored under a fixed name: the filename is user content and belongs in the job only.
        path = folder / f"upload{Path(source).suffix.lower()}"
        job = IngestJob(
            job_id=job_id,
            path=str(path),
            source=source,
            tenant=principal.tenant,
            acl=tuple(acl),
            writer_groups=writer_groups,
            version=self.store.next_version(),
            owner=_job_owner(principal),
            request_id=request_id,
        )
        try:
            folder.mkdir(parents=True, mode=0o700)
            path.write_bytes(content)
            self.jobs.enqueue(job)
        except BaseException:
            discard(job)
            raise
        logger.info("job.queued", job_id=job_id, doc_id=document_id(source))
        return job_id

    def job_status(self, job_id: str, principal: Principal) -> JobStatus | None:
        """The job, only for the API key that created it."""
        status = self.jobs.status(job_id)
        return status if status is not None and status.owner == _job_owner(principal) else None

    def run_job(self, job: IngestJob) -> JobResult:
        try:
            return run_job(job, self.settings, lambda: IndexParts(self.store, self.embedder, self.chunker))
        finally:
            self.retriever.invalidate()

    def close(self) -> None:
        with self._jobs_lock:
            if self._jobs is not None:
                self._jobs.close()

    def delete_source(self, source: str, principal: Principal | None = None) -> int:
        """Delete a source's chunks the principal can read. `None` deletes across every tenant."""
        tenant = principal.tenant if principal else None
        groups = principal.groups if principal else None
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


def _job_owner(principal: Principal) -> str:
    return principal.key_digest or "anonymous"


def _sweep_uploads(root: Path, max_age_seconds: float) -> None:
    """Remove uploads whose job no longer exists, left by a process that died.

    Only touches what `submit_upload` creates: `UPLOAD_DIR` may be set to a
    folder that also holds other data.
    """
    cutoff = time.time() - max_age_seconds
    for path in root.glob("*/upload.*"):
        folder = path.parent
        with contextlib.suppress(OSError):  # another process may be sweeping too
            if re.fullmatch(r"[0-9a-f]{32}", folder.name) and not folder.is_symlink() and path.stat().st_mtime < cutoff:
                path.unlink()
                folder.rmdir()


def _retrieved_sections(chunks: list[RetrievedChunk]) -> list[str]:
    sections: list[str] = []
    for chunk in chunks:
        sections.append(str(chunk.metadata.get("section_path", "")))
        titles = chunk.metadata.get("section_titles") or []
        if isinstance(titles, list):
            sections.extend(str(title) for title in titles)
    return sections
