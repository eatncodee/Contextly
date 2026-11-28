"""Grow the golden set from production traffic.

`mine` reads the query audit log (one JSON record per query, see
`observability.build_record`) and keeps the queries worth a human look:
refusals, low-confidence answers, answers that cited nothing, and answers
the citation guard had to retry or replace. Repeats are merged so the queue
is ordered by how often real users hit the gap. Each entry carries the top
retrieved passage as suggested evidence.

A reviewer marks an entry `answerable` (with an answer and an exact evidence
quote) or `unanswerable`, and `promote` turns those into golden items. The
golden-set validator then proves the quotes before they count.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

from contextly.text import sentences, tokenize

REVIEWED = {"answerable", "unanswerable"}
DECIDED = REVIEWED | {"rejected"}
REVIEWER_FIELDS = ("gold_answer", "evidence", "category", "difficulty", "notes")


@dataclass
class ReviewItem:
    id: str
    question: str
    reasons: list[str]
    tenant: str = "public"
    seen: int = 1
    last_seen: str = ""
    top_score: float = 0.0
    system_answer: str = ""
    suggested_evidence: list[dict[str, str]] = field(default_factory=list)
    status: str = "needs_review"


def reasons_for(record: Mapping[str, object], low_score: float) -> list[str]:
    reasons: list[str] = []
    pipeline = record.get("pipeline") if isinstance(record.get("pipeline"), dict) else {}
    guard = str(pipeline.get("guard", "")) if isinstance(pipeline, dict) else ""
    chunks = _list(record.get("chunks"))
    top = record.get("top_score")
    if record.get("refused"):
        reasons.append("refused")
    elif isinstance(top, (int, float)) and top < low_score:
        reasons.append("low_confidence")
    if not record.get("refused") and chunks and not any(
        isinstance(chunk, dict) and chunk.get("used_in_answer") for chunk in chunks
    ):
        reasons.append("uncited_answer")
    if guard in {"retried", "fallback"} or guard.startswith("degraded"):
        reasons.append(f"guard:{guard}")
    return reasons


def mine(records: Iterable[Mapping[str, object]], low_score: float = 0.3) -> list[ReviewItem]:
    queue: dict[str, ReviewItem] = {}
    for record in records:
        question = str(record.get("question") or "").strip()
        reasons = reasons_for(record, low_score)
        if not question or not reasons:
            continue
        filters = record.get("filters") if isinstance(record.get("filters"), dict) else {}
        tenant = str(filters.get("tenant", "public")) if isinstance(filters, dict) else "public"
        key = _key(question, tenant)
        item = queue.get(key)
        if item is None:
            item = ReviewItem(id=f"R-{key[:10]}", question=question, reasons=[], tenant=tenant)
            queue[key] = item
        else:
            item.seen += 1
        item.reasons = sorted(set(item.reasons) | set(reasons))
        item.last_seen = max(item.last_seen, str(record.get("timestamp") or ""))
        item.top_score = float(record.get("top_score") or 0.0)  # type: ignore[arg-type]
        item.system_answer = str(record.get("answer") or "")
        item.suggested_evidence = _suggest(record)
    return sorted(queue.values(), key=lambda item: (-item.seen, item.top_score))


def read_log(path: Path) -> list[dict]:
    records: list[dict] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                records.append(row)
    return records


def write_queue(path: Path, items: list[ReviewItem], existing: Path | None = None) -> int:
    """Write the queue, keeping any row a reviewer has touched (a decision or any reviewer field)."""
    kept: dict[str, dict] = {}
    if existing is not None and existing.exists():
        for row in read_log(existing):
            if row.get("status") in DECIDED or any(row.get(name) for name in REVIEWER_FIELDS):
                kept[str(row.get("id"))] = row
    rows = [kept.get(item.id, asdict(item)) for item in items]
    rows += [row for key, row in kept.items() if key not in {item.id for item in items}]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return len(rows)


def promote(
    rows: Iterable[Mapping[str, object]], existing_ids: set[str], tenants: frozenset[str] = frozenset({"public"})
) -> list[dict]:
    """Golden items from reviewed queue rows.

    Skips unreviewed and rejected rows, ids already in the set, and rows from
    tenants outside `tenants`: a private tenant's question must not land in
    the shared, checked-in golden set unless the operator allows it.
    """
    items: list[dict] = []
    for row in rows:
        status = row.get("status")
        golden_id = f"P-{str(row.get('id', '')).removeprefix('R-')}"
        if status not in REVIEWED or golden_id in existing_ids:
            continue
        if str(row.get("tenant", "public")) not in tenants:
            continue
        item: dict[str, object] = {
            "id": golden_id,
            "question": row["question"],
            "answerable": status == "answerable",
            "category": str(row.get("category") or ("production" if status == "answerable" else "near-miss")),
            "difficulty": str(row.get("difficulty") or "medium"),
            "origin": "production-log",
        }
        if status == "answerable":
            item["answer"] = row.get("gold_answer") or ""
            item["evidence"] = row.get("evidence") or []
        items.append(item)
    return items


def _suggest(record: Mapping[str, object]) -> list[dict[str, str]]:
    for chunk in _list(record.get("chunks")):
        if not isinstance(chunk, dict):
            continue
        text = str(chunk.get("text") or "")
        body = text.split("]\n", 1)[1] if text.startswith("[") and "]\n" in text[:300] else text
        first = next((s for s in sentences(body) if len(s) >= 40), "")
        if first:
            return [{"source": str(chunk.get("source") or ""), "quote": first[:250]}]
    return []


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _key(question: str, tenant: str) -> str:
    """Same tenant and same words in the same order: case and punctuation do not matter, word order does."""
    normalized = " ".join(tokenize(question)) or question.strip().lower()
    return hashlib.sha256(f"{tenant}\x00{normalized}".encode()).hexdigest()
