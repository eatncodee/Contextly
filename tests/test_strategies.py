from dataclasses import replace
from pathlib import Path

import pytest

from multiagent_ai.config import Settings
from multiagent_ai.generation.pipeline import expand_parents
from multiagent_ai.generation.rewrite import HeuristicRewriter, build_rewriter
from multiagent_ai.indexing.embeddings import HashEmbedder
from multiagent_ai.ingestion.strategies import (
    BUILTIN_CHUNKERS,
    AgenticChunker,
    FixedOverlapChunker,
    FixedSizeChunker,
    ParentChildChunker,
    RecursiveChunker,
    SectionAwareChunker,
    SemanticChunker,
    WindowChunker,
    _BUILDERS,
    build_chunker,
    parse_facts,
    register_chunker,
)
from multiagent_ai.models import LoadedDocument, Page, RetrievedChunk
from multiagent_ai.rag import ProductionRAG
from multiagent_ai.textutil import sentences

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


def test_heuristic_rewrite_keeps_the_original_question():
    rewritten = HeuristicRewriter().rewrite("How long do customers have to request a refund?")
    assert rewritten[0] == "How long do customers have to request a refund?"
    assert "long customers request refund" in rewritten


def test_gemini_rewrite_requires_a_key():
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        build_rewriter(Settings(query_rewrite="gemini", gemini_api_key=None))


def test_parent_expansion_keeps_one_copy_of_the_parent():
    metadata = {
        "parent_id": "p",
        "parent_text": "short and the rest of the parent.",
        "section_path": "Doc",
        "chunk_index": 0,
        "source": "a.md",
    }
    first = RetrievedChunk(id="1", text="[Doc]\nshort", metadata=metadata, score=1.0)
    second = RetrievedChunk(
        id="2",
        text="[Doc]\nother",
        metadata={**metadata, "chunk_index": 1},
        score=0.5,
    )
    expanded = expand_parents([first, second])
    assert len(expanded) == 1
    assert "rest of the parent" in expanded[0].text


def test_bench_corpus_is_longer_than_one_fixed_window():
    from multiagent_ai.ingestion.loaders import load_document

    document = load_document(
        Path("examples/chunker_bench/manual.md"),
        source="manual.md",
    )
    chunks = FixedSizeChunker(800).chunk(document)
    assert len(chunks) > 1
    assert any(chunk.metadata["spans_sections"] is True for chunk in chunks)


def test_compare_scores_only_the_named_chunker(tmp_path):
    from multiagent_ai.evaluation.compare import evaluate_chunker, record_chunker_result

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "handbook.md").write_text(HANDBOOK, encoding="utf-8")
    samples = [
        {
            "question": "How long do customers have to request a refund?",
            "ground_truth": "Customers may request a refund within 30 days of purchase.",
            "relevant_section": "Refund Policy",
        }
    ]
    settings = Settings(
        gemini_api_key=None,
        embedding_provider="local-hash",
        chroma_path=tmp_path / "unused",
        chunker="section",
        query_rewrite="off",
    )
    row = evaluate_chunker(corpus, samples, settings, "fixed")
    assert row["chunker"] == "fixed"
    assert row["composite"] is not None
    ledger = tmp_path / "chunker_results.json"
    recorded = record_chunker_result(ledger, row)
    assert recorded[0]["composite_delta"] == 0.0
    again = dict(row)
    again["composite"] = 0.5
    replaced = record_chunker_result(ledger, again)
    assert len(replaced) == 1
    assert replaced[0]["composite"] == 0.5


def test_selecting_a_chunker_is_what_ingest_uses(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "handbook.md").write_text(HANDBOOK, encoding="utf-8")
    settings = Settings(
        gemini_api_key=None,
        embedding_provider="local-hash",
        chroma_path=tmp_path / "chroma",
        chunker="agentic",
        agentic_propositions="sentences",
    )
    rag = ProductionRAG(settings)
    report = rag.ingest(corpus)
    assert report.chunker == "agentic"
    stored = rag.store.collection.get(include=["metadatas"])
    assert stored["metadatas"]
    assert all(item["chunker"] == "agentic" for item in stored["metadatas"])
    assert replace(settings, chunker="section").chunker == "section"
