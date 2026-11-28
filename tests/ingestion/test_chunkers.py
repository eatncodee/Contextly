"""Each selectable chunker fills the same chunk record, including section fields."""

from pathlib import Path

import pytest

from contextly.config import Settings
from contextly.domain import LoadedDocument, Page
from contextly.indexing.embeddings import HashEmbedder
from contextly.ingestion.loaders import load_document
from contextly.ingestion.strategies import (
    _BUILDERS,
    BUILTIN_CHUNKERS,
    AgenticChunker,
    FixedOverlapChunker,
    FixedSizeChunker,
    ParentChildChunker,
    RecursiveChunker,
    SectionAwareChunker,
    SemanticChunker,
    WindowChunker,
    build_chunker,
    parse_facts,
    register_chunker,
)
from contextly.text import sentences

HANDBOOK = """# Company Handbook

## Refund Policy

Customers may request a refund within 30 days of purchase. Refunds are issued to the original payment method.

## Remote Work

Employees may work remotely up to three days per week. Core hours are 10:00 to 16:00.
"""


def _doc(text: str) -> LoadedDocument:
    return LoadedDocument(
        source="handbook.md",
        doc_id="doc123",
        file_type="md",
        pages=[Page(number=1, text=text)],
    )


def test_fixed_windows_do_not_overlap():
    chunks = FixedSizeChunker(10).chunk(_doc("abcdefghijklmnopqrstuvwxyz"))
    assert [chunk.body for chunk in chunks] == ["abcdefghij", "klmnopqrst", "uvwxyz"]
    assert all(chunk.metadata["chunker"] == "fixed" for chunk in chunks)
    assert chunks[0].metadata["spans_sections"] is False


def test_fixed_overlap_repeats_the_tail():
    chunks = FixedOverlapChunker(10, 4).chunk(_doc("abcdefghijklmnopqrstuvwxyz"))
    assert chunks[0].body == "abcdefghij"
    assert chunks[1].body.startswith("ghij")


def test_fixed_can_cross_sections_and_section_cannot():
    refund = "Refunds within 30 days. " * 5
    remote = "Remote three days a week. " * 5
    text = f"# Refund Policy\n\n{refund}\n\n# Remote Work\n\n{remote}\n"
    fixed = FixedSizeChunker(180).chunk(_doc(text))
    crossed = [chunk for chunk in fixed if chunk.metadata["spans_sections"] is True]
    assert crossed
    assert "Refunds" in crossed[0].body and "Remote" in crossed[0].body
    assert "refund policy" in crossed[0].metadata["section_titles"]
    assert "remote work" in crossed[0].metadata["section_titles"]
    section = SectionAwareChunker(180, 20).chunk(_doc(text))
    assert section
    assert all(chunk.metadata["spans_sections"] is False for chunk in section)
    assert all("Refunds" not in chunk.body or "Remote" not in chunk.body for chunk in section)


def test_recursive_keeps_short_paragraphs_intact():
    text = (
        "Alpha paragraph stays whole.\n\n"
        "Beta paragraph stays whole.\n\n"
        + ("gamma " * 40)
    )
    chunks = RecursiveChunker(30, 0).chunk(_doc(text))
    bodies = [chunk.body for chunk in chunks]
    assert "Alpha paragraph stays whole." in bodies
    assert "Beta paragraph stays whole." in bodies
    assert all("Alpha" not in body or "Beta" not in body for body in bodies)


def test_semantic_splits_a_topic_change():
    refund = "Customers request a refund within thirty days of purchase. "
    remote = "Employees work remotely three days each week from home. "
    chunks = SemanticChunker(HashEmbedder(), chunk_size=500, chunk_overlap=0, percentile=50).chunk(
        _doc(refund * 6 + remote * 6)
    )
    refund_chunks = [chunk for chunk in chunks if "refund" in chunk.body]
    assert refund_chunks
    assert all("remotely" not in chunk.body for chunk in refund_chunks)
    assert any("remotely" in chunk.body for chunk in chunks)


def test_parent_child_indexes_the_child_and_keeps_the_parent():
    text = "Refunds within 30 days of purchase. " * 30
    chunks = ParentChildChunker(parent_size=200, child_size=80, child_overlap=0).chunk(_doc(text))
    assert len({chunk.metadata["parent_id"] for chunk in chunks}) >= 2
    assert all(len(chunk.body) <= 80 for chunk in chunks)
    assert all(chunk.body in str(chunk.metadata["parent_text"]) for chunk in chunks)


def test_agentic_uses_the_extractor_and_records_the_source():
    def extract(_text: str) -> list[str]:
        return [
            "Customers may request a refund within 30 days.",
            "Employees may work remotely up to three days per week.",
        ]

    chunks = AgenticChunker(extract, proposition_source="test", window_size=5000).chunk(_doc(HANDBOOK))
    assert [chunk.body for chunk in chunks] == extract("")
    assert chunks[0].metadata["proposition_source"] == "test"
    assert "three days" not in chunks[0].body


def test_agentic_sentences_keep_one_fact_per_chunk():
    chunks = AgenticChunker(sentences, proposition_source="sentences", window_size=5000).chunk(
        _doc(HANDBOOK)
    )
    assert any("30 days" in chunk.body and "three days" not in chunk.body for chunk in chunks)


def test_parse_facts_reads_a_json_object():
    assert parse_facts('note {"facts": ["a", " b "]}') == ["a", "b"]
    assert parse_facts("no json here") == []


def test_unknown_chunker_is_rejected():
    with pytest.raises(ValueError, match="unknown chunker"):
        build_chunker("missing", Settings(), HashEmbedder())


def test_a_new_chunker_registers_without_editing_build():
    register_chunker("whole-window", lambda settings, embedder: WindowChunker("whole-window", 50, 0))
    try:
        chunker = build_chunker("whole-window", Settings(), HashEmbedder())
        assert chunker.name == "whole-window"
        assert "whole-window" not in BUILTIN_CHUNKERS
    finally:
        _BUILDERS.pop("whole-window", None)


def test_bench_corpus_is_longer_than_one_fixed_window():
    document = load_document(Path("examples/chunker_bench/manual.md"), source="manual.md")
    chunks = FixedSizeChunker(800).chunk(document)
    assert len(chunks) > 1
    assert any(chunk.metadata["spans_sections"] is True for chunk in chunks)
