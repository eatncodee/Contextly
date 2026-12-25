"""How every part of the project connects to Redis. Needs the `queue` extra."""

from __future__ import annotations

from typing import Any

from redis import Redis


def connect(url: str, **options: Any) -> Redis:
    try:
        return Redis.from_url(url, **options)
    except ValueError:
        raise ValueError("REDIS_URL is not a valid Redis address") from None  # the message can quote the password
