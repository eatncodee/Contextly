from pathlib import Path

from docx import Document
from fastapi.testclient import TestClient

from multiagent_ai.api import create_app
from multiagent_ai.config import Settings
from multiagent_ai.indexing.embeddings import HashEmbedder
from multiagent_ai.indexing.filters import MetadataFilter
from multiagent_ai.indexing.store import IndexMismatch, VectorStore
from multiagent_ai.rag import ProductionRAG


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        gemini_api_key=None,
        embedding_provider="local-hash",
        chroma_path=tmp_path / "chroma",
        collection_name="docs",
        chunk_size=800,
        chunk_overlap=120,
        top_k=3,
        candidate_k=10,
    )


def _write_corpus(root: Path) -> None:
    handbook = root / "handbook.md"
    handbook.write_text(
        """# Company Handbook

## Refund Policy

Customers may request a refund within 30 days of purchase. Refunds are issued to the original payment method.

## Remote Work

Employees may work remotely up to three days per week. Core hours are 10:00 to 16:00.
""",
        encoding="utf-8",
    )


def test_ingest_search_filter_and_eval(tmp_path: Path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    _write_corpus(corpus)
    rag = ProductionRAG(_settings(tmp_path))

    report = rag.ingest(corpus)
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


def test_reset_deletes_the_local_index(tmp_path: Path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    _write_corpus(corpus)
    settings = _settings(tmp_path)
    rag = ProductionRAG(settings)
    rag.ingest(corpus)
    assert rag.store.count() >= 1
    removed = rag.reset()
    assert removed == settings.chroma_path
    assert not settings.chroma_path.exists()
    fresh = ProductionRAG(settings)
    assert fresh.store.count() == 0
    assert fresh.query("refund within 30 days").chunks == []


def test_docx_loader_and_index_mismatch(tmp_path: Path):
    path = tmp_path / "notes.docx"
    document = Document()
    document.add_heading("Refund Policy", level=1)
    document.add_paragraph("Customers may request a refund within 30 days.")
    document.save(path)

    rag = ProductionRAG(_settings(tmp_path))
    report = rag.ingest(path)
    assert report.chunks_written >= 1
    result = rag.query("refund within 30 days")
    assert "30 days" in result.chunks[0].text

    other = Settings(
        gemini_api_key=None,
        embedding_provider="local-hash",
        chroma_path=tmp_path / "chroma",
        collection_name="docs",
    )
    store = VectorStore(other, HashEmbedder())
    assert store.count() >= 1

    class WideEmbedder(HashEmbedder):
        dim = 32

    try:
        VectorStore(other, WideEmbedder())
        raised = False
    except IndexMismatch:
        raised = True
    assert raised


def test_http_ingest_and_query(tmp_path: Path):
    app = create_app(_settings(tmp_path))
    client = TestClient(app)
    body = (
        b"# Company Handbook\n\n## Refund Policy\n\n"
        b"Customers may request a refund within 30 days of purchase.\n"
    )
    uploaded = client.post(
        "/ingest",
        files={"file": ("handbook.md", body, "text/markdown")},
    )
    assert uploaded.status_code == 200
    assert uploaded.json()["chunks_written"] >= 1

    answer = client.post("/query", json={"question": "refund window", "section": "Refund Policy"})
    assert answer.status_code == 200
    payload = answer.json()
    assert "30 days" in payload["answer"]
    assert payload["chunks"][0]["metadata"]["source"] == "handbook.md"
    assert payload["citations"]
    assert payload["citations"][0]["source"] == "handbook.md"
    assert "30 days" in payload["citations"][0]["text"]

    unknown = client.post("/query", json={"question": "What is the office coffee brand?"})
    assert unknown.status_code == 200
    refused = unknown.json()
    assert refused["answer"].startswith("No.")
    assert refused["citations"] == []

    health = client.get("/health")
    assert health.json()["embedding_provider"] == "local-hash"

    missing = client.post(
        "/ingest",
        files={"file": ("notes.csv", b"a,b", "text/csv")},
    )
    assert missing.status_code == 400

    page = client.get("/")
    assert page.status_code == 200
    assert "Add docs" in page.text

    listed = client.get("/documents")
    assert listed.status_code == 200
    sources = [row["source"] for row in listed.json()["documents"]]
    assert "handbook.md" in sources
