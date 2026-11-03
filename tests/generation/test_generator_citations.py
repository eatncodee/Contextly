"""Gemini citation completion maps generated output to returned chunks."""

from contextly.domain import RetrievedChunk
from contextly.generation.generator import _ensure_citations


def test_missing_citation_is_added_and_chunk_is_reported_as_used():
    chunk = RetrievedChunk(
        id="chunk-1",
        text="Refunds are available within 30 days.",
        metadata={"source": "policy.md", "section_path": "Refunds", "chunk_index": 2},
        score=0.9,
    )

    answer = _ensure_citations("Refunds are available within 30 days.", [chunk])

    assert answer.text == "Refunds are available within 30 days [policy.md | Refunds | 2]."
    assert answer.used_ids == ["chunk-1"]


def test_existing_valid_citation_is_preserved():
    chunk = RetrievedChunk(
        id="chunk-1",
        text="Refunds are available within 30 days.",
        metadata={"source": "policy.md", "section_path": "Refunds", "chunk_index": 2},
        score=0.9,
    )
    text = "Refunds are available within 30 days [policy.md | Refunds | 2]."

    answer = _ensure_citations(text, [chunk])

    assert answer.text == text
    assert answer.used_ids == ["chunk-1"]
