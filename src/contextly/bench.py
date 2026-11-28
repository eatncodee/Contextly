"""Benchmark pipeline profiles against the golden set.

Each group of profiles that share an index (embedder plus chunking settings)
ingests the corpus once into a TTL sandbox, then every profile in the group
answers every golden item. Item failures are recorded, not raised, so one
bad item cannot hide the rest of the run.
"""

from __future__ import annotations

import logging
import subprocess
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.domain import RetrievedChunk
from contextly.evaluation import metrics
from contextly.evaluation.golden import GoldenItem
from contextly.generation.generator import declines
from contextly.indexing.filters import MetadataFilter
from contextly.sandbox import DEFAULT_ROOT, Sandbox, sandbox

logger = logging.getLogger(__name__)

INDEX_KEYS = (
    "embedding_provider",
    "embedding_model",
    "chunker",
    "chunk_size",
    "chunk_overlap",
    "parent_chunk_size",
    "child_chunk_size",
    "child_chunk_overlap",
    "semantic_breakpoint_percentile",
    "agentic_propositions",
)


@dataclass
class ItemResult:
    id: str
    category: str
    difficulty: str
    answerable: bool
    refused: bool = False
    answer: str = ""
    retrieval: dict[str, float] = field(default_factory=dict)
    citations: dict[str, float] = field(default_factory=dict)
    stage: str = ""
    candidate_recall: float | None = None
    answer_f1: float | None = None
    faithfulness: float | None = None
    latency_ms: float = 0.0
    retrieved: list[dict[str, object]] = field(default_factory=list)
    cited_ids: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass
