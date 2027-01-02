"""A file that cannot be indexed is never passed over: scores are refused and the CLI fails."""

import json
from contextlib import ExitStack
from pathlib import Path

import pytest

from contextly.agent.evaluate import run_agent_eval
from contextly.bench import run_benchmark
from contextly.compare import evaluate_chunker
from contextly.config import Settings
from contextly.domain import IncompleteCorpus
from contextly.interfaces.cli import main
from contextly.optimize import _Variants


@pytest.fixture
def corpus(tmp_path: Path) -> Path:
    folder = tmp_path / "corpus"
    folder.mkdir()
    (folder / "good.md").write_text("# Refunds\n\nWithin 30 days.\n", encoding="utf-8")
    (folder / "damaged.pdf").write_bytes(b"%PDF-1.4 broken")
    return folder


def _optimize(settings: Settings, corpus: Path, root: Path) -> None:
    with ExitStack() as stack:
        _Variants(settings, corpus, stack, root, lambda _: None).rag({})


@pytest.mark.parametrize(
    "evaluate",
    [
        lambda settings, corpus, root: run_benchmark([settings], corpus, [], sandbox_root=root),
        lambda settings, corpus, root: evaluate_chunker(corpus, [], settings, "section"),
        lambda settings, corpus, root: run_agent_eval(settings, corpus, [], sandbox_root=root),
        _optimize,
    ],
    ids=["bench", "compare", "agent", "optimize"],
)
def test_no_evaluation_scores_part_of_a_corpus(corpus, tmp_path, evaluate):
    settings = Settings(embedding_provider="local-hash", vector_store="chroma", chroma_path=tmp_path / "chroma", generator="extractive")
    root = tmp_path / "sandboxes"
    with pytest.raises(IncompleteCorpus, match=r"damaged\.pdf"):
        evaluate(settings, corpus, root)
    assert not root.exists() or not any(root.iterdir())


def test_ingest_reports_what_it_did_and_exits_with_an_error(corpus, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("EMBEDDING_PROVIDER", "local-hash")
    monkeypatch.setenv("VECTOR_STORE", "chroma")
    monkeypatch.setenv("CHROMA_PATH", str(tmp_path / "chroma"))
    with pytest.raises(SystemExit) as ended:
        main(["ingest", str(corpus)])
    report = json.loads(capsys.readouterr().out)
    assert ended.value.code == 1
    assert (report["sources"], [item["source"] for item in report["failed"]]) == (["good.md"], ["damaged.pdf"])
    (corpus / "damaged.pdf").unlink()
    main(["ingest", str(corpus)])
