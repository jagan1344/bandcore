"""Business-day calendars and adjustment conventions.

BondCore ships *no invented holiday lists*. The built-in calendar treats only
Saturdays and Sundays as non-business days. Official holiday lists (e.g. the
RBI / Negotiable Instruments Act holiday list for Mumbai) can be supplied as
explicit dates via :class:`HolidayCalendar`; until they are loaded, payment
dates falling on a public holiday are not adjusted. This limitation is
documented in KNOWN_LIMITATIONS.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum


class BusinessDayConvention(str, Enum):
    UNADJUSTED = "UNADJUSTED"
    FOLLOWING = "FOLLOWING"
    MODIFIED_FOLLOWING = "MODIFIED_FOLLOWING"
    PRECEDING = "PRECEDING"
    MODIFIED_PRECEDING = "MODIFIED_PRECEDING"


@dataclass(frozen=True)
class HolidayCalendar:
    name: str = "WEEKENDS_ONLY"
    holidays: frozenset[date] = field(default_factory=frozenset)

    def is_business_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays

    def adjust(self, d: date, convention: BusinessDayConvention) -> date:
        if convention is BusinessDayConvention.UNADJUSTED or self.is_business_day(d):
            return d
        if convention in (BusinessDayConvention.FOLLOWING, BusinessDayConvention.MODIFIED_FOLLOWING):
            out = d
            while not self.is_business_day(out):
                out += timedelta(days=1)
            if convention is BusinessDayConvention.MODIFIED_FOLLOWING and out.month != d.month:
                return self.adjust(d, BusinessDayConvention.PRECEDING)
            return out
        out = d
        while not self.is_business_day(out):
            out -= timedelta(days=1)
        if convention is BusinessDayConvention.MODIFIED_PRECEDING and out.month != d.month:
            return self.adjust(d, BusinessDayConvention.FOLLOWING)
        return out

    def add_business_days(self, d: date, n: int) -> date:
        step = 1 if n >= 0 else -1
        remaining = abs(n)
        out = d
        while remaining:
            out += timedelta(days=step)
            if self.is_business_day(out):
                remaining -= 1
        return out


WEEKENDS_ONLY = HolidayCalendar()

_REGISTRY: dict[str, HolidayCalendar] = {WEEKENDS_ONLY.name: WEEKENDS_ONLY}


def register_calendar(cal: HolidayCalendar) -> None:
    _REGISTRY[cal.name] = cal


def get_calendar(name: str | None) -> HolidayCalendar:
    if not name:
        return WEEKENDS_ONLY
    try:
        return _REGISTRY[name]
    except KeyError as exc:
        raise ValueError(f"Unknown calendar '{name}'. Registered: {sorted(_REGISTRY)}") from exc
