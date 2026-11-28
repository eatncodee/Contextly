"""Stage attribution names the first stage that lost an item."""

from contextly.bench import ItemResult, attribute
from contextly.evaluation.diagnose import diagnose, render


def _item(**kwargs) -> ItemResult:
    base = {"id": "x", "category": "factual", "difficulty": "easy", "answerable": True}
    return ItemResult(**{**base, **kwargs})


def test_each_stage_is_attributed():
    hit = {"hit": 1.0, "recall": 1.0}
    assert attribute(_item(candidate_recall=0.0)) == "retrieval"
    assert attribute(_item(candidate_recall=1.0, retrieval={"hit": 0.0, "recall": 0.0})) == "rerank"
    assert attribute(_item(candidate_recall=1.0, retrieval=hit, refused=True)) == "refused"
    assert attribute(_item(candidate_recall=1.0, retrieval=hit, citations={"citation_recall": 0.0})) == "unsupported"
    assert attribute(_item(candidate_recall=1.0, retrieval=hit, citations={"citation_recall": 1.0})) == "ok"
    assert attribute(_item(answerable=False, refused=False)) == "hallucinated"
    assert attribute(_item(answerable=False, refused=True)) == "ok"
    assert attribute(_item(error="boom")) == "error"


def test_multi_evidence_items_are_not_ok_when_part_is_lost():
    half = {"hit": 1.0, "recall": 0.5}
    assert attribute(_item(candidate_recall=1.0, retrieval=half, citations={"citation_recall": 0.5})) == "rerank"
    both = {"hit": 1.0, "recall": 1.0}
    assert attribute(_item(candidate_recall=1.0, retrieval=both, citations={"citation_recall": 0.5})) == "unsupported"


def test_run_files_without_stage_are_attributed_not_reported_as_ok():
    old_rows = [
        {"id": "a", "answerable": True, "retrieval": {"hit": 0.0, "recall": 0.0}, "category": "f"},
        {"id": "b", "answerable": False, "refused": False, "category": "near-miss"},
        {"id": "c", "answerable": True, "retrieval": {"hit": 1.0, "recall": 1.0},
         "citations": {"citation_recall": 1.0}, "category": "f"},
    ]
    report = diagnose(old_rows)
    assert report["stages"]["retrieval"]["count"] == 1
    assert report["stages"]["hallucinated"]["count"] == 1
    assert report["stages"]["ok"]["count"] == 1


def test_report_counts_and_recommends_the_biggest_failure():
    rows = [
        {"id": "a", "stage": "retrieval", "category": "multi-hop", "difficulty": "hard"},
        {"id": "b", "stage": "retrieval", "category": "numeric", "difficulty": "hard"},
        {"id": "c", "stage": "rerank", "category": "numeric", "difficulty": "easy"},
        {"id": "d", "stage": "ok", "category": "factual", "difficulty": "easy"},
    ]
    report = diagnose(rows)
    assert report["stages"]["retrieval"] == {"count": 2, "share": 0.5}
    assert report["by_category"]["numeric"] == {"retrieval": 1, "rerank": 1}
    assert report["examples"]["retrieval"] == ["a", "b"]
    assert "candidate pool" in report["next_step"]
    assert "| retrieval | 2 | 50.0% |" in render(report, "p")
