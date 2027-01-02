"""The frozen splits are intact and sound, and a sealed run gives nothing away.

Failures here must never show a sealed task, so assertions compare counts and hashes only.
"""

import json
from collections import Counter
from pathlib import Path

import pytest

from contextly.agent import benchmark
from contextly.agent.benchmark import SPLITS, Outcome, Split, benchmark_settings, load_split, report, wilson
from contextly.agent.scoring import Verdict
from contextly.agent.tasks import CORPORA, KINDS, BenchmarkTask, load_tasks, tasks_sha256, validate_tasks
from contextly.evaluation.golden import load_golden

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def in_repo_root(monkeypatch):
    monkeypatch.chdir(ROOT)


def public_questions() -> list[str]:
    questions = [item.question for corpus in CORPORA for item in load_golden(Path(f"evals/{corpus}/golden.jsonl"))]
    questions += [
        turn["user"]
        for line in Path("evals/k8s/agent_followups.jsonl").read_text(encoding="utf-8").splitlines()
        for turn in json.loads(line)["turns"]
    ]
    return questions + [part.question for task in load_split("development") for turn in task.turns for part in turn.parts]


@pytest.mark.parametrize("name", ["development", "sealed"])
def test_every_quote_and_label_of_a_split_is_sound(name):
    tasks = load_split(name)
    problems = validate_tasks(tasks, CORPORA, public_questions() if SPLITS[name].sealed else ())
    count, ids = len(problems), sorted({task_id for task_id, _ in problems})
    assert count == 0, f"{count} problems in {ids}"
    kinds = Counter(task.kind for task in tasks)
    assert all(kinds[kind] >= 25 for kind in KINDS)
    assert {task.corpus for task in tasks} == set(CORPORA)


def test_a_changed_split_is_refused(tmp_path, monkeypatch):
    edited = tmp_path / "development.jsonl"
    edited.write_bytes(SPLITS["development"].path.read_bytes() + b"\n")
    monkeypatch.setitem(SPLITS, "development", Split(edited, SPLITS["development"].sha256))
    with pytest.raises(ValueError, match="frozen"):
        load_split("development")
    assert tasks_sha256(edited) != SPLITS["development"].sha256


GOOD = {
    "id": "T-1", "corpus": "k8s", "kind": "mixed",
    "turns": [{"message": "How big can a Secret be, and what does EKS cost?", "parts": [
        {"question": "How big can a Secret be", "answerable": True, "answer": "1 MiB", "facts": [["1MiB"]],
         "evidence": [{"source": "configuration/secret.md", "quote": "Individual Secrets are limited to 1MiB in size."}]},
        {"question": "what does EKS cost?", "answerable": False}]}],
}


def problems_after(edit) -> list[str]:
    raw = json.loads(json.dumps(GOOD))
    edit(raw, raw["turns"][0]["parts"][0])
    return [problem for _, problem in validate_tasks([BenchmarkTask.from_dict(raw)], CORPORA)]


def test_the_checks_accept_a_sound_task_and_catch_broken_labels():
    assert problems_after(lambda raw, part: None) == []
    for edit, expected in [
        (lambda raw, part: part["evidence"][0].update(quote="Individual Secrets are limited to 2MiB in size."), "verbatim"),
        (lambda raw, part: part["evidence"][0].update(source="nope.md"), "source not found"),
        (lambda raw, part: part.update(facts=[["2MiB"]]), "no wording"),
        (lambda raw, part: part.update(facts=[["1MiB"], ["Secret"]]), "already stated"),
        (lambda raw, part: part.update(facts=[]), "no facts"),
        (lambda raw, part: part.update(question="How large is a Secret"), "piece of its message"),
        (lambda raw, part: raw.update(kind="compound"), "do not fit"),
    ]:
        assert any(expected in problem for problem in problems_after(edit)), expected


def test_an_invalid_sealed_line_does_not_leak_its_text(tmp_path):
    path = tmp_path / "tasks.jsonl"
    path.write_text('{"id": "secret words"}\n', encoding="utf-8")
    with pytest.raises(ValueError) as error:
        load_tasks(path)
    assert "secret words" not in str(error.value) and error.value.__suppress_context__


def verdict(**changes) -> Verdict:
    base = dict(evidence_cited=1.0, facts_stated=1.0, missed_decline=False, false_refusal=False, unsupported=0,
                invalid_citations=0, tool_error=False, too_long=False, setup_refused=False, answer_words=10)
    return Verdict(**(base | changes))


def test_a_sealed_report_holds_totals_only(monkeypatch):
    task = BenchmarkTask.from_dict(GOOD)
    outcomes = [Outcome(task, verdict(), "ANSWER", ["TRACE"]), Outcome(task, verdict(missed_decline=True), "ANSWER", [])]
    settings = benchmark_settings(Path("profiles/production.toml"))
    text = json.dumps(report("sealed", settings, outcomes))
    assert not [word for word in ("ANSWER", "TRACE", "T-1", "Secret", "EKS") if word in text]
    document = report("development", settings, outcomes)
    assert [row["passed"] for row in document["tasks"]] == [True, False]
    mixed = document["groups"]["mixed"]
    assert (mixed["tasks"], mixed["passed"], mixed["missed_decline"], mixed["unsupported_answer"]) == (2, 1, 0.5, 0.0)


def test_the_benchmark_ignores_api_keys_and_refuses_hosted_profiles(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    settings = benchmark_settings(Path("profiles/production.toml"))
    assert settings.gemini_api_key is None and settings.agent_planner == "heuristic"
    with pytest.raises(ValueError, match="hosted"):
        benchmark_settings(Path("profiles/production-gemini.toml"))


def test_a_corpus_that_fails_to_index_stops_the_run(tmp_path, monkeypatch):
    class Report:
        failed = ({"source": "a.md"},)

    monkeypatch.setattr(benchmark.ProductionRAG, "ingest", lambda self, path: Report())
    settings = benchmark_settings(Path("profiles/ci.toml"))
    with pytest.raises(RuntimeError, match="not indexed"):
        benchmark.run_tasks(settings, [BenchmarkTask.from_dict(GOOD)], sandbox_root=tmp_path)


def test_wilson_interval_matches_known_values():
    assert wilson(18, 42) == (0.2912, 0.5779)
    assert wilson(0, 10)[0] == 0.0 and wilson(10, 10)[1] == 1.0
