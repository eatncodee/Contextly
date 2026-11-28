"""RAGAS adapter tests use a fake backend so evaluation stays offline."""

import sys
from types import ModuleType, SimpleNamespace
from typing import ClassVar

import pytest

from contextly.domain import EvalSample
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

    def evaluate(dataset, metrics, show_progress):
        captured.update(dataset=dataset, metrics=metrics, show_progress=show_progress)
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

    sample = EvalSample(
        question="q",
        answer="a",
        contexts=["context"],
        ground_truth="expected",
        relevant_chunk_ids=["chunk-1"],
        retrieved_chunk_ids=["chunk-1"],
    )
    report = RagasEvaluator(embedder=None).evaluate(sample)

    assert captured["row"]["ground_truth"] == ["expected"]
    assert len(captured["metrics"]) == 4
    assert captured["show_progress"] is False
    assert report.faithfulness == 0.9
    assert report.context_recall == 0.6
    assert report.retrieval_hit_rate == 1.0


def test_ragas_evaluator_requires_ground_truth():
    with pytest.raises(ValueError, match="ground_truth"):
        RagasEvaluator(embedder=None).evaluate(
            EvalSample(question="q", answer="a", contexts=["context"])
        )