class ProfileRun:
    profile: str
    pipeline: dict[str, str]
    index: dict[str, object]
    chunks: int
    ingest_seconds: float
    items: list[ItemResult]
    summary: dict[str, float] = field(default_factory=dict)
    failures: dict[str, list[str]] = field(default_factory=dict)

    def ledger_row(self, dataset: str, fingerprint: str) -> dict[str, object]:
        return {
            "profile": self.profile,
            "metrics": self.summary,
            "failures": {name: len(ids) for name, ids in self.failures.items()},
            "pipeline": self.pipeline,
            "index": self.index,
            "chunks": self.chunks,
            "ingest_seconds": round(self.ingest_seconds, 2),
            "dataset": dataset,
            "dataset_fingerprint": fingerprint,
            "commit": _commit(),
            "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }


def index_key(settings: Settings) -> tuple[object, ...]:
    return tuple(getattr(settings, name) for name in INDEX_KEYS)


def run_benchmark(
    profiles: Sequence[Settings],
    corpus: Path,
    items: Sequence[GoldenItem],
    ttl_seconds: float = 3600,
    sandbox_root: Path = DEFAULT_ROOT,
    progress: Callable[[str], None] | None = None,
    on_run: Callable[[ProfileRun], None] | None = None,
) -> list[ProfileRun]:
    """Score every profile. `on_run` fires as each profile finishes, so callers can checkpoint."""
    groups: dict[tuple[object, ...], list[Settings]] = defaultdict(list)
    for settings in profiles:
        groups[index_key(settings)].append(settings)
    runs: list[ProfileRun] = []
    for members in groups.values():
        runs.extend(_run_group(members, corpus, items, ttl_seconds, sandbox_root, progress, on_run))
    return runs


def _run_group(
    members: Sequence[Settings],
    corpus: Path,
    items: Sequence[GoldenItem],
    ttl_seconds: float,
    sandbox_root: Path,
    progress: Callable[[str], None] | None,
    on_run: Callable[[ProfileRun], None] | None = None,
) -> list[ProfileRun]:
    holder: dict[str, ProductionRAG] = {}
    runs: list[ProfileRun] = []
    with sandbox(ttl_seconds, sandbox_root, on_close=lambda box: _drop(holder, box)) as box:
        writer = ProductionRAG(box.settings(members[0]))
        holder["rag"] = writer
        started = time.perf_counter()
        report = writer.ingest(corpus)
        ingest_seconds = time.perf_counter() - started
        if progress:
            progress(f"indexed {report.chunks_written} chunks with {report.chunker} in {ingest_seconds:.1f}s")
        for settings in members:
            rag = writer if settings is members[0] else ProductionRAG(box.settings(settings))
            run = ProfileRun(
                profile=settings.profile or "env",
                pipeline=rag.describe(),
                index={name: getattr(settings, name) for name in INDEX_KEYS},
                chunks=report.chunks_written,
                ingest_seconds=ingest_seconds,
                items=[score_item(rag, item) for item in items],
            )
            run.summary, run.failures = summarize(run.items)
            runs.append(run)
            if on_run:
                on_run(run)
            if progress:
                progress(f"{run.profile}: quality {run.summary.get('quality', 0):.3f}")
    return runs


def score_item(rag: ProductionRAG, item: GoldenItem) -> ItemResult:
    result = ItemResult(
        id=item.id,
        category=item.category,
        difficulty=item.difficulty,
        answerable=item.answerable,
    )
    filters = MetadataFilter(**item.filters) if item.filters else None  # type: ignore[arg-type]
    started = time.perf_counter()
    try:
        answer = rag.query(item.question, filters=filters)
    except Exception as exc:
        result.error = f"{type(exc).__name__}: {exc}"
        logger.warning("golden item %s failed: %s", item.id, result.error)
        return result
    result.latency_ms = (time.perf_counter() - started) * 1000
    result.answer = answer.answer
    result.refused = declines(answer.answer)
    result.retrieved = [_hit_record(chunk) for chunk in answer.chunks]
    result.cited_ids = [citation.chunk_id for citation in answer.citations]
    if item.answerable:
        result.retrieval = metrics.retrieval_scores(answer.chunks, item.evidence)
        by_id = {chunk.id: chunk for chunk in answer.chunks}
        cited = [by_id[cid] for cid in result.cited_ids if cid in by_id]
        if not result.refused:
            result.citations = metrics.citation_scores(cited, set(by_id), item.evidence)
            if len(cited) < len(result.cited_ids):
                result.citations["citation_validity"] = len(cited) / len(result.cited_ids)
            result.answer_f1 = metrics.token_f1(metrics.strip_citations(answer.answer), item.answer)
            result.faithfulness = metrics.lexical_faithfulness(answer.answer, [c.text for c in answer.chunks])
        pool = metrics.retrieval_scores(answer.candidate_pool, item.evidence)
        result.candidate_recall = pool.get("recall", 0.0)
    result.stage = attribute(result)
    return result


def attribute(result: ItemResult) -> str:
    """Name the first stage that lost this item, or `ok`.

    retrieval: no candidate held the evidence. rerank: a candidate held it
    but the top-k did not. refused: the evidence reached the generator and it
    declined. unsupported: it answered without citing the evidence.
    hallucinated: it answered a question the corpus cannot answer.
    """
    if result.error:
        return "error"
    if not result.answerable:
        return "ok" if result.refused else "hallucinated"
    if not result.retrieval.get("hit"):
        return "rerank" if result.candidate_recall else "retrieval"
    if result.refused:
        return "refused"
    if not result.citations.get("citation_recall"):
        return "unsupported"
    return "ok"


def summarize(items: Sequence[ItemResult]) -> tuple[dict[str, float], dict[str, list[str]]]:
    """Aggregate item results. Every item counts in every denominator.

    An item that raised counts as a miss (and, if unanswerable, as not
    refused), so a pipeline cannot raise its score by crashing on hard
    questions. Answer F1 and citation support/recall average over *all*
    answerable items with a refusal scoring 0, so refusing cannot raise them
    either; the `answered_*` variants show the same metrics over answered
    items only. Refusal accuracy is reported per unanswerable kind and is
    omitted when a slice holds no unanswerable item.
    """
    answerable = [item for item in items if item.answerable]
    unanswerable = [item for item in items if not item.answerable]
    answered = [item for item in answerable if not item.refused and item.error is None]
    summary: dict[str, float] = {}
    for name in ("hit", "recall", "precision", "mrr", "ndcg"):
        summary[f"{name}@k"] = _mean(item.retrieval.get(name, 0.0) for item in answerable)
    summary["candidate_recall"] = _mean(item.candidate_recall or 0.0 for item in answerable)
    for name in ("citation_support", "citation_recall"):
        summary[name] = _mean(item.citations.get(name, 0.0) for item in answerable)
        summary[f"answered_{name}"] = _mean(item.citations.get(name, 0.0) for item in answered)
    summary["citation_validity"] = _mean(item.citations.get("citation_validity", 0.0) for item in answered)
    summary["answer_f1"] = _mean(item.answer_f1 or 0.0 for item in answerable)
    summary["answered_f1"] = _mean(item.answer_f1 or 0.0 for item in answered)
    summary["faithfulness"] = _mean(item.faithfulness or 0.0 for item in answered)
    summary["false_refusal_rate"] = (len(answerable) - len(answered)) / len(answerable) if answerable else 0.0
    declined = [item for item in unanswerable if item.refused and item.error is None]
    if unanswerable:
        summary["refusal_accuracy"] = len(declined) / len(unanswerable)
    for kind in ("out-of-scope", "near-miss"):
        group = [item for item in unanswerable if item.category == kind]
        if group:
            summary[f"refusal_accuracy_{kind.replace('-', '_')}"] = sum(i.refused and i.error is None for i in group) / len(group)
    summary["error_rate"] = sum(item.error is not None for item in items) / len(items) if items else 0.0
    latencies = [item.latency_ms for item in items if item.error is None]
    summary["latency_p50_ms"] = metrics.percentile(latencies, 50)
    summary["latency_p95_ms"] = metrics.percentile(latencies, 95)
    parts = [summary["recall@k"], summary["mrr@k"], summary["citation_support"], summary["answer_f1"]]
    if "refusal_accuracy" in summary:
        parts.append(summary["refusal_accuracy"])
    summary["quality"] = _mean(parts)
    summary = {key: round(value, 4) for key, value in summary.items()}
    failures = {
        "retrieval_miss": [item.id for item in answerable if not item.retrieval.get("hit")],
        "false_refusal": [item.id for item in answerable if item.refused],
        "hallucinated_answer": [item.id for item in unanswerable if not item.refused],
        "unsupported_citation": [
            item.id for item in answered if item.citations and item.citations.get("citation_support", 0) < 1
        ],
        "error": [item.id for item in items if item.error],
    }
    for stage in ("retrieval", "rerank", "refused", "unsupported", "hallucinated"):
        failures[f"stage:{stage}"] = [item.id for item in items if item.stage == stage]
    return summary, failures


def run_details(run: ProfileRun) -> list[dict[str, object]]:
    return [asdict(item) for item in run.items]


def _hit_record(chunk: RetrievedChunk) -> dict[str, object]:
    return {
        "id": chunk.id,
        "source": chunk.metadata.get("source", ""),
        "section": chunk.metadata.get("section_path", ""),
        "score": round(chunk.score, 4),
        "rerank_score": None if chunk.rerank_score is None else round(chunk.rerank_score, 4),
    }


def _mean(values) -> float:
    data = list(values)
    return sum(data) / len(data) if data else 0.0


def _drop(holder: dict[str, ProductionRAG], box: Sandbox) -> None:
    rag = holder.get("rag")
    if rag is not None and rag.settings.resolved_vector_store() == "pgvector":
        rag.reset()


def _commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True, timeout=5
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def record_runs(ledger_path: Path, rows: Sequence[dict[str, object]]) -> list[dict[str, object]]:
    """Upsert rows by profile name, keeping every other profile's row."""
    import json

    existing: list[dict[str, object]] = []
    if ledger_path.exists():
        existing = json.loads(ledger_path.read_text(encoding="utf-8"))
    names = {row["profile"] for row in rows}
    merged = [row for row in existing if row.get("profile") not in names] + list(rows)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    return merged


HEADLINE = (
    ("quality", "Quality"),
    ("hit@k", "Hit@5"),
    ("recall@k", "Recall@5"),
    ("mrr@k", "MRR"),
    ("ndcg@k", "nDCG@5"),
    ("citation_support", "Cite support"),
    ("answer_f1", "Answer F1"),
    ("refusal_accuracy", "Refusal acc"),
    ("refusal_accuracy_near_miss", "Near-miss refusal"),
    ("false_refusal_rate", "False refusal"),
    ("error_rate", "Errors"),
    ("latency_p50_ms", "p50 ms"),
)


def render_markdown(ledger: Sequence[dict[str, object]]) -> str:
    """A results table, best quality first."""
    rows = sorted(ledger, key=lambda row: -_quality(row))
    header = "| Profile | Pipeline | Chunks | " + " | ".join(label for _, label in HEADLINE) + " |"
    divider = "|" + " --- |" * (3 + len(HEADLINE))
    lines = [header, divider]
    for row in rows:
        stats = row["metrics"]
        pipe = row["pipeline"]
        assert isinstance(stats, dict) and isinstance(pipe, dict)
        stages = f"{pipe.get('embedder')} · {pipe.get('chunker')} · {pipe.get('retriever')} · {pipe.get('reranker')} · {pipe.get('generator')}"
        values = " | ".join(_fmt(key, stats.get(key)) for key, _ in HEADLINE)
        lines.append(f"| `{row['profile']}` | {stages} | {row.get('chunks')} | {values} |")
    return "\n".join(lines) + "\n"


def _quality(row: dict[str, object]) -> float:
    stats = row.get("metrics")
    value = stats.get("quality", 0.0) if isinstance(stats, dict) else 0.0
    return float(value) if isinstance(value, (int, float)) else 0.0


def _fmt(key: str, value: object) -> str:
    if not isinstance(value, (int, float)):
        return "–"
    return f"{value:.0f}" if key.endswith("_ms") else f"{value:.3f}"
