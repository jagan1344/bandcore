"""Coupon schedule generation.

Rules (documented in PRICING_METHODOLOGY.md):

* Regular coupon dates are generated **backward from maturity** (or from the
  penultimate coupon date if one is given), each computed directly from the
  anchor as ``anchor - k * (12 / frequency)`` months. Computing from the anchor
  instead of iterating avoids day-of-month drift (Aug 31 -> Feb 28 -> Aug 28).
* A period between issue date and the first coupon date that is not a full
  regular period is a *front stub*: short if it is shorter than one regular
  period, long if it spans more than one quasi-coupon period.
* A period between the penultimate coupon date and maturity that is not a full
  regular period is a *back stub*.
* Accrual dates are unadjusted. Payment dates are adjusted with the bond's
  business-day convention and calendar.
"""

from __future__ import annotations

import calendar as _calendar
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from .calendar import get_calendar
from .daycount import DayCount, day_count_days, year_fraction
from .errors import InvalidBondError, InvalidSettlementError
from .instruments import Bond, BondType


def add_months(d: date, months: int, end_of_month: bool = False) -> date:
    total = d.month - 1 + months
    year = d.year + total // 12
    month = total % 12 + 1
    last = _calendar.monthrange(year, month)[1]
    if end_of_month and d.day == _calendar.monthrange(d.year, d.month)[1]:
        return date(year, month, last)
    return date(year, month, min(d.day, last))


@dataclass(frozen=True)
class Segment:
    """Part of an accrual period lying inside one quasi-coupon (reference) period."""

    start: date
    end: date
    ref_start: date
    ref_end: date


@dataclass(frozen=True)
class CouponPeriod:
    accrual_start: date
    accrual_end: date
    payment_date: date
    segments: tuple[Segment, ...]
    regular: bool

    def period_fraction(self, dc: DayCount, upto: date | None = None, start: date | None = None) -> Fraction:
        """Length in units of regular coupon periods between ``start`` (default
        accrual start) and ``upto`` (default accrual end), using the day
        counting rule of ``dc`` inside each quasi-coupon period."""
        lo = start or self.accrual_start
        hi = upto or self.accrual_end
        total = Fraction(0)
        for seg in self.segments:
            s = max(seg.start, lo)
            e = min(seg.end, hi)
            if e <= s:
                continue
            ref_days = day_count_days(dc, seg.ref_start, seg.ref_end)
            if ref_days <= 0:
                raise InvalidBondError("Degenerate reference period in schedule")
            total += Fraction(day_count_days(dc, s, e), ref_days)
        return total


def _front_segments(start: date, first: date, step: int, eom: bool) -> tuple[Segment, ...]:
    """Quasi-coupon segments for the period start..first (front stub)."""
    segs: list[Segment] = []
    ref_end = first
    k = 1
    while True:
        ref_start = add_months(first, -k * step, eom)
        seg_start = max(start, ref_start)
        segs.append(Segment(seg_start, ref_end, ref_start, ref_end))
        if ref_start <= start:
            break
        ref_end = ref_start
        k += 1
        if k > 400:
            raise InvalidBondError("Front stub too long")
    return tuple(reversed(segs))


def _back_segments(penultimate: date, maturity: date, step: int, eom: bool) -> tuple[Segment, ...]:
    segs: list[Segment] = []
    ref_start = penultimate
    k = 1
    while True:
        ref_end = add_months(penultimate, k * step, eom)
        seg_end = min(maturity, ref_end)
        segs.append(Segment(ref_start, seg_end, ref_start, ref_end))
        if ref_end >= maturity:
            break
        ref_start = ref_end
        k += 1
        if k > 400:
            raise InvalidBondError("Back stub too long")
    return tuple(segs)


