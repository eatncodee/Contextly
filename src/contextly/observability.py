"""Local query audit log and optional Langfuse trace export."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

from contextly.config import Settings
from contextly.domain import GenerationResult
from contextly.logs import current_request_id, get_logger

logger = get_logger(__name__)


class QueryObserver:
    """Write query outcomes to an opted-in local log and optional Langfuse."""

    def __init__(self, settings: Settings) -> None:
        self.path = settings.query_log_path
        self._langfuse = None
        if settings.langfuse_public_key and settings.langfuse_secret_key:
            try:
                from langfuse import Langfuse

                self._langfuse = Langfuse(
                    public_key=settings.langfuse_public_key,
                    secret_key=settings.langfuse_secret_key,
                    host=settings.langfuse_host,
                )
            except ImportError:
                logger.warning("langfuse.package_missing")

    def record(self, result: GenerationResult, request_id: str | None = None) -> dict:
        """Build the audit record, write it where configured, and return it."""
        record = build_record(result, request_id or current_request_id())
        timings = result.timings_ms
        logger.info(
            "query.finished",
            request_id=record["query_id"],
            refused=record["refused"],
            candidates=result.candidates,
            chunks=len(result.chunks),
            cited=len(result.citations),
            top_score=round(record["top_score"], 3),
            guard=result.pipeline.get("guard", "-"),
            retrieve_ms=timings.get("retrieve", 0.0),
            rerank_ms=timings.get("rerank", 0.0),
            generate_ms=timings.get("generate", 0.0),
            duration_ms=timings.get("total", 0.0),
        )
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            except OSError:
                logger.exception("query.audit_failed")

        if self._langfuse is not None:
            try:
                with self._langfuse.start_as_current_observation(
                    name="rag-query",
                    as_type="chain",
                    input={"question": result.question, "filters": result.filters},
                    output={"answer": result.answer, "chunks": record["chunks"]},
                    metadata={
                        "query_id": record["query_id"],
                        "generator": result.generator,
                        "pipeline": result.pipeline,
                        "rewrites": result.rewrites,
                    },
                ):
                    pass
                self._langfuse.flush()
            except Exception:
                logger.exception("langfuse.export_failed")
        return record


def build_record(result: GenerationResult, request_id: str | None = None) -> dict:
    """One self-contained audit line: what was asked, what came back, and what was used."""
    from contextly.generation.generator import declines

    used = {citation.chunk_id for citation in result.citations}
    scores = [chunk.rerank_score if chunk.rerank_score is not None else chunk.score for chunk in result.chunks]
    return {
        "timestamp": datetime.now(UTC).isoformat(),
        "query_id": request_id or str(uuid4()),
        "question": result.question,
        "filters": result.filters,
        "rewrites": result.rewrites,
        "generator": result.generator,
        "pipeline": result.pipeline,
        "prompt": result.pipeline.get("prompt", ""),
        "answer": result.answer,
        "refused": declines(result.answer),
        "candidates": result.candidates,
        "top_score": max(scores, default=0.0),
        "timings_ms": result.timings_ms,
        "warnings": result.warnings,
        "usage": {key: result.pipeline[key] for key in ("llm_calls", "tokens", "cost_usd") if key in result.pipeline},
        "chunks": [
            {
                "rank": rank,
                "id": chunk.id,
                "citation": chunk.citation,
                "source": chunk.metadata.get("source", ""),
                "section_path": chunk.metadata.get("section_path", ""),
                "similarity": chunk.signals.get("dense"),
                "score": chunk.score,
                "rerank_score": chunk.rerank_score,
                "signals": chunk.signals,
                "used_in_answer": chunk.id in used,
                "text": chunk.text,
            }
            for rank, chunk in enumerate(result.chunks, start=1)
        ],
    }
