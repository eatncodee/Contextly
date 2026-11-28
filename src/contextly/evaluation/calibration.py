"""Choose an abstention threshold from recorded benchmark runs.

A run's per-item details already hold each retrieved chunk's rerank score,
so every threshold can be replayed offline: an item is refused at threshold
`t` if the pipeline refused it or its best score is below `t`. The chosen
threshold maximizes balanced accuracy between refusing unanswerable items
and answering answerable ones.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class OperatingPoint:
    threshold: float
    refusal_accuracy: float
    false_refusal_rate: float
    balanced_accuracy: float
    answered_with_evidence: float


def best_score(item: Mapping[str, object]) -> float:
    retrieved = item.get("retrieved") or []
    scores: list[float] = []
    for hit in retrieved if isinstance(retrieved, list) else []:
        value = hit.get("rerank_score") if hit.get("rerank_score") is not None else hit.get("score")
        if isinstance(value, (int, float)):
            scores.append(float(value))
    return max(scores, default=0.0)


def _hit(item: Mapping[str, object]) -> bool:
    retrieval = item.get("retrieval")
    return isinstance(retrieval, dict) and bool(retrieval.get("hit"))


def operating_point(items: Sequence[Mapping[str, object]], threshold: float) -> OperatingPoint:
    answerable = [item for item in items if item.get("answerable") and not item.get("error")]
    unanswerable = [item for item in items if not item.get("answerable") and not item.get("error")]

    def refused(item: Mapping[str, object]) -> bool:
        return bool(item.get("refused")) or best_score(item) < threshold

    refusal_accuracy = sum(refused(item) for item in unanswerable) / len(unanswerable) if unanswerable else 0.0
    false_refusal = sum(refused(item) for item in answerable) / len(answerable) if answerable else 0.0
    answered = [item for item in answerable if not refused(item)]
    with_evidence = sum(_hit(item) for item in answered) / len(answered) if answered else 0.0
    return OperatingPoint(
        threshold=round(threshold, 4),
        refusal_accuracy=round(refusal_accuracy, 4),
        false_refusal_rate=round(false_refusal, 4),
        balanced_accuracy=round((refusal_accuracy + 1 - false_refusal) / 2, 4),
        answered_with_evidence=round(with_evidence, 4),
    )


def sweep(items: Sequence[Mapping[str, object]], steps: int = 40) -> list[OperatingPoint]:
    scores = sorted({best_score(item) for item in items})
    if not scores:
        return []
    low, high = scores[0], scores[-1]
    grid = [low + (high - low) * index / steps for index in range(steps + 1)]
    return [operating_point(items, threshold) for threshold in [0.0, *grid]]


def choose(points: Sequence[OperatingPoint]) -> OperatingPoint:
    """Highest balanced accuracy; ties go to the lower threshold, which refuses less."""
    return max(points, key=lambda point: (point.balanced_accuracy, -point.threshold))
