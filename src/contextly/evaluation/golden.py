"""The golden evaluation set: questions with gold answers and verbatim evidence.

Evidence is a `(source, quote)` pair, not a chunk id, so the same set scores
every chunker. `validate` proves each quote is an exact substring of its
source file, which is what makes the set trustworthy.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Evidence:
    """A verbatim quote that answers the question, plus other places that state the same fact."""

    source: str
    quote: str
    alternatives: tuple[Evidence, ...] = ()

    @classmethod
    def from_dict(cls, raw: dict) -> Evidence:
        return cls(
            source=str(raw["source"]),
            quote=str(raw["quote"]),
            alternatives=tuple(cls.from_dict(alt) for alt in raw.get("alternatives") or []),
        )


@dataclass(frozen=True)
class GoldenItem:
    id: str
    question: str
    answerable: bool
    answer: str = ""
    evidence: tuple[Evidence, ...] = ()
    category: str = ""
    difficulty: str = ""
    filters: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict) -> GoldenItem:
        return cls(
            id=str(raw["id"]),
            question=str(raw["question"]),
            answerable=bool(raw["answerable"]),
            answer=str(raw.get("answer") or ""),
            evidence=tuple(Evidence.from_dict(e) for e in raw.get("evidence") or []),
            category=str(raw.get("category") or ""),
            difficulty=str(raw.get("difficulty") or ""),
            filters={str(k): str(v) for k, v in (raw.get("filters") or {}).items()},
        )


def load_golden(path: Path) -> list[GoldenItem]:
    items: list[GoldenItem] = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            items.append(GoldenItem.from_dict(json.loads(line)))
        except (KeyError, ValueError, TypeError) as exc:
            raise ValueError(f"{path}:{number}: invalid golden item: {exc}") from exc
    ids = [item.id for item in items]
    duplicates = sorted({item_id for item_id in ids if ids.count(item_id) > 1})
    if duplicates:
        raise ValueError(f"{path}: duplicate ids {', '.join(duplicates)}")
    return items


def validate(items: list[GoldenItem], corpus: Path) -> list[str]:
    """Problems that make an item unusable. Empty means the set is sound."""
    problems: list[str] = []
    cache: dict[str, str | None] = {}
    for item in items:
        if item.answerable and not item.evidence:
            problems.append(f"{item.id}: answerable but has no evidence")
        if not item.answerable and item.evidence:
            problems.append(f"{item.id}: unanswerable but has evidence")
        if item.answerable and not item.answer.strip():
            problems.append(f"{item.id}: answerable but has no gold answer")
        for evidence in (e for main in item.evidence for e in (main, *main.alternatives)):
            if evidence.source not in cache:
                file = corpus / evidence.source
                cache[evidence.source] = file.read_text(encoding="utf-8") if file.is_file() else None
            text = cache[evidence.source]
            if text is None:
                problems.append(f"{item.id}: source not found: {evidence.source}")
            elif evidence.quote not in text:
                problems.append(f"{item.id}: quote not in {evidence.source}: {evidence.quote[:60]!r}")
    return problems


def dataset_fingerprint(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:12]


def stable_split(
    items: list[GoldenItem], test_fraction: float = 0.25, salt: str = "contextly"
) -> tuple[list[GoldenItem], list[GoldenItem]]:
    """Dev/test split that never changes for a given item id and salt.

    Within each (answerable, category) stratum items are ordered by a salted
    hash of their id and the first `test_fraction` go to test, so both halves
    keep the category mix and adding an item never moves another one.
    """
    strata: dict[tuple[bool, str], list[GoldenItem]] = {}
    for item in items:
        strata.setdefault((item.answerable, item.category), []).append(item)
    dev: list[GoldenItem] = []
    test: list[GoldenItem] = []
    for group in strata.values():
        ordered = sorted(group, key=lambda item: _salted(salt, item.id))
        cut = round(len(ordered) * test_fraction)
        test.extend(ordered[:cut])
        dev.extend(ordered[cut:])
    return sorted(dev, key=lambda i: _salted(salt, i.id)), sorted(test, key=lambda i: _salted(salt, i.id))


def _salted(salt: str, text: str) -> str:
    return hashlib.sha256(f"{salt}:{text}".encode()).hexdigest()
