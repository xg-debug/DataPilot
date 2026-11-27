from __future__ import annotations

import logging
import math
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from functools import lru_cache
from threading import Lock
from typing import Deque, Dict, Protocol

import redis
from fastapi import status

from app.core.config import Settings, get_settings
from app.core.errors import AppError, ErrorCode

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    retry_after: int


class RateLimiter(Protocol):
    def check_and_hit(self, key: str, limit: int, window_seconds: int) -> RateLimitResult: ...


class InMemoryRateLimiter:
    """Thread-safe sliding-window in-memory rate limiter."""

    def __init__(self) -> None:
        self._buckets: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def check_and_hit(self, key: str, limit: int, window_seconds: int) -> RateLimitResult:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._buckets[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, math.ceil(bucket[0] + window_seconds - now))
                return RateLimitResult(allowed=False, retry_after=retry_after)
            bucket.append(now)
            return RateLimitResult(allowed=True, retry_after=0)


class RedisRateLimiter:
    """Redis-backed fixed-window rate limiter with atomic INCR/EXPIRE."""

    def __init__(self, redis_url: str) -> None:
        self._client = redis.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
        )

    def ping(self) -> bool:
        return bool(self._client.ping())

    def check_and_hit(self, key: str, limit: int, window_seconds: int) -> RateLimitResult:
        redis_key = f"dp:rl:{key}"
        count = int(self._client.incr(redis_key))
        if count == 1:
            self._client.expire(redis_key, window_seconds)
        if count > limit:
            ttl = int(self._client.ttl(redis_key))
            retry_after = ttl if ttl > 0 else window_seconds
            return RateLimitResult(allowed=False, retry_after=retry_after)
        return RateLimitResult(allowed=True, retry_after=0)


def build_rate_limiter(settings: Settings) -> RateLimiter:
    backend = settings.rate_limit_backend.lower()
    if backend == "memory":
        return InMemoryRateLimiter()
    if backend == "redis":
        return RedisRateLimiter(settings.redis_url)
    # "auto": prefer Redis when reachable, fall back cleanly to in-memory for local/test runs
    try:
        candidate = RedisRateLimiter(settings.redis_url)
        candidate.ping()
        return candidate
    except (redis.RedisError, OSError):
        logger.debug("Redis unavailable for rate limiter; using InMemoryRateLimiter.")
        return InMemoryRateLimiter()


@lru_cache(maxsize=1)
def _default_rate_limiter() -> RateLimiter:
    return build_rate_limiter(get_settings())


def get_rate_limiter() -> RateLimiter:
    return _default_rate_limiter()


def enforce_rate_limit(
    limiter: RateLimiter,
    scope: str,
    identifier: str,
    limit: int,
    window_seconds: int,
) -> None:
    """Check rate limit bucket and raise HTTP 429 RATE_LIMITED when exceeded."""
    result = limiter.check_and_hit(f"{scope}:{identifier}", limit=limit, window_seconds=window_seconds)
    if not result.allowed:
        raise AppError(
            code=ErrorCode.RATE_LIMITED,
            message="请求过于频繁，请稍后再试。",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            details={"retry_after": result.retry_after},
            headers={"Retry-After": str(result.retry_after)},
        )
