"""Reproducible evaluation for the research agent.

Task kinds, all scored against verbatim golden evidence:
- compound: two answerable golden questions in one message;
- mixed: one answerable and one unanswerable question, where the agent must
  answer the first and decline the second by name;
- follow-up: two-turn conversations whose second turn only makes sense with
  memory. They run twice, with memory and with memory ablated (a fresh
  thread per turn), so the value of memory is measured, not assumed.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from contextly.agent.graph import ResearchAgent, build_agent
from contextly.agent.memory import ConversationMemory
from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.domain import Citation, RetrievedChunk
from contextly.evaluation.golden import Evidence, GoldenItem
from contextly.evaluation.metrics import covers
from contextly.generation.generator import declines
from contextly.sandbox import DEFAULT_ROOT, sandbox

PARTIAL_DECLINE = "do not contain information about"


@dataclass(frozen=True)
class Part:
    message: str
    answerable: bool
    evidence: tuple[Evidence, ...] = ()


@dataclass(frozen=True)
class AgentTask:
    id: str
    kind: str
    turns: tuple[tuple[Part, ...], ...]


@dataclass
class TaskResult:
    id: str
    kind: str
    memory: bool
    evidence_recall: float
    declined_correctly: bool
    hallucinated: bool
    steps: int
    latency_ms: float
    answer: str = ""
    trace: list[str] = field(default_factory=list)

    @property
    def success(self) -> bool:
        return self.evidence_recall == 1.0 and self.declined_correctly and not self.hallucinated


def compound_tasks(items: Sequence[GoldenItem], count: int = 20, mixed: int = 8) -> list[AgentTask]:
    """Deterministic pairs: consecutive answerable items from different pages, then answerable+unanswerable."""
    answerable = [item for item in items if item.answerable and len(item.evidence) == 1]
    unanswerable = [item for item in items if not item.answerable]
    tasks: list[AgentTask] = []
    stride = max(1, len(answerable) // (count + 1))
    for index in range(count):
        first, second = answerable[index * stride], answerable[(index * stride + stride // 2 + 1) % len(answerable)]
        if first.evidence[0].source == second.evidence[0].source:
            continue
        parts = (Part(first.question, True, first.evidence), Part(second.question, True, second.evidence))
        tasks.append(AgentTask(f"C-{first.id}+{second.id}", "compound", (parts,)))
    for index in range(min(mixed, len(unanswerable))):
        good = answerable[(index * 7 + 3) % len(answerable)]
        bad = unanswerable[index * max(1, len(unanswerable) // mixed)]
        parts = (Part(good.question, True, good.evidence), Part(bad.question, False))
        tasks.append(AgentTask(f"M-{good.id}+{bad.id}", "mixed", (parts,)))
    return tasks


def load_followups(path: Path) -> list[AgentTask]:
    tasks: list[AgentTask] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw = json.loads(line)
        turns = tuple(
            (
                Part(
                    turn["user"],
                    bool(turn["answerable"]),
                    tuple(Evidence(e["source"], e["quote"]) for e in turn.get("evidence", [])),
                ),
            )
            for turn in raw["turns"]
        )
        tasks.append(AgentTask(str(raw["id"]), "follow-up", turns))
    return tasks


def run_agent_eval(
    settings: Settings,
    corpus: Path,
    tasks: Sequence[AgentTask],
    sandbox_root: Path = DEFAULT_ROOT,
) -> list[TaskResult]:
    results: list[TaskResult] = []
    with sandbox(root=sandbox_root) as box:
        rag = ProductionRAG(replace(box.settings(settings), agent_memory_path=box.path / "agent.db"))
        rag.ingest(corpus)
        for task in tasks:
            results.append(_run(build_agent(rag, ConversationMemory(":memory:")), task, memory=True))
            if task.kind == "follow-up":
                results.append(_run(build_agent(rag, ConversationMemory(":memory:")), task, memory=False))
    return results


def summarize(results: Sequence[TaskResult]) -> dict[str, dict[str, float]]:
    groups: dict[str, list[TaskResult]] = {}
    for result in results:
        key = result.kind if result.kind != "follow-up" else f"follow-up ({'memory' if result.memory else 'no memory'})"
        groups.setdefault(key, []).append(result)
    groups["all (memory on)"] = [result for result in results if result.memory]
    summary: dict[str, dict[str, float]] = {}
    for key, group in groups.items():
        summary[key] = {
            "tasks": len(group),
            "task_success": _mean(1.0 if r.success else 0.0 for r in group),
            "evidence_recall": _mean(r.evidence_recall for r in group),
            "decline_accuracy": _mean(1.0 if r.declined_correctly else 0.0 for r in group),
            "hallucination_rate": _mean(1.0 if r.hallucinated else 0.0 for r in group),
            "avg_steps": _mean(r.steps for r in group),
            "latency_p50_ms": sorted(r.latency_ms for r in group)[len(group) // 2] if group else 0.0,
        }
    return {key: {k: round(v, 4) for k, v in value.items()} for key, value in summary.items()}


def _run(agent: ResearchAgent, task: AgentTask, memory: bool) -> TaskResult:
    thread = None
    started = time.perf_counter()
    steps = 0
    answer = ""
    trace: list[str] = []
    expected: list[Evidence] = []
    declined_ok = True
    hallucinated = False
    found = 0
    for turn in task.turns:
        message = " ".join(part.message for part in turn)
        reply = agent.ask(message, thread_id=thread if memory else None)
        thread = reply.thread_id
        steps += sum(1 for line in reply.trace if line.startswith("research"))
        answer, trace = reply.answer, reply.trace
        cited = [_as_chunk(citation) for citation in reply.citations]
        for part in turn:
            if part.answerable:
                expected.extend(part.evidence)
                found += sum(1 for evidence in part.evidence if any(covers(chunk, evidence) for chunk in cited))
            else:
                ok = declines(reply.answer) or PARTIAL_DECLINE in reply.answer.lower()
                declined_ok = declined_ok and ok
                hallucinated = hallucinated or not ok
    return TaskResult(
        id=task.id,
        kind=task.kind,
        memory=memory,
        evidence_recall=(found / len(expected)) if expected else 1.0,
        declined_correctly=declined_ok,
        hallucinated=hallucinated,
        steps=steps,
        latency_ms=(time.perf_counter() - started) * 1000,
        answer=answer,
        trace=trace,
    )


def _as_chunk(citation: Citation) -> RetrievedChunk:
    return RetrievedChunk(id=citation.chunk_id, text=citation.text, metadata={"source": citation.source}, score=citation.score)


def _mean(values) -> float:
    data = list(values)
    return sum(data) / len(data) if data else 0.0
