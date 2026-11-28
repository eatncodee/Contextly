"""The CI quality gate: compare a fresh benchmark against the committed baseline.

Each gated metric has a direction. A pull request fails when any metric moves
the wrong way by more than the tolerance. Improvements pass and are shown,
and `--update-baseline` records them deliberately in the same PR.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

HIGHER_IS_BETTER = (
    "quality",
    "hit@k",
    "recall@k",
    "mrr@k",
    "ndcg@k",
    "citation_support",
    "answer_f1",
    "refusal_accuracy",
)
LOWER_IS_BETTER = ("false_refusal_rate", "error_rate")


@dataclass(frozen=True)
class Check:
    metric: str
    baseline: float
    current: float
    regressed: bool

    @property
    def delta(self) -> float:
        return self.current - self.baseline


def compare(baseline: Mapping[str, float], current: Mapping[str, float], tolerance: float) -> list[Check]:
    """One check per gated metric in the baseline. A metric the current run lost is a regression."""
    checks: list[Check] = []
    for metric in (*HIGHER_IS_BETTER, *LOWER_IS_BETTER):
        if metric not in baseline:
            continue
        if metric not in current:
            checks.append(Check(metric, float(baseline[metric]), float("nan"), regressed=True))
            continue
        before, after = float(baseline[metric]), float(current[metric])
        worse = (before - after) if metric in HIGHER_IS_BETTER else (after - before)
        checks.append(Check(metric, before, after, regressed=worse > tolerance + 1e-9))
    return checks


def render(checks: list[Check], profile: str, tolerance: float) -> str:
    failed = [check for check in checks if check.regressed]
    status = "❌ Quality regressed" if failed else "✅ Quality gate passed"
    lines = [
        f"### {status}",
        "",
        f"Profile `{profile}` on the golden set. Tolerance ±{tolerance:.3f}.",
        "",
        "| Metric | Baseline | This PR | Δ | |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for check in checks:
        mark = "regressed" if check.regressed else ("improved" if _better(check) else "")
        lines.append(
            f"| {check.metric} | {check.baseline:.4f} | {check.current:.4f} | {check.delta:+.4f} | {mark} |"
        )
    if failed:
        lines += ["", "Fix the regression, or run `contextly gate --update-baseline` if the trade-off is intended."]
    return "\n".join(lines) + "\n"


def _better(check: Check) -> bool:
    if abs(check.delta) < 1e-9:
        return False
    return check.delta > 0 if check.metric in HIGHER_IS_BETTER else check.delta < 0
