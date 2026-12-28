"""The golden loader rejects malformed items and quotes that are not in the corpus."""

import json
from pathlib import Path

import pytest

from contextly.evaluation.golden import load_golden, validate


def _write(path: Path, rows: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return path


def test_validate_accepts_exact_quotes_and_rejects_paraphrase(tmp_path: Path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.md").write_text("# A\n\nThe default grace period is 30 seconds.\n", encoding="utf-8")
    golden = _write(
        tmp_path / "g.jsonl",
        [
            {"id": "1", "question": "q", "answerable": True, "answer": "30s",
             "evidence": [{"source": "a.md", "quote": "The default grace period is 30 seconds."}]},
            {"id": "2", "question": "q", "answerable": True, "answer": "30s",
             "evidence": [{"source": "a.md", "quote": "Grace period defaults to 30 seconds."}]},
            {"id": "3", "question": "q", "answerable": False},
            {"id": "4", "question": "q", "answerable": True, "answer": "x",
             "evidence": [{"source": "missing.md", "quote": "x"}]},
        ],
    )
    problems = validate(load_golden(golden), corpus)
    assert len(problems) == 2
    assert problems[0].startswith("2: quote not in a.md")
    assert problems[1].startswith("4: source not found")


def test_duplicate_ids_are_rejected(tmp_path: Path):
    golden = _write(tmp_path / "g.jsonl", [{"id": "1", "question": "q", "answerable": False}] * 2)
    with pytest.raises(ValueError, match="duplicate ids 1"):
        load_golden(golden)


def test_stable_split_never_moves_an_item_when_the_set_grows():
    from contextly.evaluation.golden import GoldenItem, stable_split

    def item(i):
        return GoldenItem(id=f"q{i}", question="q", answerable=i % 4 != 0, category=("a", "b")[i % 2])

    dev, test = stable_split([item(i) for i in range(200)])
    grown_dev, grown_test = stable_split([item(i) for i in range(260)])
    assert {i.id for i in dev} <= {i.id for i in grown_dev}
    assert {i.id for i in test} <= {i.id for i in grown_test}
    assert {i.id for i in dev}.isdisjoint({i.id for i in test})
    assert 30 <= len(test) <= 70
    reordered, _ = stable_split([item(i) for i in reversed(range(200))])
    assert [i.id for i in reordered] == [i.id for i in dev]


@pytest.mark.parametrize("dataset", ["k8s", "fastapi"])
def test_documentation_benchmarks_cover_every_page(dataset: str):
    root = Path(__file__).resolve().parents[2] / "evals" / dataset
    items = load_golden(root / "golden.jsonl")
    corpus = root / "corpus"
    pages = {path.relative_to(corpus).as_posix() for path in corpus.rglob("*.md")}
    assert pages == {e.source for item in items for e in item.evidence}
    questions = {" ".join(item.question.casefold().split()) for item in items}
    assert "" not in questions and len(questions) == len(items)
    assert {item.category for item in items if not item.answerable} == {"near-miss", "out-of-scope"}
    for item in items:
        if not item.answerable:
            assert not item.answer and not item.evidence, item.id
        for source in item.evidence:
            assert all(option.quote.strip() for option in (source, *source.alternatives)), item.id
