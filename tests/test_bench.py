"""The benchmark scores profiles end to end inside a sandbox and records a ledger."""

import json
from pathlib import Path

from contextly.bench import record_runs, render_markdown, run_benchmark
from contextly.config import Settings
from contextly.evaluation.golden import GoldenItem, load_golden


def _corpus(tmp_path: Path) -> tuple[Path, list[GoldenItem]]:
    corpus = tmp_path / "corpus"
    (corpus / "billing").mkdir(parents=True)
    (corpus / "billing" / "refunds.md").write_text(
        "# Refunds\n\n## Window\n\nCustomers may request a refund within 30 days of purchase.\n", encoding="utf-8"
    )
    (corpus / "hr.md").write_text("# Remote work\n\nEmployees may work remotely two days per week.\n", encoding="utf-8")
    golden = tmp_path / "golden.jsonl"
    golden.write_text(
        "\n".join(
            json.dumps(row)
            for row in [
                {"id": "r1", "question": "How many days do customers have to request a refund?",
                 "answerable": True, "answer": "Within 30 days of purchase.", "category": "numeric",
                 "evidence": [{"source": "billing/refunds.md",
                               "quote": "Customers may request a refund within 30 days of purchase."}]},
                {"id": "u1", "question": "What is the parental leave policy in Norway?", "answerable": False},
            ]
        ),
        encoding="utf-8",
    )
    return corpus, load_golden(golden)


def test_two_profiles_share_one_index_and_leave_no_sandbox(tmp_path: Path):
    corpus, items = _corpus(tmp_path)
    base = Settings(embedding_provider="local-hash", chunker="section", generator="extractive", profile="a")
    other = Settings(**{**base.__dict__, "retriever": "hybrid", "reranker": "none", "profile": "b"})
    root = tmp_path / "sandboxes"
    runs = run_benchmark([base, other], corpus, items, sandbox_root=root)
    assert [run.profile for run in runs] == ["a", "b"]
    for run in runs:
        assert run.summary["hit@k"] == 1.0
        assert run.summary["refusal_accuracy"] == 1.0
        assert run.summary["false_refusal_rate"] == 0.0
        assert run.summary["citation_support"] == 1.0
        assert run.failures["hallucinated_answer"] == []
    assert runs[1].pipeline["retriever"] == "hybrid"
    assert not any(root.iterdir())


def test_ledger_upserts_by_profile_and_renders(tmp_path: Path):
    ledger = tmp_path / "ledger.json"
    row = {"profile": "a", "metrics": {"quality": 0.5}, "pipeline": {}, "chunks": 1}
    record_runs(ledger, [row])
    merged = record_runs(ledger, [{**row, "metrics": {"quality": 0.7}}, {**row, "profile": "b"}])
    assert [r["profile"] for r in merged] == ["a", "b"]
    assert merged[0]["metrics"]["quality"] == 0.7
    table = render_markdown(merged)
    assert table.index("`a`") < table.index("`b`")
