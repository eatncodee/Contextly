"""HTTP routes call ProductionRAG. They do not chunk or search on their own."""

from pathlib import Path

from fastapi.testclient import TestClient

from contextly.config import Settings
from contextly.domain import EvalReport
from contextly.interfaces.api import create_app
from support import finish


def test_http_ingest_query_refusal_and_library(tmp_path: Path):
    app = create_app(
        Settings(
            gemini_api_key=None,
            embedding_provider="local-hash",
            chroma_path=tmp_path / "chroma",
            upload_dir=tmp_path / "uploads",
            vector_store="chroma",
            chunker="section",
            collection_name="docs",
            top_k=3,
            candidate_k=10,
        )
    )
    client = TestClient(app)
    body = (
        b"# Company Handbook\n\n## Refund Policy\n\n"
        b"Customers may request a refund within 30 days of purchase.\n"
    )
    uploaded = client.post(
        "/ingest",
        files={"file": ("handbook.md", body, "text/markdown")},
    )
    assert uploaded.json()["status"] == "queued"
    assert uploaded.headers["location"] == uploaded.json()["status_url"]
    assert finish(client, uploaded)["chunks_written"] >= 1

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
    assert health.json()["vector_store"] == "chroma"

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


def test_http_evaluate_forwards_selected_evaluator(tmp_path: Path, monkeypatch):
    app = create_app(
        Settings(
            embedding_provider="local-hash",
            chroma_path=tmp_path / "chroma",
            upload_dir=tmp_path / "uploads",
            vector_store="chroma",
        )
    )
    rag = app.state.rag
    selected = []

    class FakeEvaluator:
        def evaluate(self, sample):
            selected.append(sample.question)
            return EvalReport(0.8, 0.7, 0.6, 0.5, None, 0.65)

    monkeypatch.setattr(rag, "_evaluator", lambda name: FakeEvaluator() if name == "ragas" else None)
    response = TestClient(app).post(
        "/evaluate",
        json={"question": "q", "ground_truth": "g", "evaluator": "ragas"},
    )

    assert response.status_code == 200
    assert response.json()["faithfulness"] == 0.8
    assert selected == ["q"]
