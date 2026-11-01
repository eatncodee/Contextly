"""Score the same corpus and questions under each chunking strategy.

Each strategy gets a fresh temporary index. The caller's collection is left
alone. Metrics are means of the heuristic evaluator across the questions.
"""

from __future__ import annotations

import tempfile
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from multiagent_ai.config import Settings
from multiagent_ai.indexing.filters import MetadataFilter
from multiagent_ai.ingestion.strategies import BUILTIN_CHUNKERS
from multiagent_ai.models import EvalReport
from multiagent_ai.rag import ProductionRAG


def compare_chunkers(
    corpus: Path,
    samples: list[dict],
    settings: Settings,
    chunkers: Sequence[str] | None = None,
    evaluator: str = "heuristic",
) -> list[dict]:
    names = list(chunkers) if chunkers else list(BUILTIN_CHUNKERS)
    if not names:
        raise ValueError("compare_chunkers needs at least one chunker")
    rows: list[dict] = []
    for name in names:
        with tempfile.TemporaryDirectory(prefix=f"chunker-{name}-") as directory:
            tuned = replace(
                settings,
                chroma_path=Path(directory) / "chroma",
                chunker=name,
                collection_name="compare",
                query_log_path=Path(directory) / "queries.jsonl",
            )
            rag = ProductionRAG(tuned)
            try:
                ingested = rag.ingest(corpus)
                reports = [_score(rag, sample, evaluator) for sample in samples]
            finally:
                rag.reset()
        rows.append(_summarize(name, ingested.chunks_written, reports))
    return rows


def _score(rag: ProductionRAG, sample: dict, evaluator: str) -> EvalReport:
    filters = MetadataFilter(
        source=sample.get("source"),
        section=sample.get("section_filter"),
        file_type=sample.get("file_type"),
    )
    result = rag.query(sample["question"], filters=filters)
    return rag.evaluate_result(
        result,
        ground_truth=sample.get("ground_truth"),
        relevant_section=sample.get("relevant_section"),
        relevant_chunk_ids=sample.get("relevant_chunk_ids"),
        evaluator=evaluator,
    )


def _summarize(name: str, chunks_written: int, reports: list[EvalReport]) -> dict:
    return {
        "chunker": name,
        "chunks_written": chunks_written,
        "questions": len(reports),
        "faithfulness": _mean([report.faithfulness for report in reports]),
        "answer_relevance": _mean([report.answer_relevance for report in reports]),
        "context_precision": _mean([report.context_precision for report in reports]),
        "context_recall": _mean([report.context_recall for report in reports]),
        "retrieval_hit_rate": _mean([report.retrieval_hit_rate for report in reports]),
        "composite": _mean([report.composite for report in reports]),
    }


def _mean(values: list[float | None]) -> float | None:
    present = [value for value in values if value is not None]
    if not present:
        return None
    return round(sum(present) / len(present), 4)
