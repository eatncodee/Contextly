"""Retry, circuit breaker, budget, and rate limiting with a fake clock."""

import pytest

from contextly.resilience import (
    Budget,
    BudgetExceeded,
    CircuitBreaker,
    CircuitOpen,
    RetriesExhausted,
    RetryPolicy,
    TokenBucket,
    TransientError,
    call_with_retry,
)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_transient_errors_are_retried_then_succeed():
    calls, sleeps = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise TransientError("429")
        return "ok"

    assert call_with_retry(flaky, RetryPolicy(max_attempts=3), sleep=sleeps.append) == "ok"
    assert len(calls) == 3
    assert len(sleeps) == 2


def test_retries_are_bounded_and_permanent_errors_are_not_retried():
    def always():
        raise TransientError("503")

    with pytest.raises(RetriesExhausted, match="gave up after 2 attempts"):
        call_with_retry(always, RetryPolicy(max_attempts=2), sleep=lambda _: None)

    calls = []

    def bad_request():
        calls.append(1)
        raise ValueError("400")

    with pytest.raises(ValueError):
        call_with_retry(bad_request, RetryPolicy(max_attempts=5), sleep=lambda _: None)
    assert len(calls) == 1


def test_backoff_is_capped_full_jitter():
    policy = RetryPolicy(base_delay=1.0, max_delay=4.0)
    assert policy.delay(0, rng=lambda: 1.0) == 1.0
    assert policy.delay(5, rng=lambda: 1.0) == 4.0
    assert policy.delay(5, rng=lambda: 0.0) == 0.0


def test_breaker_opens_fails_fast_and_recovers_after_cooldown():
    clock = Clock()
    breaker = CircuitBreaker(failure_threshold=2, reset_after=10, clock=clock)

    def fail():
        raise TransientError("down")

    for _ in range(2):
        with pytest.raises(TransientError):
            breaker.call(fail)
    assert breaker.state == "open"
    with pytest.raises(CircuitOpen):
        breaker.call(lambda: "never runs")
    clock.now = 11
    assert breaker.state == "half-open"
    assert breaker.call(lambda: "ok") == "ok"
    assert breaker.state == "closed"


def test_half_open_failure_reopens_immediately():
    clock = Clock()
    breaker = CircuitBreaker(failure_threshold=1, reset_after=5, clock=clock)
    with pytest.raises(TransientError):
        breaker.call(lambda: (_ for _ in ()).throw(TransientError("x")))
    clock.now = 6
    with pytest.raises(TransientError):
        breaker.call(lambda: (_ for _ in ()).throw(TransientError("x")))
    assert breaker.state == "open"


def test_budget_blocks_a_call_that_could_exceed_it():
    budget = Budget(max_tokens=1000, max_cost_usd=0.01, input_cost_per_mtok=1.0, output_cost_per_mtok=4.0)
    budget.reserve(400, 200)
    budget.charge(400, 150)
    assert budget.tokens_used == 550
    with pytest.raises(BudgetExceeded, match="budget is 1000"):
        budget.reserve(400, 200)
    pricey = Budget(max_cost_usd=0.000001, input_cost_per_mtok=1.0)
    with pytest.raises(BudgetExceeded, match=r"\$"):
        pricey.reserve(100, 0)


def test_token_bucket_limits_per_key_and_refills():
    clock = Clock()
    bucket = TokenBucket(rate=1.0, capacity=2, clock=clock)
    assert bucket.allow("a") and bucket.allow("a")
    assert not bucket.allow("a")
    assert bucket.allow("b")
    clock.now = 1.0
    assert bucket.allow("a")


def test_caller_errors_do_not_trip_the_breaker():
    breaker = CircuitBreaker(failure_threshold=1)
    for _ in range(3):
        with pytest.raises(ValueError):
            breaker.call(lambda: (_ for _ in ()).throw(ValueError("400 bad request")))
    assert breaker.state == "closed"


def test_a_base_exception_in_the_half_open_trial_frees_the_slot():
    clock = Clock()
    breaker = CircuitBreaker(failure_threshold=1, reset_after=5, clock=clock)
    with pytest.raises(TransientError):
        breaker.call(lambda: (_ for _ in ()).throw(TransientError("x")))
    clock.now = 6

    def boom():
        raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        breaker.call(boom)
    assert breaker.call(lambda: "ok") == "ok"


def test_half_open_admits_a_single_trial_call():
    clock = Clock()
    breaker = CircuitBreaker(failure_threshold=1, reset_after=5, clock=clock)
    with pytest.raises(TransientError):
        breaker.call(lambda: (_ for _ in ()).throw(TransientError("x")))
    clock.now = 6
    seen = []

    def trial():
        with pytest.raises(CircuitOpen):
            breaker.call(lambda: "second caller")
        seen.append("trial ran")
        return "ok"

    assert breaker.call(trial) == "ok"
    assert seen == ["trial ran"]
    assert breaker.state == "closed"
