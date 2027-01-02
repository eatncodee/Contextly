"""Run the agent benchmark: one split in, one JSON report out.

Offline by construction. Settings come from code defaults plus the profile,
never from the environment, so a stray API key or TOP_K cannot change a
score or start paid calls.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from contextly.agent.graph import ResearchAgent, build_agent
from contextly.agent.memory import ConversationMemory
from contextly.agent.scoring import SCORER_VERSION, Corpus, Verdict, score
from contextly.agent.tasks import CORPORA, KINDS, BenchmarkTask, load_tasks, tasks_sha256
from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.sandbox import DEFAULT_ROOT, sandbox

REPORT_VERSION = 1


@dataclass(frozen=True)
class Split:
    path: Path
    sha256: str
    sealed: bool = False


SPLITS: dict[str, Split] = {}


@dataclass(frozen=True)
class Outcome:
    task: BenchmarkTask
    verdict: Verdict
    answer: str
    trace: list[str]


def benchmark_settings(profile: Path) -> Settings:
    settings = replace(
        Settings().with_profile(profile),
        agent_planner="heuristic",
        gemini_api_key=None,
        embedding_cache_path=Path(".contextly/embeddings.db"),
    )
    if "gemini" in {settings.generator, settings.query_rewrite, settings.embedding_provider}:
        raise ValueError(f"{profile} needs a hosted model; the agent benchmark runs offline only")
    return settings


def load_split(name: str) -> list[BenchmarkTask]:
    """The split's tasks, or an error when the file is not the one that was frozen."""
    split = SPLITS[name]
    if tasks_sha256(split.path) != split.sha256:
        raise ValueError(f"{split.path} does not match its recorded sha256; the {name} split is frozen")
    return load_tasks(split.path)


def run_tasks(
    settings: Settings,
    tasks: Sequence[BenchmarkTask],
    sandbox_root: Path = DEFAULT_ROOT,
    progress: Callable[[int, int], None] | None = None,
) -> list[Outcome]:
    outcomes: list[Outcome] = []
    for corpus in sorted({task.corpus for task in tasks}):
        with sandbox(root=sandbox_root) as box:
            rag = ProductionRAG(box.settings(settings))
            try:
                report = rag.ingest(CORPORA[corpus])
                if report.failed:
                    raise RuntimeError(f"{len(report.failed)} pages of the {corpus} corpus were not indexed")
                pages = Corpus(CORPORA[corpus])
                for task in tasks:
                    if task.corpus != corpus:
                        continue
                    outcomes.append(run_task(build_agent(rag, ConversationMemory(":memory:")), task, pages))
                    if progress:
                        progress(len(outcomes), len(tasks))
            finally:
                rag.close()
    return outcomes


def run_task(agent: ResearchAgent, task: BenchmarkTask, corpus: Corpus) -> Outcome:
    replies = []
    thread = None
    for turn in task.turns:
        replies.append(agent.ask(turn.message, thread_id=thread))
        thread = replies[-1].thread_id
    return Outcome(task, score(task, replies, corpus), replies[-1].answer, replies[-1].trace)


def report(name: str, settings: Settings, outcomes: Sequence[Outcome]) -> dict:
    """The JSON document `agent-eval --split` prints. A sealed split has no `tasks` key."""
    split = SPLITS[name]
    groups = {kind: [o for o in outcomes if o.task.kind == kind] for kind in KINDS}
    document = {
        "report_version": REPORT_VERSION,
        "scorer_version": SCORER_VERSION,
        "split": name,
        "sealed": split.sealed,
        "tasks_sha256": split.sha256,
        "profile": settings.profile,
        "planner": settings.agent_planner,
        "total": totals(outcomes),
        "groups": {kind: totals(group) for kind, group in groups.items() if group},
    }
    if not split.sealed:
        document["tasks"] = [
            {
                "id": o.task.id,
                "corpus": o.task.corpus,
                "kind": o.task.kind,
                "passed": o.verdict.success,
                "checks": asdict(o.verdict),
                "answer": o.answer,
                "trace": o.trace,
            }
            for o in outcomes
        ]
    return document


def totals(outcomes: Sequence[Outcome]) -> dict:
    verdicts = [o.verdict for o in outcomes]
    declinable = [o.verdict for o in outcomes if any(not p.answerable for p in o.task.turns[-1].parts)]
    answerable = [o.verdict for o in outcomes if any(p.answerable for p in o.task.turns[-1].parts)]
    passed = sum(v.success for v in verdicts)
    low, high = wilson(passed, len(verdicts))
    return {
        "tasks": len(verdicts),
        "passed": passed,
        "pass_rate": _share(passed, len(verdicts)),
        "ci95": [low, high],
        "evidence_cited": _share(sum(v.evidence_cited == 1.0 for v in answerable), len(answerable)),
        "facts_stated": _share(sum(v.facts_stated == 1.0 for v in answerable), len(answerable)),
        "false_refusal": _share(sum(v.false_refusal for v in answerable), len(answerable)),
        "missed_decline": _share(sum(v.missed_decline for v in declinable), len(declinable)),
        "unsupported_answer": _share(sum(v.unsupported > 0 for v in verdicts), len(verdicts)),
        "invalid_citation": _share(sum(v.invalid_citations > 0 for v in verdicts), len(verdicts)),
        "setup_refused": sum(v.setup_refused for v in verdicts),
        "too_long": sum(v.too_long for v in verdicts),
        "tool_errors": sum(v.tool_error for v in verdicts),
        "avg_answer_words": round(sum(v.answer_words for v in verdicts) / len(verdicts), 1) if verdicts else 0.0,
    }


def wilson(passed: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """95% interval for a pass rate; unlike the normal approximation it stays sane near 0 and 1."""
    if not total:
        return 0.0, 1.0
    rate = passed / total
    middle = rate + z * z / (2 * total)
    spread = z * math.sqrt(rate * (1 - rate) / total + z * z / (4 * total * total))
    scale = 1 + z * z / total
    return round(max(0.0, (middle - spread) / scale), 4), round(min(1.0, (middle + spread) / scale), 4)


def _share(count: int, total: int) -> float | None:
    """None when no task in the group could show the behavior."""
    return round(count / total, 4) if total else None
