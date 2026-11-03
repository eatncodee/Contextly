"""The hybrid reranker breaks semantic ties with the chunk text and section title."""

from contextly.domain import RetrievedChunk
from contextly.generation.reranker import HybridReranker


def test_lexical_match_wins_when_semantic_scores_tie():
    hits = [
        RetrievedChunk(
            id="remote",
            text="[Remote Work]\nEmployees may work remotely three days a week.",
            metadata={"section_title": "Remote Work"},
            score=0.5,
        ),
        RetrievedChunk(
            id="refund",
            text="[Refund Policy]\nCustomers may request a refund within 30 days.",
            metadata={"section_title": "Refund Policy"},
            score=0.5,
        ),
    ]
    ranked = HybridReranker().rerank("refund within 30 days", hits, top_k=2)
    assert ranked[0].id == "refund"
    if len(ranked) > 1:
        assert ranked[0].rerank_score > ranked[1].rerank_score
