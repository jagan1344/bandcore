"""Cash-flow construction for a bond as seen from a settlement date.

All amounts are expressed **per 100 of face value** (the market quoting
unit). Contractual amounts are exact ``Decimal`` values derived from exact
``Fraction`` day-count fractions; discounting exponents are kept as exact
fractions and converted to float only inside the discounting kernel.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction

from .daycount import day_count_days, year_fraction
from .errors import InvalidSettlementError
from .instruments import Bond, BondType
from .schedule import CouponPeriod, accrued_fraction, coupon_fraction, find_period, generate_schedule

HUNDRED = Decimal(100)


def frac_to_dec(fr: Fraction) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 34
        return Decimal(fr.numerator) / Decimal(fr.denominator)


@dataclass(frozen=True)
class CashFlow:
    accrual_start: date
    accrual_end: date
    payment_date: date
    coupon: Decimal  # per 100 face
    principal: Decimal  # per 100 face
    yield_time: Fraction  # years from settlement used by the yield convention
    curve_time: float  # ACT/365F years from settlement to payment date (curve discounting)
    regular: bool

    @property
    def amount(self) -> Decimal:
        return self.coupon + self.principal

    @property
    def kind(self) -> str:
        if self.coupon and self.principal:
            return "COUPON+REDEMPTION"
        return "REDEMPTION" if self.principal else "COUPON"


@dataclass(frozen=True)
class CashFlowSchedule:
    bond: Bond
    settlement: date
    flows: tuple[CashFlow, ...]
    accrued: Decimal  # per 100 face
    previous_coupon: date | None
    next_coupon: date | None
    accrual_days: int
    days_to_maturity: int
    periods: tuple[CouponPeriod, ...]

    @property
    def amounts(self) -> list[float]:
        return [float(f.amount) for f in self.flows]

    @property
    def yield_times(self) -> list[float]:
        return [float(f.yield_time) for f in self.flows]


def validate_settlement(bond: Bond, settlement: date) -> None:
    if settlement >= bond.maturity_date:
        raise InvalidSettlementError(
            f"Settlement {settlement} is on or after maturity {bond.maturity_date}; no future cash flows"
        )
    if bond.issue_date and settlement < bond.issue_date:
        raise InvalidSettlementError(f"Settlement {settlement} is before issue date {bond.issue_date}")


def build_cashflows(bond: Bond, settlement: date) -> CashFlowSchedule:
    bond.validate()
    validate_settlement(bond, settlement)
    periods = generate_schedule(bond, from_date=settlement)
    redemption = bond.redemption  # percent of face == amount per 100 face

    if bond.bond_type is not BondType.FIXED:
        p = periods[0]
        days = (bond.maturity_date - settlement).days
        if bond.bond_type is BondType.ZERO:
            t_yield = year_fraction(bond.day_count, settlement, bond.maturity_date)
        else:
            t_yield = Fraction(days, bond.money_market_basis)
        cf = CashFlow(
            accrual_start=p.accrual_start,
            accrual_end=p.accrual_end,
            payment_date=p.payment_date,
            coupon=Decimal(0),
            principal=redemption,
            yield_time=t_yield,
            curve_time=(p.payment_date - settlement).days / 365.0,
            regular=True,
        )
        return CashFlowSchedule(bond, settlement, (cf,), Decimal(0), None, None, 0, days, tuple(periods))

    idx = find_period(periods, settlement)
    current = periods[idx]
    rate = bond.coupon_rate
    accrued = HUNDRED * rate * frac_to_dec(accrued_fraction(bond, current, settlement))

    flows: list[CashFlow] = []
    exponent = current.period_fraction(bond.day_count, start=settlement)  # in regular periods
    for j in range(idx, len(periods)):
        p = periods[j]
        if j > idx:
            exponent += p.period_fraction(bond.day_count)
        coupon = HUNDRED * rate * frac_to_dec(coupon_fraction(bond, p))
        principal = redemption if j == len(periods) - 1 else Decimal(0)
        flows.append(
            CashFlow(
                accrual_start=p.accrual_start,
                accrual_end=p.accrual_end,
                payment_date=p.payment_date,
                coupon=coupon,
                principal=principal,
                yield_time=exponent / bond.frequency,
                curve_time=(p.payment_date - settlement).days / 365.0,
                regular=p.regular,
            )
        )
    if flows[-1].accrual_end != bond.maturity_date:
        raise InvalidSettlementError("Internal error: final cash flow is not at maturity")
    accrual_days = day_count_days(bond.day_count, current.accrual_start, settlement)
    return CashFlowSchedule(
        bond=bond,
        settlement=settlement,
        flows=tuple(flows),
        accrued=accrued,
        previous_coupon=current.accrual_start,
        next_coupon=current.accrual_end,
        accrual_days=accrual_days,
        days_to_maturity=(bond.maturity_date - settlement).days,
        periods=tuple(periods),
    )
