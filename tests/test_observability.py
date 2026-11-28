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


def test_audit_record_marks_used_chunks_and_carries_timings():
    from contextly.domain import Citation, GenerationResult, RetrievedChunk
    from contextly.observability import build_record

    used = RetrievedChunk("a", "[S]\nbody a", {"source": "a.md", "chunk_index": 0}, 0.8, 0.9, {"dense": 0.8})
    unused = RetrievedChunk("b", "[S]\nbody b", {"source": "b.md", "chunk_index": 1}, 0.5, 0.4, {"bm25": 3.0})
    result = GenerationResult(
        question="q",
        answer="body a [a.md |  | 0].",
        chunks=[used, unused],
        filters={},
        generator="extractive",
        citations=[Citation.from_chunk(used)],
        pipeline={"prompt": "answer@v2#abc", "tokens": "120"},
        timings_ms={"retrieve": 3.0, "total": 9.0},
        candidates=20,
    )
    record = build_record(result, request_id="req-1")
    assert record["query_id"] == "req-1"
    assert [chunk["used_in_answer"] for chunk in record["chunks"]] == [True, False]
    assert record["chunks"][0]["similarity"] == 0.8
    assert record["chunks"][1]["similarity"] is None
    assert record["top_score"] == 0.9
    assert record["prompt"] == "answer@v2#abc"
    assert record["usage"] == {"tokens": "120"}
    assert record["timings_ms"]["total"] == 9.0
    assert record["refused"] is False
