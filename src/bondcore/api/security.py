"""Authentication (API keys), role-based authorisation and rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from dataclasses import dataclass

from bondcore.marketdata.providers import PERMISSIONS


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


@dataclass(frozen=True)
class Principal:
    name: str
    role: str
    auth: str = "api_key"  # api_key | session | anonymous
    session_id: int | None = None

    @property
    def permissions(self) -> set[str]:
        return set(PERMISSIONS.get(self.role, []))

    def can(self, perm: str) -> bool:
        return perm in self.permissions


ANONYMOUS = Principal("anonymous", "viewer", auth="anonymous")


def constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


class TokenBucketLimiter:
    """In-process token bucket per client key. For multi-process deployments
    replace with a shared store (documented in SECURITY.md)."""

    def __init__(self, per_minute: int, burst: int):
        self.rate = per_minute / 60.0
        self.burst = float(burst)
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, float]:
        now = time.monotonic()
        with self._lock:
            tokens, last = self._buckets.get(key, (self.burst, now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            if tokens >= 1.0:
                self._buckets[key] = (tokens - 1.0, now)
                return True, 0.0
            self._buckets[key] = (tokens, now)
            return False, (1.0 - tokens) / self.rate if self.rate > 0 else 60.0
