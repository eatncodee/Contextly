"""The optimizer's split, schedule, frontier, and a small end-to-end search."""

import json
from pathlib import Path

from contextly.config import Settings
from contextly.evaluation.golden import GoldenItem, load_golden
from contextly.optimize import Trial, configurations, optimize, pareto, rung_sizes, split, to_settings


def _items(n: int) -> list[GoldenItem]:
    return [GoldenItem(id=f"q{i}", question="q", answerable=i % 4 != 0, category=("a", "b")[i % 2]) for i in range(n)]


def test_split_is_stable_disjoint_and_stratified():
    items = _items(80)
    dev, test = split(items)
    again_dev, _ = split(list(reversed(items)))
    assert [i.id for i in dev] == [i.id for i in again_dev]
    assert {i.id for i in dev}.isdisjoint({i.id for i in test})
    assert len(dev) + len(test) == 80
    assert sum(not i.answerable for i in test) == round(20 * 0.25)


def test_rung_schedule_ends_on_the_full_dev_split():
    sizes = rung_sizes(162, 120, eta=3)
    assert sizes[0] == (162, 8) or sizes[0][0] == 162
    assert sizes[-1][1] == 120
    assert [kept for kept, _ in sizes] == sorted([kept for kept, _ in sizes], reverse=True)


def test_pareto_keeps_only_undominated_trials():
    def trial(q, ms):
        return Trial({}, 0, 1, {"quality": q, "latency_p50_ms": ms})

    fast, slow_best, dominated = trial(0.5, 5), trial(0.6, 50), trial(0.4, 60)
    assert pareto([fast, slow_best, dominated]) == [fast, slow_best]


def test_chunking_tuple_expands_into_settings():
    settings = to_settings(Settings(), {"chunking": ("recursive", 500, 80), "top_k": 3})
    assert (settings.chunker, settings.chunk_size, settings.chunk_overlap, settings.top_k) == ("recursive", 500, 80, 3)
    assert len(configurations({"a": [1, 2], "b": [3, 4, 5]})) == 6


def test_small_search_picks_a_winner_and_scores_unseen_items(tmp_path: Path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    rows = []
    for index, (topic, fact) in enumerate([("refunds", "Refunds are issued within 30 days."),
                                           ("shipping", "Shipping takes five business days."),
                                           ("warranty", "The warranty lasts two years."),
                                           ("support", "Support is open on weekdays.")]):
        (corpus / f"{topic}.md").write_text(f"# {topic.title()}\n\n{fact}\n", encoding="utf-8")
        rows.append({"id": f"a{index}", "question": f"What is the {topic} policy?", "answerable": True,
                     "answer": fact, "category": "factual", "evidence": [{"source": f"{topic}.md", "quote": fact}]})
    rows += [{"id": f"u{i}", "question": f"What is the price of plan {i} in Mars dollars?", "answerable": False,
              "category": "out-of-scope"} for i in range(4)]
    golden = tmp_path / "golden.jsonl"
    golden.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    base = Settings(embedding_provider="local-hash", generator="extractive")
    space = {"retriever": ["dense", "bm25"], "reranker": ["none", "hybrid"], "top_k": [2],
             "chunking": [("section", 800, 120)]}
    result = optimize(base, corpus, load_golden(golden), space=space, eta=2, test_fraction=0.25,
                      sandbox_root=tmp_path / "sbx")
    assert result.winner is not None
    assert result.test_size == 2 and result.dev_size == 6
    assert {t.rung for t in result.trials} >= {0}
    assert "quality" in result.test_metrics
    assert result.pareto
    assert not any((tmp_path / "sbx").iterdir())
