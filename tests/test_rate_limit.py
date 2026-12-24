"""The shared rate limiter against real Redis, and without it."""

import json
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from contextly.config import Settings
from contextly.interfaces.api import create_app
from contextly.rate_limit import RETRY_REDIS_SECONDS, build_limiters
from contextly.resilience import TokenBucket

needs_redis = pytest.mark.skipif(not os.environ.get("REDIS_URL"), reason="REDIS_URL is not set")


def _shared(limit: int, name: str, url: str | None = None):
    return build_limiters(Settings(redis_url=url or os.environ["REDIS_URL"]), **{name: limit})[name]


def test_without_redis_each_process_counts_for_itself():
    assert isinstance(build_limiters(Settings(), requests=5)["requests"], TokenBucket)


@needs_redis
def test_two_processes_share_one_limit_under_load():
    name = f"t{uuid.uuid4().hex[:8]}"
    limiters = [_shared(30, name) for _ in range(2)]
    start = threading.Barrier(8)

    def hammer(turn: int) -> int:
        start.wait()
        return sum(limiters[turn % 2].allow("k") for _ in range(20))

    with ThreadPoolExecutor(8) as pool:
        allowed = sum(pool.map(hammer, range(8)))
    assert 30 <= allowed <= 32  # half a token refills each second
    assert limiters[0].allow("someone else")


@needs_redis
def test_tokens_refill_and_idle_callers_are_forgotten():
    name = f"t{uuid.uuid4().hex[:8]}"
    limiter = _shared(600, name)
    assert sum(limiter.allow("k") for _ in range(700)) >= 600
    threading.Event().wait(0.3)
    assert limiter.allow("k")
    from redis import Redis

    assert 0 < Redis.from_url(os.environ["REDIS_URL"]).ttl(f"contextly:rate:{name}:k") <= 62


def test_without_a_reachable_redis_the_limit_still_holds():
    pytest.importorskip("redis")
    limiter = _shared(3, "down", "redis://127.0.0.1:1/0")
    now = [1000.0]
    limiter._clock = limiter._local._clock = lambda: now[0]
    calls = []
    take = limiter._take
    limiter._take = lambda **kwargs: calls.append(1) or take(**kwargs)
    assert [limiter.allow("k") for _ in range(4)] == [True, True, True, False]
    assert len(calls) == 1  # one request finds out, the rest do not wait
    now[0] += RETRY_REDIS_SECONDS + 1
    limiter.allow("k")
    assert len(calls) == 2


@needs_redis
def test_two_api_processes_share_a_keys_limit(tmp_path):
    key = f"key-{uuid.uuid4().hex}"
    keys = tmp_path / "keys.json"
    keys.write_text(json.dumps({key: {"tenant": "acme", "write": True}}), encoding="utf-8")
    apis = [
        TestClient(
            create_app(
                Settings(
                    embedding_provider="local-hash", vector_store="chroma", chroma_path=tmp_path / f"c{number}",
                    api_keys_file=keys, rate_limit_per_minute=6, redis_url=os.environ["REDIS_URL"],
                )
            )
        )
        for number in range(2)
    ]
    codes = [apis[turn % 2].get("/documents", headers={"x-api-key": key}).status_code for turn in range(8)]
    assert codes == [200] * 6 + [429] * 2
