"""Production logs become a deduplicated review queue; reviewed rows become golden items."""

import json
from pathlib import Path

from contextly.evaluation.mining import mine, promote, write_queue


def _record(question: str, refused=False, top=0.9, used=True, guard="ok", ts="2026-11-28T10:00:00"):
    return {
        "timestamp": ts,
        "question": question,
        "refused": refused,
        "top_score": top,
        "answer": "x",
        "pipeline": {"guard": guard},
        "chunks": [{"source": "pods.md", "used_in_answer": used,
                    "text": "[Pods]\nA Pod is the smallest deployable unit you can create in Kubernetes."}],
    }


def test_queue_keeps_gaps_merges_repeats_and_ranks_by_frequency():
    queue = mine([
        _record("What is a Pod?"),
        _record("How do I resize a volume?", refused=True, top=0.1),
        _record("how do i RESIZE a volume", refused=True, top=0.1),
        _record("What port does Konnectivity use?", top=0.2),
        _record("What is a Service?", used=False),
        _record("What is a Job?", guard="fallback"),
    ])
    assert queue[0].question == "How do I resize a volume?"
    assert queue[0].seen == 2 and queue[0].reasons == ["refused"]
    reasons = {item.question: item.reasons for item in queue}
    assert "What is a Pod?" not in reasons
    assert reasons["What port does Konnectivity use?"] == ["low_confidence"]
    assert reasons["What is a Service?"] == ["uncited_answer"]
    assert reasons["What is a Job?"] == ["guard:fallback"]
    assert queue[0].suggested_evidence[0]["source"] == "pods.md"


def test_rewriting_the_queue_keeps_reviewer_decisions(tmp_path: Path):
    out = tmp_path / "queue.jsonl"
    queue = mine([_record("How do I resize a volume?", refused=True)])
    write_queue(out, queue)
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    rows[0].update(status="unanswerable")
    out.write_text("".join(json.dumps(row) + "\n" for row in rows))
    write_queue(out, mine([_record("How do I resize a volume?", refused=True)]), existing=out)
    assert json.loads(out.read_text().splitlines()[0])["status"] == "unanswerable"


def test_promote_turns_only_reviewed_rows_into_golden_items():
    rows = [
        {"id": "R-aaa", "question": "Resize?", "status": "unanswerable"},
        {"id": "R-bbb", "question": "Pod?", "status": "answerable", "gold_answer": "Smallest unit.",
         "evidence": [{"source": "pods.md", "quote": "A Pod is the smallest deployable unit"}]},
        {"id": "R-ccc", "question": "Later?", "status": "needs_review"},
        {"id": "R-ddd", "question": "Dup?", "status": "unanswerable"},
    ]
    items = promote(rows, existing_ids={"P-ddd"})
    assert [item["id"] for item in items] == ["P-aaa", "P-bbb"]
    assert items[0]["answerable"] is False and "evidence" not in items[0]
    assert items[1]["evidence"][0]["source"] == "pods.md"
    assert all(item["origin"] == "production-log" for item in items)
