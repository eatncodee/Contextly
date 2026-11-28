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


def test_word_order_and_tenant_keep_questions_apart():
    queue = mine([
        {**_record("Can a pod run without a node?", refused=True), "answer": "A"},
        {**_record("Can a node run without a pod?", refused=True), "answer": "B"},
        {**_record("What is it?", refused=True), "filters": {"tenant": "acme"}},
        {**_record("What is it?", refused=True), "filters": {"tenant": "globex"}},
    ])
    assert len(queue) == 4
    assert {item.question: item.system_answer for item in queue}["Can a pod run without a node?"] == "A"


def test_reviewer_edits_and_rejections_survive_re_mining(tmp_path: Path):
    out = tmp_path / "queue.jsonl"
    write_queue(out, mine([_record("Resize?", refused=True), _record("Junk?", refused=True)]))
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    rows[0]["gold_answer"] = "draft"
    rows[1]["status"] = "rejected"
    out.write_text("".join(json.dumps(row) + "\n" for row in rows))
    write_queue(out, mine([_record("Resize?", refused=True), _record("Junk?", refused=True)]), existing=out)
    after = {row["question"]: row for row in map(json.loads, out.read_text().splitlines())}
    assert after["Resize?"]["gold_answer"] == "draft"
    assert after["Junk?"]["status"] == "rejected"
    assert promote(list(after.values()), set()) == []


def test_private_tenants_are_not_promoted_by_default():
    rows = [{"id": "R-x", "question": "q", "status": "unanswerable", "tenant": "acme"}]
    assert promote(rows, set()) == []
    assert [i["id"] for i in promote(rows, set(), frozenset({"public", "acme"}))] == ["P-x"]
