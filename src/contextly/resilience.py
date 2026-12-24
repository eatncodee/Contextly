"""Failure handling for calls that leave the process.

- `RetryPolicy` and `call_with_retry`: bounded retries with exponential
  backoff and full jitter, only for errors marked transient.
- `CircuitBreaker`: after repeated failures, fail fast for a cool-down period
  instead of piling requests onto a struggling dependency.
- `Budget`: a per-request ceiling on tokens and cost, checked before each
  call. A request that would exceed it raises `BudgetExceeded`.
- `TokenBucket`: request rate limiting per caller.

Time and sleep are injectable so every behavior is tested without waiting.
"""

from __future__ import annotations

import random
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

from contextly.logs import get_logger

logger = get_logger(__name__)


class TransientError(RuntimeError):
    """A failure worth retrying: rate limit, timeout, or 5xx."""


class RetriesExhausted(RuntimeError):
    def __init__(self, attempts: int, last: BaseException) -> None:
        super().__init__(f"gave up after {attempts} attempts: {type(last).__name__}: {last}")
        self.attempts = attempts
        self.last = last


class CircuitOpen(RuntimeError):
    pass


class BudgetExceeded(RuntimeError):
    pass


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0

    def delay(self, attempt: int, rng: Callable[[], float] = random.random) -> float:
        """Full jitter: uniform in [0, min(max_delay, base * 2**attempt)]."""
        return rng() * min(self.max_delay, self.base_delay * (2**attempt))


def call_with_retry[T](
    fn: Callable[[], T],
    policy: RetryPolicy,
    is_transient: Callable[[BaseException], bool] = lambda exc: isinstance(exc, TransientError),
    sleep: Callable[[float], None] = time.sleep,
    on_retry: Callable[[int, BaseException], None] | None = None,
) -> T:
    last: BaseException | None = None
    for attempt in range(policy.max_attempts):
        try:
            return fn()
        except Exception as exc:
            if not is_transient(exc):
                raise
            last = exc
            if attempt + 1 < policy.max_attempts:
                if on_retry:
                    on_retry(attempt + 1, exc)
                sleep(policy.delay(attempt))
    assert last is not None
    raise RetriesExhausted(policy.max_attempts, last)


class CircuitBreaker:
    """Closed → open after `failure_threshold` consecutive failures → half-open after `reset_after` seconds.

    In half-open state exactly one trial call is allowed while others fail
    fast; success closes the circuit, failure opens it again. Only errors
    for which `counts` is true trip the breaker: a malformed request is the
    caller's fault, not a sign the dependency is down.
    """

    def __init__(
        self,
        failure_threshold: int = 5,
        reset_after: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        counts: Callable[[BaseException], bool] = lambda exc: isinstance(exc, TransientError),
    ) -> None:
        self.failure_threshold = failure_threshold
        self.reset_after = reset_after
        self._clock = clock
        self._counts = counts
        self._failures = 0
        self._opened_at: float | None = None
        self._trial_in_flight = False
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        with self._lock:
            return self._state()

    def _state(self) -> str:
        if self._opened_at is None:
            return "closed"
        if self._clock() - self._opened_at >= self.reset_after:
            return "half-open"
        return "open"

    def call[T](self, fn: Callable[[], T]) -> T:
        with self._lock:
            state = self._state()
            if state == "open" or (state == "half-open" and self._trial_in_flight):
                raise CircuitOpen(f"circuit open; retry after {self.reset_after:.0f}s cool-down")
            trial = state == "half-open"
            if trial:
                self._trial_in_flight = True
        if trial:
            logger.info("breaker.half_open")
        opened = False
        try:
            result = fn()
        except BaseException as exc:
            with self._lock:
                self._trial_in_flight = False
                if self._counts(exc):
                    self._failures += 1
                    if self._failures >= self.failure_threshold or trial:
                        opened = self._opened_at is None or trial
                        self._opened_at = self._clock()
                elif trial:
                    self._opened_at = None
                    self._failures = 0
            if opened:
                logger.warning("breaker.opened", error_type=type(exc).__name__)
            elif trial:
                logger.info("breaker.closed")
            raise
        with self._lock:
            self._trial_in_flight = False
            self._failures = 0
            self._opened_at = None
        if trial:
            logger.info("breaker.closed")
        return result


@dataclass
class Budget:
    """Token and cost ceiling for one request. `None` means unlimited."""

    max_tokens: int | None = None
    max_cost_usd: float | None = None
    input_cost_per_mtok: float = 0.0
    output_cost_per_mtok: float = 0.0
    tokens_used: int = 0
    cost_usd: float = 0.0
    calls: list[dict[str, float]] = field(default_factory=list)

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        return (input_tokens * self.input_cost_per_mtok + output_tokens * self.output_cost_per_mtok) / 1_000_000

    def reserve(self, input_tokens: int, max_output_tokens: int) -> None:
        """Raise before a call that could push the request past its budget."""
        tokens = self.tokens_used + input_tokens + max_output_tokens
        if self.max_tokens is not None and tokens > self.max_tokens:
            raise BudgetExceeded(f"request would use up to {tokens} tokens; budget is {self.max_tokens}")
        cost = self.cost_usd + self.cost(input_tokens, max_output_tokens)
        if self.max_cost_usd is not None and cost > self.max_cost_usd:
            raise BudgetExceeded(f"request could cost ${cost:.5f}; budget is ${self.max_cost_usd:.5f}")

    def charge(self, input_tokens: int, output_tokens: int) -> None:
        self.tokens_used += input_tokens + output_tokens
        spent = self.cost(input_tokens, output_tokens)
        self.cost_usd += spent
        self.calls.append({"input_tokens": input_tokens, "output_tokens": output_tokens, "cost_usd": spent})


class TokenBucket:
    """`rate` requests per second, bursts up to `capacity`, tracked per key.

    At most `max_keys` buckets are kept; the least recently seen is evicted,
    so a caller inventing keys cannot grow memory without bound.
    """

    def __init__(
        self, rate: float, capacity: int, clock: Callable[[], float] = time.monotonic, max_keys: int = 10_000
    ) -> None:
        self.rate = rate
        self.capacity = capacity
        self.max_keys = max_keys
        self._clock = clock
        self._state: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        with self._lock:
            now = self._clock()
            tokens, last = self._state.get(key, (float(self.capacity), now))
            tokens = min(float(self.capacity), tokens + (now - last) * self.rate)
            allowed = tokens >= 1.0
            self._state[key] = (tokens - 1.0 if allowed else tokens, now)
            self._state.move_to_end(key)
            while len(self._state) > self.max_keys:
                self._state.popitem(last=False)
            return allowed


def estimate_tokens(text: str) -> int:
    """About four characters per token for English, which is what budgets need."""
    return max(1, len(text) // 4)
