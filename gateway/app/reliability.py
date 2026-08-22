"""
Reliability primitives: response caching + a per-backend circuit breaker.

These exist to answer the JD's "highly reliable, available" half, not just
the "handle millions of calls" half. A gateway that forwards every request
straight to a failing backend just amplifies the outage; these two pieces
stop that.
"""
import time
import json
from enum import Enum

import redis.asyncio as aioredis

from .config import settings


class Cache:
    """Simple GET-response cache. Only cache reads -- never cache
    POST/PUT/DELETE, since those mutate state and a stale cached response
    would silently lie to the caller."""

    def __init__(self, redis_client: aioredis.Redis):
        self._redis = redis_client

    @staticmethod
    def _key(service: str, path: str) -> str:
        return f"cache:{service}:{path}"

    async def get(self, service: str, path: str) -> dict | None:
        raw = await self._redis.get(self._key(service, path))
        return json.loads(raw) if raw else None

    async def set(self, service: str, path: str, payload: dict) -> None:
        await self._redis.set(
            self._key(service, path),
            json.dumps(payload),
            ex=settings.cache_ttl_seconds,
        )


class CircuitState(str, Enum):
    CLOSED = "closed"      # normal operation
    OPEN = "open"          # backend is failing, reject fast, don't call it
    HALF_OPEN = "half_open"  # cooldown elapsed, let one probe request through


class CircuitBreaker:
    """
    In-process circuit breaker, one instance per backend service per
    gateway replica. Deliberately NOT shared via Redis: each replica
    tripping independently is fine here, and avoids adding a Redis
    round-trip to the hot path just to check breaker state.
    """

    def __init__(self, failure_threshold: int, cooldown_seconds: int):
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._failures = 0
        self._state = CircuitState.CLOSED
        self._opened_at: float | None = None

    @property
    def state(self) -> CircuitState:
        if self._state == CircuitState.OPEN and self._opened_at is not None:
            if time.time() - self._opened_at >= self.cooldown_seconds:
                self._state = CircuitState.HALF_OPEN
        return self._state

    def allow_request(self) -> bool:
        return self.state in (CircuitState.CLOSED, CircuitState.HALF_OPEN)

    def record_success(self) -> None:
        self._failures = 0
        self._state = CircuitState.CLOSED
        self._opened_at = None

    def record_failure(self) -> None:
        self._failures += 1
        if self._state == CircuitState.HALF_OPEN or self._failures >= self.failure_threshold:
            self._state = CircuitState.OPEN
            self._opened_at = time.time()


class BreakerRegistry:
    """One CircuitBreaker per backend name, created lazily."""

    def __init__(self):
        self._breakers: dict[str, CircuitBreaker] = {}

    def get(self, backend_name: str) -> CircuitBreaker:
        if backend_name not in self._breakers:
            self._breakers[backend_name] = CircuitBreaker(
                failure_threshold=settings.cb_failure_threshold,
                cooldown_seconds=settings.cb_cooldown_seconds,
            )
        return self._breakers[backend_name]
