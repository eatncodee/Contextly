"""Rate limits shared by every API process, when Redis is configured.

Without `REDIS_URL` each process counts for itself, so N processes allow N
times the limit.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Protocol

from contextly.config import Settings
from contextly.logs import get_logger
from contextly.resilience import TokenBucket

logger = get_logger(__name__)

# Every request waits for this check, so a slow Redis counts as a missing one.
REDIS_TIMEOUT_SECONDS = 0.1
RETRY_REDIS_SECONDS = 5.0

# One atomic step on Redis's own clock, because API hosts may disagree about the time.
_TAKE = """
local now = redis.call('TIME')
now = tonumber(now[1]) + tonumber(now[2]) / 1000000
local rate, capacity = tonumber(ARGV[1]), tonumber(ARGV[2])
local saved = redis.call('HMGET', KEYS[1], 'tokens', 'at')
local tokens, at = tonumber(saved[1]) or capacity, tonumber(saved[2]) or now
tokens = math.min(capacity, tokens + math.max(0, now - at) * rate)
local allowed = tokens >= 1
if allowed then tokens = tokens - 1 end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'at', string.format('%.6f', now))
redis.call('PEXPIRE', KEYS[1], math.ceil(capacity / rate * 1000) + 1000)
return allowed and 1 or 0
"""


class Limiter(Protocol):
    def allow(self, key: str) -> bool:
        ...


class _Outage:
    """Whether Redis is worth asking, shared by every limiter on one connection.

    After a failure one request at a time finds out if Redis is back, so an
    outage costs one timeout every few seconds and not one per request.
    """

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._ask_after = 0.0
        self._down = False
        self._lock = threading.Lock()

    def may_ask(self) -> bool:
        with self._lock:
            if not self._down:
                return True
            if self._clock() < self._ask_after:
                return False
            self._ask_after = self._clock() + RETRY_REDIS_SECONDS
            return True

    def report(self, failed: bool) -> None:
        with self._lock:
            self._down = failed
            if failed:
                self._ask_after = self._clock() + RETRY_REDIS_SECONDS


class RedisTokenBucket:
    """`TokenBucket` kept in Redis.

    While Redis is down each process limits on its own. Refusing everyone would
    take queries down with Redis, and allowing everyone would remove the limit.
    """

    def __init__(
        self,
        take: Callable[..., int],
        name: str,
        rate: float,
        capacity: int,
        outage: _Outage,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._take = take
        self._name = name
        self._rate = rate
        self._capacity = capacity
        self._outage = outage
        self._local = TokenBucket(rate, capacity, clock)

    def allow(self, key: str) -> bool:
        from redis.exceptions import RedisError

        if not self._outage.may_ask():
            return self._local.allow(key)
        try:
            allowed = bool(self._take(keys=[f"contextly:rate:{self._name}:{key}"], args=[self._rate, self._capacity]))
        except RedisError as exc:
            self._outage.report(failed=True)
            logger.warning("rate_limit.not_shared", error_type=type(exc).__name__)
            return self._local.allow(key)
        self._outage.report(failed=False)
        return allowed


def build_limiters(
    settings: Settings, clock: Callable[[], float] = time.monotonic, **per_minute: int
) -> dict[str, Limiter]:
    """One limiter per name, each allowing its number of requests a minute."""
    if not settings.redis_url or min(per_minute.values()) <= 0:  # a limit of 0 refuses everyone and shares nothing
        return {name: TokenBucket(limit / 60, limit, clock) for name, limit in per_minute.items()}
    try:
        from redis.backoff import NoBackoff
        from redis.exceptions import ConnectionError as RedisConnectionError
        from redis.retry import Retry

        from contextly.redis_client import connect
    except ImportError as exc:
        raise ImportError("REDIS_URL needs `uv sync --extra queue`") from exc
    connection = connect(
        settings.redis_url,
        socket_connect_timeout=REDIS_TIMEOUT_SECONDS,
        socket_timeout=REDIS_TIMEOUT_SECONDS,
        # Replaces a connection Redis closed. Never after a timeout: the first try may have taken a token.
        retry=Retry(NoBackoff(), 1, supported_errors=(RedisConnectionError,)),
    )
    take, outage = connection.register_script(_TAKE), _Outage(clock)
    return {name: RedisTokenBucket(take, name, limit / 60, limit, outage, clock) for name, limit in per_minute.items()}
