"""ProductionRAG is the only object that runs ingest, query, and evaluate together."""

from dataclasses import replace
from pathlib import Path

from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.indexing.filters import MetadataFilter

HANDBOOK = """# Company Handbook

## Refund Policy

Customers may request a refund within 30 days of purchase. Refunds are issued to the original payment method.

## Remote Work

Employees may work remotely up to three days per week. Core hours are 10:00 to 16:00.
"""


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        gemini_api_key=None,
        embedding_provider="local-hash",
        chroma_path=tmp_path / "chroma",
        vector_store="chroma",
        collection_name="docs",
        chunk_size=800,
        chunk_overlap=120,
        top_k=3,
        candidate_k=10,
    )
    values.update(overrides)
    return Settings(**values)


def _write_corpus(root: Path) -> None:
    (root / "handbook.md").write_text(HANDBOOK, encoding="utf-8")


def test_section_ingest_answers_filters_and_refuses(tmp_path: Path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    _write_corpus(corpus)
    rag = ProductionRAG(_settings(tmp_path, chunker="section"))

    report = rag.ingest(corpus)
    assert report.chunker == "section"
    assert report.chunks_written >= 2
    assert report.embedding_provider == "local-hash"
    meta = rag.store.index_metadata()
    assert meta["ann_space"] == "cosine"
    assert meta["ann_m"] == 16
    assert meta["ann_construction_ef"] == 200
    assert meta["ann_search_ef"] == 100
    assert meta["embedding_provider"] == "local-hash"

    result = rag.query("How long do customers have to request a refund?")
    assert result.chunks
    assert "Refund Policy" in str(result.chunks[0].metadata["section_path"])
    assert "30 days" in result.answer
    assert "Core hours" not in result.answer
    assert result.generator == "extractive"
    assert result.citations
    assert result.citations[0].source.endswith("handbook.md")
    assert "Refund Policy" in result.citations[0].section_path
    assert "30 days" in result.citations[0].text
    assert result.citations[0].label in result.answer

    missing = rag.query("What is the office coffee brand?")
    assert missing.answer == "No. The indexed documents do not contain information about that."
    assert missing.citations == []

    filtered = rag.query(
        "How long do customers have to request a refund?",
        filters=MetadataFilter(section="remote work"),
    )
    assert filtered.chunks
    assert all("Refund Policy" not in str(chunk.metadata["section_path"]) for chunk in filtered.chunks)

    evaluation = rag.evaluate_result(
        result,
        ground_truth="Customers may request a refund within 30 days of purchase.",
        relevant_section="Refund Policy",
    )
    assert evaluation.retrieval_hit_rate == 1.0
    assert evaluation.faithfulness > 0

    again = rag.ingest(corpus)
    assert again.chunks_written == report.chunks_written


def test_fixed_chunker_ingest_query_and_metrics(tmp_path: Path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "handbook.md").write_text(
        "# Company Handbook\n\n"
        + ("## Refund Policy\n\nCustomers may request a refund within 30 days of purchase. " * 8)
        + "\n\n## Remote Work\n\nEmployees may work remotely up to three days per week.\n",
        encoding="utf-8",
    )
    rag = ProductionRAG(
        _settings(tmp_path, chunker="fixed", chunk_size=240, chunk_overlap=0)
    )
    report = rag.ingest(corpus)
    assert report.chunker == "fixed"
    assert report.chunks_written >= 2
    result = rag.query("How long do customers have to request a refund?")
    assert "30 days" in result.answer
    assert result.citations
    evaluation = rag.evaluate_result(
        result,
        ground_truth="Customers may request a refund within 30 days of purchase.",
        relevant_section="Refund Policy",
    )
    assert evaluation.retrieval_hit_rate == 1.0
    assert evaluation.faithfulness > 0
    assert evaluation.composite > 0


def test_reset_clears_later_queries(tmp_path: Path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    _write_corpus(corpus)
    settings = _settings(tmp_path, chunker="section")
    rag = ProductionRAG(settings)
    rag.ingest(corpus)
    assert rag.store.count() >= 1
    removed = rag.reset()
    assert removed == settings.chroma_path
    assert not settings.chroma_path.exists()
    assert rag.query("refund within 30 days").chunks == []
    fresh = ProductionRAG(settings)
    assert fresh.store.count() == 0
    assert fresh.query("refund within 30 days").chunks == []


def test_ingest_records_the_selected_chunker(tmp_path: Path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    _write_corpus(corpus)
    settings = _settings(tmp_path, chunker="agentic", agentic_propositions="sentences")
    rag = ProductionRAG(settings)
    report = rag.ingest(corpus)
    assert report.chunker == "agentic"
    hits = rag.store.search("refund within 30 days", candidate_k=10)
    assert hits
    assert all(item.metadata["chunker"] == "agentic" for item in hits)
    assert replace(settings, chunker="section").chunker == "section"
