"""The agent benchmark's task files: format, loading, and mechanical checks.

A task is a short conversation whose last turn is scored. Every answerable
part carries verbatim evidence, and `facts`: the words that make an answer
right. An answer that repeats the question or the evidence's wording but
changes a number states no fact, so it cannot pass.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from contextly.evaluation.golden import Evidence
from contextly.text import content_tokens, tokenize

KINDS = ("compound", "mixed", "follow-up", "follow-up-decline")
CORPORA = {"k8s": Path("evals/k8s/corpus"), "fastapi": Path("evals/fastapi/corpus")}
MIN_QUOTE_WORDS = 5
MAX_PUBLIC_OVERLAP = 0.6

# Answerable flags of each turn's parts, in any order within a turn.
_SHAPES = {
    "compound": [[True, True]],
    "mixed": [[False, True]],
    "follow-up": [[True], [True]],
    "follow-up-decline": [[True], [False]],
}


@dataclass(frozen=True)
class TaskPart:
    """One question. Each fact is a tuple of accepted wordings, and an answer needs every fact."""

    question: str
    answerable: bool
    answer: str = ""
    facts: tuple[tuple[str, ...], ...] = ()
    evidence: tuple[Evidence, ...] = ()


@dataclass(frozen=True)
class TaskTurn:
    message: str
    parts: tuple[TaskPart, ...]


@dataclass(frozen=True)
class BenchmarkTask:
    id: str
    corpus: str
    kind: str
    turns: tuple[TaskTurn, ...]

    @classmethod
    def from_dict(cls, raw: dict) -> BenchmarkTask:
        return cls(
            id=str(raw["id"]),
            corpus=str(raw["corpus"]),
            kind=str(raw["kind"]),
            turns=tuple(
                TaskTurn(
                    str(turn["message"]),
                    tuple(
                        TaskPart(
                            question=str(part["question"]),
                            answerable=bool(part["answerable"]),
                            answer=str(part.get("answer") or ""),
                            facts=tuple(tuple(str(option) for option in fact) for fact in part.get("facts") or []),
                            evidence=tuple(Evidence.from_dict(e) for e in part.get("evidence") or []),
                        )
                        for part in turn["parts"]
                    ),
                )
                for turn in raw["turns"]
            ),
        )


def load_tasks(path: Path) -> list[BenchmarkTask]:
    """Read a JSONL task file, gzipped when its name ends in `.gz`."""
    text = read_task_file(path).decode("utf-8")
    tasks = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            tasks.append(BenchmarkTask.from_dict(json.loads(line)))
        except (KeyError, ValueError, TypeError) as exc:
            # `from None` and the bare type keep a sealed task's text out of tracebacks.
            raise ValueError(f"{path}:{number}: invalid task ({type(exc).__name__})") from None
    return tasks


def read_task_file(path: Path) -> bytes:
    data = Path(path).read_bytes()
    return gzip.decompress(data) if str(path).endswith(".gz") else data


def tasks_sha256(path: Path) -> str:
    """Hash of the task text itself, so recompressing the same tasks does not change it."""
    return hashlib.sha256(read_task_file(path)).hexdigest()


def contains(needle: str, haystack: str) -> bool:
    """True when the words of `needle` appear in `haystack`, in order and unbroken."""
    wanted = tokenize(needle)
    return bool(wanted) and f" {' '.join(wanted)} " in f" {' '.join(tokenize(haystack))} "


def validate_tasks(
    tasks: Sequence[BenchmarkTask], corpora: dict[str, Path], public_questions: Iterable[str] = ()
) -> list[tuple[str, str]]:
    """(task id, problem) pairs. No problem text quotes a task, so sealed problems are safe to print."""
    problems: list[tuple[str, str]] = []
    pages: dict[Path, str | None] = {}
    public = [set(content_tokens(question)) for question in public_questions]
    seen_ids: set[str] = set()
    seen_messages: set[str] = set()

    def page(path: Path) -> str | None:
        if path not in pages:
            pages[path] = path.read_text(encoding="utf-8") if path.is_file() else None
        return pages[path]

    for task in tasks:
        found: list[str] = []
        if task.id in seen_ids:
            found.append("duplicate id")
        seen_ids.add(task.id)
        script = " / ".join(turn.message.lower().strip() for turn in task.turns)
        if script in seen_messages:
            found.append("duplicate conversation")
        seen_messages.add(script)
        if task.corpus not in corpora:
            problems.append((task.id, "unknown corpus"))
            continue
        shape = [sorted(part.answerable for part in turn.parts) for turn in task.turns]
        if shape != _SHAPES.get(task.kind):
            found.append("turns and parts do not fit the kind")
        asked = ""
        for turn in task.turns:
            asked = f"{asked}\n{turn.message}"
            for part in turn.parts:
                if part.question not in turn.message:
                    found.append("part question is not a verbatim piece of its message")
                found += _part_problems(part, asked, lambda source, root=corpora[task.corpus]: page(root / source))
                words = set(content_tokens(part.question))
                if len(words) >= 4 and any(
                    len(words & other) / len(words | other) >= MAX_PUBLIC_OVERLAP for other in public
                ):
                    found.append("question is too close to a public question")
        problems += [(task.id, problem) for problem in found]
    return problems


def _part_problems(part: TaskPart, asked: str, page) -> list[str]:
    if not part.answerable:
        return ["unanswerable part carries evidence or facts"] if part.evidence or part.facts else []
    found = []
    if not part.evidence:
        found.append("answerable part has no evidence")
    if not part.facts or not all(part.facts):
        found.append("answerable part has no facts")
    if not part.answer.strip():
        found.append("answerable part has no answer")
    for evidence in (e for main in part.evidence for e in (main, *main.alternatives)):
        text = page(evidence.source)
        if text is None:
            found.append("evidence source not found")
        elif evidence.quote not in text:
            found.append("evidence quote is not verbatim in its source")
        if len(tokenize(evidence.quote)) < MIN_QUOTE_WORDS:
            found.append(f"evidence quote is shorter than {MIN_QUOTE_WORDS} words")
    quotes = [e.quote for e in part.evidence]
    for fact in part.facts:
        if not any(contains(option, quote) for option in fact for quote in quotes):
            found.append("no wording of a fact appears in the evidence quotes")
        if any(contains(option, asked) for option in fact):
            found.append("a fact is already stated in the question")
    return found
