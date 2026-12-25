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
from contextly.generation.generator import NO_INFORMATION
from contextly.sandbox import DEFAULT_ROOT, sandbox
from contextly.text import content_tokens

# `_compose` ends a partial decline with this colon; the whole refusal
# (NO_INFORMATION) ends with "about that." and must not match it.
PARTIAL_DECLINE = "do not contain information about:"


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
    """Deterministic compound and mixed tasks.

    Compound: pairs of single-evidence answerable items from different pages,
    taken until `count` tasks exist. Mixed: an answerable item plus an
    unanswerable one, preferring near-misses and skipping unanswerables whose
    opening words repeat one already used, so the set is not one pricing
    question asked four ways.
    """
    answerable = [item for item in items if item.answerable and len(item.evidence) == 1]
    tasks: list[AgentTask] = []
    stride = max(1, len(answerable) // (count + 1))
    offset = 0
    while len(tasks) < count and offset < len(answerable) * 2:
        first = answerable[offset % len(answerable)]
        second = answerable[(offset + stride // 2 + 1) % len(answerable)]
        offset += stride
        if first.evidence[0].source == second.evidence[0].source or first.id == second.id:
            continue
        parts = (Part(first.question, True, first.evidence), Part(second.question, True, second.evidence))
        tasks.append(AgentTask(f"C-{first.id}+{second.id}", "compound", (parts,)))
    unanswerable = sorted(
        (item for item in items if not item.answerable), key=lambda item: (item.category != "near-miss", item.id)
    )
    seen_openings: set[tuple[str, ...]] = set()
    picked: list[GoldenItem] = []
    for item in unanswerable:
        opening = tuple(content_tokens(item.question)[:3])
        if opening in seen_openings:
            continue
        seen_openings.add(opening)
        picked.append(item)
        if len(picked) == mixed:
            break
    for index, bad in enumerate(picked):
        good = answerable[(index * 7 + 3) % len(answerable)]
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
        kind = "follow-up" if turns[-1][0].answerable else "follow-up-decline"
        tasks.append(AgentTask(str(raw["id"]), kind, turns))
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
        rag.ingest(corpus).whole()
        for task in tasks:
            results.append(_run(build_agent(rag, ConversationMemory(":memory:")), task, memory=True))
            if task.kind.startswith("follow-up"):
                results.append(_run(build_agent(rag, ConversationMemory(":memory:")), task, memory=False))
    return results


def summarize(results: Sequence[TaskResult]) -> dict[str, dict[str, float]]:
    groups: dict[str, list[TaskResult]] = {}
    for result in results:
        key = result.kind if not result.kind.startswith("follow-up") else f"{result.kind} ({'memory' if result.memory else 'no memory'})"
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
    scored_turns = task.turns[-1:] if task.kind.startswith("follow-up") else task.turns
    for turn in task.turns:
        message = " ".join(part.message for part in turn)
        reply = agent.ask(message, thread_id=thread if memory else None)
        thread = reply.thread_id
        steps += sum(1 for line in reply.trace if line.startswith("research"))
        answer, trace = reply.answer, reply.trace
        if turn not in scored_turns:
            continue
        cited = [_as_chunk(citation) for citation in reply.citations]
        whole_refusal = reply.answer.strip() == NO_INFORMATION and not reply.citations
        for part in turn:
            if part.answerable:
                expected.extend(part.evidence)
                found += sum(1 for evidence in part.evidence if any(covers(chunk, evidence) for chunk in cited))
            else:
                ok = whole_refusal or declined_by_name(reply.answer, part.message)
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


def declined_by_name(answer: str, question: str) -> bool:
    """True when the answer's partial-decline sentence names this question.

    A bare "do not contain information about" elsewhere in the answer is not
    enough: the decline must cover at least 80% of the question's content
    words, so an agent that answers the unanswerable part and declines some
    other part does not pass.
    """
    lowered = answer.lower()
    marker = lowered.find(PARTIAL_DECLINE)
    if marker < 0:
        return False
    named = set(content_tokens(lowered[marker:]))
    wanted = set(content_tokens(question))
    return bool(wanted) and len(wanted & named) / len(wanted) >= 0.8


def _as_chunk(citation: Citation) -> RetrievedChunk:
    return RetrievedChunk(id=citation.chunk_id, text=citation.text, metadata={"source": citation.source}, score=citation.score)


def _mean(values) -> float:
    data = list(values)
    return sum(data) / len(data) if data else 0.0
