"""Day-count conventions.

All functions return exact ``fractions.Fraction`` values so that contractual
amounts (coupons, accrued interest) can be computed without binary floating
point error and converted to ``Decimal`` only at the boundary.

References
----------
* ISDA 2006 Definitions, Section 4.16 (30/360, 30E/360, Actual/Actual ISDA,
  Actual/365 Fixed, Actual/360).
* ICMA Rule 251 (Actual/Actual ICMA).
"""

from __future__ import annotations

import calendar as _calendar
from datetime import date
from enum import Enum
from fractions import Fraction


class DayCount(str, Enum):
    THIRTY_E_360 = "30E/360"  # Eurobond basis (ISDA 4.16(g)); Indian G-Sec convention
    THIRTY_360_US = "30/360"  # Bond basis (ISDA 4.16(f))
    ACT_365F = "ACT/365F"
    ACT_360 = "ACT/360"
    ACT_ACT_ISDA = "ACT/ACT-ISDA"
    ACT_ACT_ICMA = "ACT/ACT-ICMA"


def _days_30e_360(d1: date, d2: date) -> int:
    dd1 = min(d1.day, 30)
    dd2 = min(d2.day, 30)
    return 360 * (d2.year - d1.year) + 30 * (d2.month - d1.month) + (dd2 - dd1)


def _days_30_360_us(d1: date, d2: date) -> int:
    dd1 = d1.day
    dd2 = d2.day
    if dd1 == 31:
        dd1 = 30
    if dd2 == 31 and dd1 >= 30:
        dd2 = 30
    return 360 * (d2.year - d1.year) + 30 * (d2.month - d1.month) + (dd2 - dd1)


def day_count_days(dc: DayCount, d1: date, d2: date) -> int:
    """Number of days between d1 and d2 under the convention's day counting rule."""
    if dc is DayCount.THIRTY_E_360:
        return _days_30e_360(d1, d2)
    if dc is DayCount.THIRTY_360_US:
        return _days_30_360_us(d1, d2)
    return (d2 - d1).days


def is_thirty_360(dc: DayCount) -> bool:
    return dc in (DayCount.THIRTY_E_360, DayCount.THIRTY_360_US)


def _act_act_isda(d1: date, d2: date) -> Fraction:
    if d1 == d2:
        return Fraction(0)
    sign = 1
    if d2 < d1:
        d1, d2, sign = d2, d1, -1
    total = Fraction(0)
    y = d1.year
    start = d1
    while y <= d2.year:
        year_end = date(y + 1, 1, 1)
        end = min(year_end, d2)
        basis = 366 if _calendar.isleap(y) else 365
        if end > start:
            total += Fraction((end - start).days, basis)
        start = end
        y += 1
    return sign * total


def year_fraction(
    dc: DayCount,
    d1: date,
    d2: date,
    ref_start: date | None = None,
    ref_end: date | None = None,
    frequency: int | None = None,
) -> Fraction:
    """Exact year fraction between d1 and d2.

    For ACT/ACT-ICMA a reference (regular, quasi-coupon) period and the coupon
    frequency are required; d1..d2 must lie inside that reference period. Use
    :func:`bondcore.engine.schedule.icma_fraction` for spans that cross
    several quasi-coupon periods.
    """
    if dc is DayCount.THIRTY_E_360:
        return Fraction(_days_30e_360(d1, d2), 360)
    if dc is DayCount.THIRTY_360_US:
        return Fraction(_days_30_360_us(d1, d2), 360)
    if dc is DayCount.ACT_365F:
        return Fraction((d2 - d1).days, 365)
    if dc is DayCount.ACT_360:
        return Fraction((d2 - d1).days, 360)
    if dc is DayCount.ACT_ACT_ISDA:
        return _act_act_isda(d1, d2)
    if dc is DayCount.ACT_ACT_ICMA:
        if ref_start is None or ref_end is None or not frequency:
            raise ValueError("ACT/ACT-ICMA requires a reference period and frequency")
        ref_days = (ref_end - ref_start).days
        if ref_days <= 0:
            raise ValueError("ACT/ACT-ICMA reference period must be positive")
        return Fraction((d2 - d1).days, ref_days * frequency)
    raise ValueError(f"Unsupported day count {dc}")
