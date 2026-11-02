"""Compare scores one named chunker and replaces only that ledger row."""

from pathlib import Path

from contextly.config import Settings
from contextly.evaluation.compare import evaluate_chunker, record_chunker_result

HANDBOOK = """# Company Handbook

## Refund Policy

Customers may request a refund within 30 days of purchase. Refunds are issued to the original payment method.

## Remote Work

Employees may work remotely up to three days per week. Core hours are 10:00 to 16:00.
"""


def test_compare_scores_only_the_named_chunker(tmp_path: Path):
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
