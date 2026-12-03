"""Polite HTTP client: minimum interval between requests, bounded retries with
exponential backoff on 429/5xx and transport errors, explicit timeouts.

It never retries 4xx responses other than 429 and never attempts to bypass
authentication or bot protection."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

import httpx

from bondcore.logging_setup import get_logger

log = get_logger("bondcore.http")


class ProviderUnavailable(Exception):
    pass


class PoliteClient:
    def __init__(self, user_agent: str, min_interval_s: float = 2.0, timeout_s: float = 45.0, max_retries: int = 3,
                 transport: httpx.BaseTransport | None = None):
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept-Language": "en"},
            timeout=timeout_s,
            follow_redirects=True,
            transport=transport,
        )
        self.min_interval_s = min_interval_s
        self.max_retries = max_retries
        self._last = 0.0
        self._lock = threading.Lock()
        self.requests_made = 0

    def _throttle(self):
        with self._lock:
            wait = self.min_interval_s - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

    def request(self, method: str, url: str, **kw) -> tuple[httpx.Response, datetime]:
        attempt = 0
        while True:
            self._throttle()
            attempt += 1
            try:
                resp = self._client.request(method, url, **kw)
                self.requests_made += 1
            except httpx.TransportError as exc:
                if attempt > self.max_retries:
                    raise ProviderUnavailable(f"{type(exc).__name__}: {exc}") from exc
                log.warning("http.retry", url=url, attempt=attempt, error=str(exc))
                time.sleep(min(2**attempt, 30))
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt > self.max_retries:
                    raise ProviderUnavailable(f"HTTP {resp.status_code} from {url}")
                retry_after = resp.headers.get("Retry-After")
                delay = float(retry_after) if retry_after and retry_after.isdigit() else min(2**attempt, 30)
                log.warning("http.retry", url=url, attempt=attempt, status=resp.status_code, delay=delay)
                time.sleep(delay)
                continue
            if resp.status_code >= 400:
                raise ProviderUnavailable(f"HTTP {resp.status_code} from {url}")
            return resp, datetime.now(timezone.utc)

    def get(self, url: str, **kw):
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw):
        return self.request("POST", url, **kw)

    def close(self):
        self._client.close()
