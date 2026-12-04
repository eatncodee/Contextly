"""RAGAS adapter tests use a fake backend so evaluation stays offline."""

import sys
from types import ModuleType, SimpleNamespace
from typing import ClassVar

import pytest

from contextly.config import Settings
from contextly.domain import EvalSample
from contextly.evaluation import evaluator as evaluator_module
from contextly.evaluation.evaluator import RagasEvaluator


def test_ragas_evaluator_maps_metrics_and_retrieval_hit_rate(monkeypatch):
    captured = {}

    class Dataset:
        @staticmethod
        def from_dict(row):
            captured["row"] = row
            return row

    class Row:
        def to_dict(self):
            return {
                "faithfulness": 0.9,
                "answer_relevancy": 0.8,
                "context_precision": 0.7,
                "context_recall": 0.6,
            }

    class Frame:
        iloc: ClassVar = [Row()]

    class Result:
        @staticmethod
        def to_pandas():
            return Frame()

    def evaluate(dataset, metrics, llm, embeddings, show_progress):
        captured.update(dataset=dataset, metrics=metrics, llm=llm, embeddings=embeddings, show_progress=show_progress)
        return Result()

    ragas = ModuleType("ragas")
    ragas.evaluate = evaluate
    metrics = ModuleType("ragas.metrics")
    metrics.faithfulness = object()
    metrics.answer_relevancy = object()
    metrics.context_precision = object()
    metrics.context_recall = object()
    monkeypatch.setitem(sys.modules, "datasets", SimpleNamespace(Dataset=Dataset))
    monkeypatch.setitem(sys.modules, "ragas", ragas)
    monkeypatch.setitem(sys.modules, "ragas.metrics", metrics)
    monkeypatch.setattr(evaluator_module, "_ragas_models", lambda settings, embedder: ("judge", "embeddings"))

    sample = EvalSample(
        question="q",
        answer="a",
        contexts=["context"],
        ground_truth="expected",
        relevant_chunk_ids=["chunk-1"],
        retrieved_chunk_ids=["chunk-1"],
    )
    report = RagasEvaluator(embedder=None, settings=Settings(gemini_api_key="test-key")).evaluate(sample)

    assert captured["row"]["ground_truth"] == ["expected"]
    assert len(captured["metrics"]) == 4
    assert captured["show_progress"] is False
    assert (captured["llm"], captured["embeddings"]) == ("judge", "embeddings")
    assert report.faithfulness == 0.9
    assert report.context_recall == 0.6
    assert report.retrieval_hit_rate == 1.0


def test_ragas_evaluator_requires_ground_truth():
    with pytest.raises(ValueError, match="ground_truth"):
        RagasEvaluator(embedder=None).evaluate(
            EvalSample(question="q", answer="a", contexts=["context"])
        )


def test_ragas_evaluator_refuses_to_fall_back_to_openai_without_a_gemini_key(monkeypatch):
    monkeypatch.setitem(sys.modules, "datasets", SimpleNamespace(Dataset=object))
    ragas = ModuleType("ragas")
    ragas.evaluate = lambda *args, **kwargs: None
    metrics = ModuleType("ragas.metrics")
    for name in ("faithfulness", "answer_relevancy", "context_precision", "context_recall"):
        setattr(metrics, name, object())
    monkeypatch.setitem(sys.modules, "ragas", ragas)
    monkeypatch.setitem(sys.modules, "ragas.metrics", metrics)
    sample = EvalSample(question="q", answer="a", contexts=["c"], ground_truth="g")
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        RagasEvaluator(embedder=None, settings=Settings(gemini_api_key=None)).evaluate(sample)


def test_a_metric_ragas_failed_to_compute_is_an_error_not_a_perfect_score():
    with pytest.raises(ValueError, match="failed"):
        evaluator_module._score({"faithfulness": float("nan")}, "faithfulness")
