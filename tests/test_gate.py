"""The gate fails on regressions beyond tolerance in either metric direction."""

from contextly.gate import compare, render

BASE = {"quality": 0.60, "recall@k": 0.70, "false_refusal_rate": 0.10, "error_rate": 0.0}


def test_small_noise_passes_and_improvements_are_marked():
    checks = compare(BASE, {**BASE, "quality": 0.59, "recall@k": 0.75}, tolerance=0.02)
    assert not any(check.regressed for check in checks)
    assert "improved" in render(checks, "ci", 0.02)
    assert "passed" in render(checks, "ci", 0.02)


def test_drop_in_a_higher_is_better_metric_fails():
    checks = compare(BASE, {**BASE, "recall@k": 0.60}, tolerance=0.02)
    assert [check.metric for check in checks if check.regressed] == ["recall@k"]
    assert "regressed" in render(checks, "ci", 0.02)


def test_rise_in_a_lower_is_better_metric_fails():
    checks = compare(BASE, {**BASE, "false_refusal_rate": 0.20}, tolerance=0.02)
    assert [check.metric for check in checks if check.regressed] == ["false_refusal_rate"]


def test_a_metric_only_the_current_run_reports_is_not_gated():
    assert compare({}, {"recall@k": 1.0}, 0.0) == []


def test_a_metric_missing_from_the_current_run_is_a_regression():
    checks = compare({"quality": 0.5, "recall@k": 0.6}, {"quality": 0.5}, tolerance=0.02)
    assert [check.metric for check in checks if check.regressed] == ["recall@k"]
