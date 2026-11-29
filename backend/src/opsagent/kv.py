"""Redis (Upstash REST in prod, the serverless-redis-http emulator locally)."""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from upstash_redis import Redis

from opsagent.config import get_settings

PREFIX = "opsagent:"


@lru_cache
def redis() -> Redis:
    s = get_settings()
    return Redis(url=s.upstash_redis_rest_url, token=s.upstash_redis_rest_token, rest_retries=1, rest_retry_interval=0.3)


def k(*parts: str) -> str:
    return PREFIX + ":".join(parts)


class LockBusy(Exception):
    pass


_RELEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end
"""


@contextmanager
def lock(name: str, ttl_ms: int = 30_000, wait_ms: int = 0) -> Iterator[str]:
    """SET NX PX lock with an owner token, released only by its owner."""
    key, token = k("lock", name), uuid.uuid4().hex
    deadline = time.monotonic() + wait_ms / 1000
    while True:
        if redis().set(key, token, nx=True, px=ttl_ms):
            break
        if time.monotonic() >= deadline:
            raise LockBusy(name)
        time.sleep(0.15)
    try:
        yield token
    finally:
        try:
            redis().eval(_RELEASE, keys=[key], args=[token])
        except Exception:  # lock expires on its own
            pass


def incr_window(name: str, window_s: int) -> int:
    key = k("rl", name, str(int(time.time() // window_s)))
    n = redis().incr(key)
    if n == 1:
        redis().expire(key, window_s + 5)
    return int(n)
