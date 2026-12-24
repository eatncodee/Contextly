"""Rate limits shared by every API process, when Redis is configured.

Without `REDIS_URL` each process counts for itself, so N processes allow N
times the limit.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

from contextly.config import Settings
from contextly.logs import get_logger
from contextly.resilience import TokenBucket

logger = get_logger(__name__)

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


class RedisTokenBucket:
    """`TokenBucket` kept in Redis.

    While Redis is down each process limits on its own. Refusing everyone would
    take queries down with Redis, and allowing everyone would remove the limit.
    """

    def __init__(
        self, connection, name: str, rate: float, capacity: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._take = connection.register_script(_TAKE)
        self._name = name
        self._rate = rate
        self._capacity = capacity
        self._clock = clock
        self._local = TokenBucket(rate, capacity, clock)
        self._down_until = 0.0

    def allow(self, key: str) -> bool:
        from redis.exceptions import RedisError

        if self._clock() < self._down_until:
            return self._local.allow(key)
        try:
            return bool(self._take(keys=[f"contextly:rate:{self._name}:{key}"], args=[self._rate, self._capacity]))
        except RedisError as exc:
            # Not asked again for a while, so that requests do not each wait for the timeout.
            self._down_until = self._clock() + RETRY_REDIS_SECONDS
            logger.warning("rate_limit.not_shared", error_type=type(exc).__name__)
            return self._local.allow(key)


def build_limiters(settings: Settings, **per_minute: int) -> dict[str, Limiter]:
    """One limiter per name, each allowing its number of requests a minute."""
    if not settings.redis_url:
        return {name: TokenBucket(limit / 60, limit) for name, limit in per_minute.items()}
    try:
        from redis import Redis
        from redis.backoff import NoBackoff
        from redis.retry import Retry
    except ImportError as exc:
        raise ImportError("REDIS_URL needs `uv sync --extra queue`") from exc
    connection = Redis.from_url(
        settings.redis_url, socket_connect_timeout=0.5, socket_timeout=0.5, retry=Retry(NoBackoff(), 1)
    )
    return {name: RedisTokenBucket(connection, name, limit / 60, limit) for name, limit in per_minute.items()}
