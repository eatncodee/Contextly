"""Decide, before generation, whether the retrieved context can answer at all.

The refusal sentence is cheaper and safer than a guess. A threshold on the
best rerank score turns "say no when the docs do not have it" into a tunable
operating point: raise it and fewer unanswerable questions slip through, at
the cost of refusing some answerable ones. `contextly calibrate` sweeps the
threshold on the golden set so the trade-off is chosen from data.
"""

from __future__ import annotations

from typing import Protocol

from contextly.config import Settings
from contextly.domain import RetrievedChunk
from contextly.registry import Registry


class AbstentionPolicy(Protocol):
    name: str

    def should_abstain(self, question: str, chunks: list[RetrievedChunk]) -> bool: ...


class NeverAbstain:
    name = "none"

    def should_abstain(self, question: str, chunks: list[RetrievedChunk]) -> bool:
        return not chunks


class ScoreThreshold:
    """Abstain when the best chunk's rerank score is below `threshold`.

    The score scale depends on the reranker (cross-encoder probability,
    hybrid blend, or the retriever score for `none`), so the threshold
    belongs in the same profile as the reranker.
    """

    name = "threshold"

    def __init__(self, threshold: float) -> None:
        self.threshold = threshold

    def should_abstain(self, question: str, chunks: list[RetrievedChunk]) -> bool:
        return not chunks or top_score(chunks) < self.threshold


def top_score(chunks: list[RetrievedChunk]) -> float:
    return max((chunk.rerank_score if chunk.rerank_score is not None else chunk.score) for chunk in chunks)


ABSTENTION: Registry[AbstentionPolicy] = Registry("abstention policy")
ABSTENTION.register("none", lambda settings: NeverAbstain())
ABSTENTION.register("threshold", lambda settings: ScoreThreshold(settings.abstain_threshold))


def build_abstention(settings: Settings) -> AbstentionPolicy:
    return ABSTENTION.build(settings.abstention, settings)
