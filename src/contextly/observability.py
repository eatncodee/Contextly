"""Local query audit log and optional Langfuse trace export."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from uuid import uuid4

from contextly.config import Settings
from contextly.domain import GenerationResult

logger = logging.getLogger(__name__)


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
                logger.warning("Langfuse credentials are set but the langfuse package is missing")

    def record(self, result: GenerationResult) -> None:
        record = {
            "timestamp": datetime.now(UTC).isoformat(),
            "query_id": str(uuid4()),
            "question": result.question,
            "filters": result.filters,
            "rewrites": result.rewrites,
            "generator": result.generator,
            "pipeline": result.pipeline,
            "answer": result.answer,
            "chunks": [
                {
                    "id": chunk.id,
                    "text": chunk.text,
                    "metadata": chunk.metadata,
                    "score": chunk.score,
                    "rerank_score": chunk.rerank_score,
                    "signals": chunk.signals,
                    "citation": chunk.citation,
                }
                for chunk in result.chunks
            ],
        }
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            except OSError:
                logger.exception("Could not append query audit record to %s", self.path)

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
                logger.exception("Could not export query observation to Langfuse")
