"""The gate reuses a score only when nothing that could change it has changed."""

from pathlib import Path

import pytest

pytest.importorskip("fastembed")

from contextly.generation import score_cache
from contextly.generation.score_cache import CachedScorer, scorer_identity


class Model:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def rerank(self, query: str, documents: list[str], **kwargs):
        self.asked += documents
        yield from (len(text) / 3 for text in documents)


def test_only_new_pairs_reach_the_model_and_order_is_kept(tmp_path: Path):
    model = Model()
    first = CachedScorer(model, "m", tmp_path / "scores.db").rerank("q", ["a", "bbbb"])
    again = CachedScorer(model, "m", tmp_path / "scores.db").rerank("q", ["bbbb", "cc", "a"])
    assert model.asked == ["a", "bbbb", "cc"]
    assert again == [first[1], 2 / 3, first[0]]


def test_another_question_or_model_is_scored_again(tmp_path: Path):
    model = Model()
    path = tmp_path / "scores.db"
    CachedScorer(model, "m", path).rerank("q", ["a"])
    CachedScorer(model, "m", path).rerank("other", ["a"])
    CachedScorer(model, "other", path).rerank("q", ["a"])
    CachedScorer(model, "m", path).rerank("qa", ["b"])
    CachedScorer(model, "m", path).rerank("q", ["ab"])  # the same characters, split differently
    assert model.asked == ["a", "a", "a", "b", "ab"]


@pytest.mark.parametrize("change", ["fastembed", "onnxruntime", "tokenizers", "model.onnx", "tokenizer.json", "reranker.py", "nothing"])
def test_anything_that_can_change_a_score_changes_the_identity(tmp_path: Path, monkeypatch, change):
    code = tmp_path / "reranker.py"
    model_dir = tmp_path / "model"
    (model_dir / "onnx").mkdir(parents=True)
    files = {"model.onnx": model_dir / "onnx/model.onnx", "tokenizer.json": model_dir / "tokenizer.json", "reranker.py": code}
    for file in files.values():
        file.write_text("old")
    before = scorer_identity(model_dir, code)
    if change in files:
        files[change].write_text("new")
    real = score_cache.version
    monkeypatch.setattr(score_cache, "version", lambda name: "next" if name == change else real(name))
    assert (scorer_identity(model_dir, code) == before) == (change == "nothing")


def test_nothing_that_records_latencies_uses_cached_scores(monkeypatch):
    from contextly.interfaces import cli

    seen = {}
    monkeypatch.setattr(cli, "_bench", lambda parser, args, settings: seen.update(bench=settings.rerank_cache_path))
    monkeypatch.setattr(cli, "_gate", lambda parser, args, settings: seen.update(gate=settings.rerank_cache_path))
    cli.main(["bench", "profiles/ci.toml"])
    cli.main(["gate"])
    assert seen == {"bench": None, "gate": Path(".contextly/rerank.db")}
    cli.main(["gate", "--update-baseline"])
    assert seen["gate"] is None
