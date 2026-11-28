"""Explain where a pipeline loses questions, from a recorded benchmark run.

Each item already carries the first stage that lost it (see `bench.attribute`).
This module turns those labels into a table by stage, category, and
difficulty, so "quality 0.55" becomes "most misses are retrieval misses on
multi-hop questions", which says what to change next.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence

STAGES = ("ok", "retrieval", "rerank", "refused", "unsupported", "hallucinated", "error")
ADVICE = {
    "retrieval": "evidence never reached the candidate pool: try hybrid/BM25, query rewrite, or smaller chunks",
    "rerank": "evidence was a candidate but fell out of the top-k: try a cross-encoder or a larger top_k",
    "refused": "evidence reached the generator but it declined: lower the abstention threshold or improve the generator",
    "unsupported": "the answer did not cite the evidence: tighten the generator or citation guard",
    "hallucinated": "an unanswerable question was answered: raise the abstention threshold",
}


def diagnose(items: Sequence[Mapping[str, object]], examples: int = 5) -> dict[str, object]:
    stages = Counter(str(item.get("stage") or "ok") for item in items)
    by_category: dict[str, Counter[str]] = defaultdict(Counter)
    by_difficulty: dict[str, Counter[str]] = defaultdict(Counter)
    samples: dict[str, list[str]] = defaultdict(list)
    for item in items:
        stage = str(item.get("stage") or "ok")
        by_category[str(item.get("category") or "?")][stage] += 1
        by_difficulty[str(item.get("difficulty") or "?")][stage] += 1
        if stage != "ok" and len(samples[stage]) < examples:
            samples[stage].append(str(item.get("id")))
    total = len(items) or 1
    failing = [stage for stage, _ in stages.most_common() if stage != "ok"]
    return {
        "items": len(items),
        "stages": {stage: {"count": stages[stage], "share": round(stages[stage] / total, 4)} for stage in STAGES if stages[stage]},
        "by_category": {key: dict(value) for key, value in sorted(by_category.items())},
        "by_difficulty": {key: dict(value) for key, value in sorted(by_difficulty.items())},
        "examples": dict(samples),
        "next_step": ADVICE.get(failing[0], "") if failing else "no failures",
    }


def render(report: Mapping[str, object], profile: str) -> str:
    stages = report["stages"]
    assert isinstance(stages, dict)
    lines = [f"### Where `{profile}` loses questions ({report['items']} items)", "", "| Stage | Items | Share |", "| --- | ---: | ---: |"]
    for stage, row in stages.items():
        lines.append(f"| {stage} | {row['count']} | {row['share']:.1%} |")
    by_category = report["by_category"]
    assert isinstance(by_category, dict)
    shown = [stage for stage in STAGES if stage in stages]
    lines += ["", "| Category | " + " | ".join(shown) + " |", "| --- |" + " ---: |" * len(shown)]
    for category, counts in by_category.items():
        lines.append(f"| {category} | " + " | ".join(str(counts.get(stage, 0)) for stage in shown) + " |")
    lines += ["", f"**Next step:** {report['next_step']}"]
    return "\n".join(lines) + "\n"
