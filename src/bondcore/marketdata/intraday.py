"""Intraday / real-time market-data integration (Mode B).

BondCore has **no authorised intraday data source configured**. This module
implements the provider-independent machinery so that a licensed provider can
be connected by writing one adapter, without touching the pricing engine:

* ``IntradayProvider``     - adapter interface (poll or stream)
* ``RestPollingProvider``  - generic authenticated JSON polling adapter
* ``UnconfiguredProvider`` - truthful placeholder: health UNCONFIGURED, no data
* ``IntradayProcessor``    - validation, duplicate-event handling, timestamp
  ordering, freshness classification, persistence hook and revaluation hook
* ``ConnectionSupervisor`` - health checks, retry with exponential backoff,
  rate limiting, failure notifications and graceful fallback

Nothing here fabricates quotes. The unit tests exercise it with an explicit
in-memory test provider that is never registered in the application.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Callable, Protocol

import httpx

from .freshness import Freshness, classify


@dataclass(frozen=True)
class IntradayQuote:
    provider_code: str
    instrument_ref: str
    event_id: str
    quote_ts: datetime  # provider's timestamp of the observation
    price: Decimal | None = None  # clean price per 100
    yield_: Decimal | None = None  # decimal yield
    bid: Decimal | None = None
    ask: Decimal | None = None


class IntradayProvider(Protocol):
    code: str
    realtime: bool

    def configured(self) -> bool: ...

    def poll(self) -> list[IntradayQuote]: ...

    def health(self) -> tuple[str, str]: ...


class UnconfiguredProvider:
    code = "INTRADAY"
    realtime = False

    def configured(self) -> bool:
        return False

    def poll(self) -> list[IntradayQuote]:
        raise RuntimeError("No authorised intraday provider configured")

    def health(self) -> tuple[str, str]:
        return "UNCONFIGURED", "No intraday provider credentials/subscription configured (BONDCORE_INTRADAY_*)."


class RestPollingProvider:
    """Generic adapter for an authorised REST endpoint returning JSON:
    ``[{"instrument": str, "event_id": str, "ts": ISO-8601, "price"?: num, "yield"?: num, "bid"?: num, "ask"?: num}]``.
    A real provider normally needs a small mapping layer on top of this."""

    def __init__(self, code: str, endpoint: str, api_key: str, realtime: bool, timeout_s: float = 10.0,
                 transport: httpx.BaseTransport | None = None):
        self.code = code
        self.endpoint = endpoint
        self.realtime = realtime
        self._client = httpx.Client(timeout=timeout_s, headers={"Authorization": f"Bearer {api_key}"}, transport=transport)

    def configured(self) -> bool:
        return True

    def poll(self) -> list[IntradayQuote]:
        r = self._client.get(self.endpoint)
        if r.status_code == 429:
            raise RateLimited(float(r.headers.get("Retry-After", "5")))
        r.raise_for_status()
        out = []
        for item in r.json():
            out.append(IntradayQuote(
                provider_code=self.code, instrument_ref=str(item["instrument"]), event_id=str(item["event_id"]),
                quote_ts=datetime.fromisoformat(item["ts"]),
                price=Decimal(str(item["price"])) if item.get("price") is not None else None,
                yield_=Decimal(str(item["yield"])) if item.get("yield") is not None else None,
                bid=Decimal(str(item["bid"])) if item.get("bid") is not None else None,
                ask=Decimal(str(item["ask"])) if item.get("ask") is not None else None,
            ))
        return out

    def health(self) -> tuple[str, str]:
        try:
            self.poll()
            return "UP", "poll succeeded"
        except Exception as exc:  # noqa: BLE001 - health check reports any failure
            return "DOWN", f"{type(exc).__name__}: {exc}"


class RateLimited(Exception):
    def __init__(self, retry_after: float):
        super().__init__(f"rate limited, retry after {retry_after}s")
        self.retry_after = retry_after


@dataclass
class ProcessStats:
    received: int = 0
    accepted: int = 0
    duplicates: int = 0
    out_of_order: int = 0
    invalid: int = 0
    revalued: int = 0


@dataclass
class ProcessedQuote:
    quote: IntradayQuote
    freshness: Freshness
    status: str  # ACCEPTED / DUPLICATE / OUT_OF_ORDER / INVALID
    reason: str = ""


class IntradayProcessor:
    """Stateful, provider-agnostic quote processing."""

    def __init__(self, provider_realtime: bool, persist: Callable[[IntradayQuote, Freshness], None] | None = None,
                 revalue: Callable[[IntradayQuote], None] | None = None, live_max_age_s: float = 15,
                 delayed_max_age_s: float = 1200, dedupe_capacity: int = 100_000,
                 now: Callable[[], datetime] | None = None):
        self.provider_realtime = provider_realtime
        self.persist = persist
        self.revalue = revalue
        self.live_max_age_s = live_max_age_s
        self.delayed_max_age_s = delayed_max_age_s
        self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._cap = dedupe_capacity
        self._last_ts: dict[str, datetime] = {}
        self.stats = ProcessStats()
        self._now = now or (lambda: datetime.now(timezone.utc))

    def _validate(self, q: IntradayQuote) -> str | None:
        if q.price is None and q.yield_ is None:
            return "quote has neither price nor yield"
        if q.price is not None and not (Decimal(0) < q.price < Decimal(1000)):
            return f"price {q.price} out of range"
        if q.yield_ is not None and not (Decimal("-0.05") < q.yield_ < Decimal("0.5")):
            return f"yield {q.yield_} out of range"
        if q.bid is not None and q.ask is not None and q.bid > q.ask:
            return "crossed quote (bid > ask)"
        if q.quote_ts.tzinfo is None:
            return "timestamp without timezone"
        if q.quote_ts > self._now() + timedelta(seconds=5):
            return "timestamp in the future"
        return None

    def process(self, quotes: list[IntradayQuote]) -> list[ProcessedQuote]:
        out = []
        # order by event time; a timestamp without a timezone is ordered as UTC here and then rejected
        # as INVALID below, instead of making the whole batch fail on a naive/aware comparison
        for q in sorted(quotes, key=lambda x: x.quote_ts if x.quote_ts.tzinfo else x.quote_ts.replace(tzinfo=timezone.utc)):
            self.stats.received += 1
            key = (q.provider_code, q.event_id)
            if key in self._seen:
                self.stats.duplicates += 1
                out.append(ProcessedQuote(q, Freshness.HISTORICAL, "DUPLICATE", "event already processed"))
                continue
            err = self._validate(q)
            if err:
                self.stats.invalid += 1
                out.append(ProcessedQuote(q, Freshness.UNAVAILABLE, "INVALID", err))
                continue
            last = self._last_ts.get(q.instrument_ref)
            if last is not None and q.quote_ts < last:
                self.stats.out_of_order += 1
                out.append(ProcessedQuote(q, Freshness.HISTORICAL, "OUT_OF_ORDER", f"older than last accepted {last.isoformat()}"))
                self._remember(key)
                continue
            fr = classify(data_category="INTRADAY", observed_at=q.quote_ts, provider_realtime=self.provider_realtime,
                          expected_max_age_hours=1, now=self._now(), live_max_age_s=self.live_max_age_s,
                          delayed_max_age_s=self.delayed_max_age_s)
            self._remember(key)
            self._last_ts[q.instrument_ref] = q.quote_ts
            self.stats.accepted += 1
            if self.persist:
                self.persist(q, fr)
            if self.revalue and fr in (Freshness.LIVE, Freshness.DELAYED):
                self.revalue(q)
                self.stats.revalued += 1
            out.append(ProcessedQuote(q, fr, "ACCEPTED"))
        return out

    def _remember(self, key):
        self._seen[key] = None
        if len(self._seen) > self._cap:
            self._seen.popitem(last=False)


@dataclass
class SupervisorState:
    status: str = "UNCONFIGURED"
    consecutive_failures: int = 0
    last_success: datetime | None = None
    last_error: str | None = None
    next_attempt_at: float = 0.0
    notifications: list[str] = field(default_factory=list)


class ConnectionSupervisor:
    """Runs one poll cycle at a time with retry/backoff and rate limiting.
    ``tick()`` is called by a scheduler loop; it never raises."""

    def __init__(self, provider: IntradayProvider, processor: IntradayProcessor, min_interval_s: float = 5.0,
                 max_backoff_s: float = 300.0, failure_threshold: int = 3, clock: Callable[[], float] = time.monotonic,
                 notify: Callable[[str], None] | None = None):
        self.provider = provider
        self.processor = processor
        self.min_interval_s = min_interval_s
        self.max_backoff_s = max_backoff_s
        self.failure_threshold = failure_threshold
        self.clock = clock
        self.notify = notify or (lambda msg: None)
        self.state = SupervisorState(status="UNCONFIGURED" if not provider.configured() else "STARTING")

    def tick(self) -> list[ProcessedQuote]:
        if not self.provider.configured():
            self.state.status = "UNCONFIGURED"
            return []
        now = self.clock()
        if now < self.state.next_attempt_at:
            return []
        try:
            quotes = self.provider.poll()
        except RateLimited as rl:
            self.state.next_attempt_at = now + rl.retry_after
            self.state.last_error = str(rl)
            return []
        except Exception as exc:  # noqa: BLE001 - any provider failure is handled the same way
            self.state.consecutive_failures += 1
            self.state.last_error = f"{type(exc).__name__}: {exc}"
            backoff = min(self.min_interval_s * 2 ** self.state.consecutive_failures, self.max_backoff_s)
            self.state.next_attempt_at = now + backoff
            if self.state.consecutive_failures >= self.failure_threshold and self.state.status != "DOWN":
                self.state.status = "DOWN"
                msg = f"Intraday provider {self.provider.code} DOWN after {self.state.consecutive_failures} failures: {self.state.last_error}"
                self.state.notifications.append(msg)
                self.notify(msg)
            elif self.state.status not in ("DOWN",):
                self.state.status = "DEGRADED"
            return []
        if self.state.status == "DOWN":
            self.notify(f"Intraday provider {self.provider.code} recovered")
        self.state.status = "UP"
        self.state.consecutive_failures = 0
        self.state.last_success = datetime.now(timezone.utc)
        self.state.next_attempt_at = now + self.min_interval_s
        return self.processor.process(quotes)