def generate_schedule(bond: Bond, from_date: date | None = None) -> list[CouponPeriod]:
    """Generate the coupon periods of ``bond``.

    If the bond has no issue date (e.g. a re-issued security whose original
    issue date is not in the source data), ``from_date`` must be given and the
    schedule starts with the regular period containing it. This assumption is
    surfaced to callers via ``CouponPeriod.regular``.
    """
    bond.validate()
    cal = get_calendar(bond.calendar)
    bdc = bond.business_day_convention

    if bond.bond_type is not BondType.FIXED:
        start = bond.issue_date or from_date
        if start is None:
            raise InvalidBondError("Discount instruments need an issue date or a valuation date")
        seg = Segment(start, bond.maturity_date, start, bond.maturity_date)
        return [
            CouponPeriod(start, bond.maturity_date, cal.adjust(bond.maturity_date, bdc), (seg,), True)
        ]

    step = 12 // bond.frequency
    eom = bond.end_of_month
    anchor = bond.penultimate_coupon_date or bond.maturity_date
    lower = bond.first_coupon_date or bond.issue_date or from_date
    if lower is None:
        raise InvalidBondError("Schedule needs an issue date, a first coupon date or a valuation date")

    regular_dates: list[date] = []
    k = 0
    while True:
        d = add_months(anchor, -k * step, eom)
        if d <= lower:
            break
        regular_dates.append(d)
        k += 1
        if k > 2000:
            raise InvalidBondError("Schedule generation exceeded 2000 periods")
    regular_dates.reverse()
    quasi_before = add_months(anchor, -k * step, eom)  # last on-cycle date <= lower

    if bond.first_coupon_date and quasi_before != bond.first_coupon_date:
        raise InvalidBondError(
            "First coupon date is not on the regular cycle implied by the maturity / penultimate date"
        )

    periods: list[CouponPeriod] = []
    coupon_dates: list[date] = []
    if bond.first_coupon_date:
        coupon_dates.append(bond.first_coupon_date)
    coupon_dates.extend(regular_dates)

    # first period
    first_end = coupon_dates[0]
    if bond.first_coupon_date:
        start = bond.issue_date or add_months(first_end, -step, eom)
    elif bond.issue_date:
        start = bond.issue_date
    else:
        start = quasi_before
    segs = _front_segments(start, first_end, step, eom)
    regular = len(segs) == 1 and segs[0].start == segs[0].ref_start
    periods.append(CouponPeriod(start, first_end, cal.adjust(first_end, bdc), segs, regular))

    for s, e in zip(coupon_dates, coupon_dates[1:]):
        seg = Segment(s, e, s, e)
        periods.append(CouponPeriod(s, e, cal.adjust(e, bdc), (seg,), True))

    if bond.penultimate_coupon_date:
        pen = bond.penultimate_coupon_date
        if periods[-1].accrual_end != pen:
            raise InvalidBondError("Penultimate coupon date inconsistent with schedule")
        segs = _back_segments(pen, bond.maturity_date, step, eom)
        regular = len(segs) == 1 and segs[0].end == segs[0].ref_end
        periods.append(
            CouponPeriod(pen, bond.maturity_date, cal.adjust(bond.maturity_date, bdc), segs, regular)
        )
    return periods


def coupon_fraction(bond: Bond, period: CouponPeriod) -> Fraction:
    """Coupon accrual fraction (in years) for a full period."""
    if period.regular:
        return Fraction(1, bond.frequency)
    if bond.day_count is DayCount.ACT_ACT_ICMA:
        return period.period_fraction(bond.day_count) / bond.frequency
    return year_fraction(bond.day_count, period.accrual_start, period.accrual_end)


def accrued_fraction(bond: Bond, period: CouponPeriod, settlement: date) -> Fraction:
    """Accrual fraction (in years) from period start to settlement."""
    if settlement <= period.accrual_start:
        return Fraction(0)
    if bond.day_count is DayCount.ACT_ACT_ICMA:
        return period.period_fraction(bond.day_count, upto=settlement) / bond.frequency
    # 30/360, ACT/365F, ACT/360, ACT/ACT-ISDA: accrued = coupon * DCF(start, settlement)
    return year_fraction(bond.day_count, period.accrual_start, settlement)


def find_period(periods: list[CouponPeriod], settlement: date) -> int:
    """Index of the period with accrual_start <= settlement < accrual_end."""
    for i, p in enumerate(periods):
        if p.accrual_start <= settlement < p.accrual_end:
            return i
    raise InvalidSettlementError(f"Settlement {settlement} is not inside any coupon period")
