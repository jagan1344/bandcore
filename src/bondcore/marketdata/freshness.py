"""Truthful data-freshness classification.

Labels
------
LIVE         intraday value from a real-time provider, younger than live_max_age
DELAYED      intraday value older than live_max_age but younger than delayed_max_age
CURRENT      latest scheduled publication (daily / weekly) still within the provider's
             expected publication cadence (e.g. the most recent weekly auction)
HISTORICAL   an older observation kept for history; never presented as current
STALE        the newest value available is older than the expected cadence, or an
             intraday value older than delayed_max_age
SIMULATED    synthetic / scenario input
UNAVAILABLE  no observation exists

A value is only ever LIVE if it came from a provider whose capabilities declare
real-time publication *and* its timestamp is recent. Scheduled publications
(RBI auctions, FBIL/CCIL daily curves) can at best be CURRENT.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from enum import Enum


class Freshness(str, Enum):
    LIVE = "LIVE"
    DELAYED = "DELAYED"
    CURRENT = "CURRENT"
    HISTORICAL = "HISTORICAL"
    STALE = "STALE"
    SIMULATED = "SIMULATED"
    UNAVAILABLE = "UNAVAILABLE"


def _as_dt(d: date | datetime) -> datetime:
    if isinstance(d, datetime):
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return datetime(d.year, d.month, d.day, 18, 0, tzinfo=timezone.utc)  # end of publication day (approx.)


def classify(
    *,
    data_category: str | None,
    observed_at: date | datetime | None,
    provider_realtime: bool,
    expected_max_age_hours: float,
    is_latest: bool = True,
    now: datetime | None = None,
    live_max_age_s: float = 15,
    delayed_max_age_s: float = 1200,
) -> Freshness:
    if observed_at is None:
        return Freshness.UNAVAILABLE
    if data_category == "SYNTHETIC":
        return Freshness.SIMULATED
    now = now or datetime.now(timezone.utc)
    age_s = (now - _as_dt(observed_at)).total_seconds()
    if data_category == "INTRADAY":
        if not provider_realtime:
            return Freshness.STALE if age_s > expected_max_age_hours * 3600 else Freshness.DELAYED
        if age_s <= live_max_age_s:
            return Freshness.LIVE
        if age_s <= delayed_max_age_s:
            return Freshness.DELAYED
        return Freshness.STALE
    if not is_latest:
        return Freshness.HISTORICAL
    if age_s <= expected_max_age_hours * 3600:
        return Freshness.CURRENT
    return Freshness.STALE


def input_is_stale(observation_date: date, valuation_date: date, max_gap_days: int) -> bool:
    """A market input observed more than max_gap_days before the valuation date is stale for that valuation."""
    return (valuation_date - observation_date).days > max_gap_days
