"""The heuristic scorer needs no API key. The judge must return JSON or raise."""

import pytest

from contextly.evaluation.evaluator import HeuristicEvaluator, LLMJudgeEvaluator
from contextly.indexing.embeddings import HashEmbedder
from contextly.domain import EvalSample


CONTEXT = [
    "[Refund Policy]\nCustomers may request a refund within 30 days of purchase."
]


def test_faithful_answer_scores_higher_than_an_unsupported_one():
    evaluator = HeuristicEvaluator(HashEmbedder())
    faithful = evaluator.evaluate(
        EvalSample(
            question="How long do customers have to request a refund?",
            answer="Customers may request a refund within 30 days of purchase.",
            contexts=CONTEXT,
            ground_truth="Customers may request a refund within 30 days of purchase.",
            relevant_section="Refund Policy",
            retrieved_sections=["Company Handbook > Refund Policy"],
        )
    )
    invented = evaluator.evaluate(
        EvalSample(
            question="How long do customers have to request a refund?",
            answer="The warranty lasts for a decade and includes a free replacement vehicle.",
            contexts=CONTEXT,
            ground_truth="Customers may request a refund within 30 days of purchase.",
            relevant_section="Refund Policy",
            retrieved_sections=["Company Handbook > Travel"],
        )
    )
    assert faithful.faithfulness > invented.faithfulness
    assert faithful.context_recall == 1.0
    assert faithful.retrieval_hit_rate == 1.0
    assert invented.retrieval_hit_rate == 0.0
    assert faithful.composite > invented.composite


def test_llm_judge_parses_json_scores():
    def complete(_prompt: str) -> str:
        return 'Here you go: {"faithfulness": 0.9, "answer_relevance": 0.8, "context_precision": 0.7, "context_recall": 0.6}'

    report = LLMJudgeEvaluator(complete).evaluate(
        EvalSample(question="q", answer="a", contexts=["c"], ground_truth="g")
    )
    assert report.faithfulness == 0.9
    assert report.context_recall == 0.6
    assert report.composite == pytest.approx((0.9 + 0.8 + 0.7 + 0.6) / 4)


def test_llm_judge_rejects_a_reply_that_is_not_json():
    with pytest.raises(ValueError, match="JSON"):
        LLMJudgeEvaluator(lambda _prompt: "I cannot score this.").evaluate(
            EvalSample(question="q", answer="a", contexts=["c"])
        )
