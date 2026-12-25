"""Score one chunking strategy and keep a ledger of the runs so far.

The caller's collection is left alone. The chunker name comes from the
caller (`CHUNKER` or `--chunker`). One run evaluates that strategy only.
Recording replaces the previous row for the same name and leaves the others.
`composite_delta` is the difference from the `fixed` row once that row exists.
"""

from __future__ import annotations

import json
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path

from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.domain import EvalReport
from contextly.indexing.base import drop_temporary_collection
from contextly.indexing.filters import MetadataFilter
from contextly.ingestion.strategies import BUILTIN_CHUNKERS


def evaluate_chunker(
    corpus: Path,
    samples: list[dict],
    settings: Settings,
    chunker: str,
    evaluator: str = "heuristic",
) -> dict:
    name = chunker.strip().lower()
    if not name:
        raise ValueError("a chunker name is required")
    with tempfile.TemporaryDirectory(prefix=f"chunker-{name}-") as directory:
        tuned = replace(
            settings,
            chroma_path=Path(directory) / "chroma",
            chunker=name,
            collection_name=f"compare_{name}_{uuid.uuid4().hex[:12]}",
        )
        try:
            rag = ProductionRAG(tuned)
            ingested = rag.ingest(corpus).whole()
            reports = [_score(rag, sample, evaluator) for sample in samples]
        finally:
            drop_temporary_collection(tuned)
    return _summarize(name, ingested.chunks_written, reports)


def record_chunker_result(path: Path, row: dict) -> list[dict]:
    """Insert or replace this chunker's row and rewrite the ledger."""
    existing: list[dict] = []
    if path.exists():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, list):
            raise ValueError(f"{path} must contain a JSON list")
        existing = [item for item in loaded if item.get("chunker") != row["chunker"]]
    existing.append(row)
    order = {name: index for index, name in enumerate(BUILTIN_CHUNKERS)}
    existing.sort(key=lambda item: order.get(str(item.get("chunker")), len(order)))
    fixed = next((item for item in existing if item.get("chunker") == "fixed"), None)
    baseline = None if fixed is None else fixed.get("composite")
    for item in existing:
        composite = item.get("composite")
        item["composite_delta"] = (
            None if baseline is None else _delta(composite, baseline)
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    return existing


def _score(rag: ProductionRAG, sample: dict, evaluator: str = "heuristic") -> EvalReport:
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


def _delta(value: float | None, baseline: float | None) -> float | None:
    if value is None or baseline is None:
        return None
    return round(value - baseline, 4)


def _mean(values: list[float | None]) -> float | None:
    present = [value for value in values if value is not None]
    if not present:
        return None
    return round(sum(present) / len(present), 4)
