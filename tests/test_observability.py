"""Query logging is opt-in and writes complete records when enabled."""

import json

from contextly.config import Settings
from contextly.domain import GenerationResult, RetrievedChunk
from contextly.observability import QueryObserver


def _result():
    chunk = RetrievedChunk(
        id="chunk-1",
        text="[Policy]\nRefunds are available within 30 days.",
        metadata={"source": "policy.md", "section_path": "Policy", "chunk_index": 0},
        score=0.9,
        rerank_score=0.8,
    )
    return GenerationResult(
        question="What is the refund window?",
        answer="30 days [policy.md | Policy | 0]",
        chunks=[chunk],
        filters={},
        generator="extractive",
        rewrites=["refund window"],
    )


def test_query_log_writes_jsonl_record_when_configured(tmp_path):
    path = tmp_path / "logs" / "queries.jsonl"
    QueryObserver(Settings(query_log_path=path)).record(_result())

    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["question"] == "What is the refund window?"
    assert record["chunks"][0]["text"].endswith("30 days.")
    assert record["chunks"][0]["citation"] == "policy.md | Policy | 0"
    assert record["query_id"]
    assert record["timestamp"]


def test_query_logging_is_disabled_by_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    QueryObserver(Settings()).record(_result())
    assert list(tmp_path.rglob("queries.jsonl")) == []
