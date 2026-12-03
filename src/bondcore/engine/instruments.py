"""Bond term sheet (instrument definition).

A :class:`Bond` is immutable. Every field that affects pricing is explicit;
there are no hidden market defaults inside the pricing functions. Convenience
constructors encode documented market conventions (see PRICING_METHODOLOGY.md).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from enum import Enum

from .calendar import BusinessDayConvention
from .daycount import DayCount
from .errors import InvalidBondError


class BondType(str, Enum):
    FIXED = "FIXED"  # fixed-coupon bullet bond
    ZERO = "ZERO"  # zero-coupon bond quoted on a compounded yield
    TBILL = "TBILL"  # discount bill quoted on a money-market (simple) yield


class YieldConvention(str, Enum):
    COMPOUNDED = "COMPOUNDED"  # (1 + y/f)^-n street convention
    MONEY_MARKET = "MONEY_MARKET"  # P = R / (1 + y * d / basis)


VALID_FREQUENCIES = (1, 2, 4, 12)


@dataclass(frozen=True)
class Bond:
    identifier: str
    maturity_date: date
    coupon_rate: Decimal = Decimal("0")  # annual rate as a decimal, 0.0657 for 6.57%
    frequency: int = 2  # coupons per year; ignored for ZERO / TBILL
    face_value: Decimal = Decimal("100")
    redemption: Decimal = Decimal("100")  # percent of face repaid at maturity
    issue_date: date | None = None
    first_coupon_date: date | None = None
    penultimate_coupon_date: date | None = None
    day_count: DayCount = DayCount.THIRTY_E_360
    business_day_convention: BusinessDayConvention = BusinessDayConvention.UNADJUSTED
    calendar: str = "WEEKENDS_ONLY"
    end_of_month: bool = False
    bond_type: BondType = BondType.FIXED
    yield_convention: YieldConvention = YieldConvention.COMPOUNDED
    yield_frequency: int | None = None  # compounding frequency for yields; defaults to coupon frequency
    money_market_basis: int = 365
    currency: str = "INR"
    isin: str | None = None
    issuer: str | None = None
    name: str | None = None
    extra: dict = field(default_factory=dict, compare=False, hash=False)

    # ------------------------------------------------------------------ validation
    def validate(self) -> "Bond":
        if not self.identifier:
            raise InvalidBondError("Bond identifier is required")
        if self.face_value <= 0:
            raise InvalidBondError("Face value must be positive")
        if self.redemption <= 0:
            raise InvalidBondError("Redemption amount must be positive")
        if self.coupon_rate < 0:
            raise InvalidBondError("Coupon rate cannot be negative")
        if self.coupon_rate > Decimal("1"):
            raise InvalidBondError("Coupon rate must be a decimal fraction (0.0657 for 6.57%), got > 100%")
        if self.issue_date and self.issue_date >= self.maturity_date:
            raise InvalidBondError("Issue date must be before maturity date")
        if self.bond_type is BondType.FIXED:
            if self.frequency not in VALID_FREQUENCIES:
                raise InvalidBondError(f"Coupon frequency must be one of {VALID_FREQUENCIES}")
            if self.first_coupon_date:
                if self.issue_date and self.first_coupon_date <= self.issue_date:
                    raise InvalidBondError("First coupon date must be after issue date")
                if self.first_coupon_date > self.maturity_date:
                    raise InvalidBondError("First coupon date cannot be after maturity")
            if self.penultimate_coupon_date and self.penultimate_coupon_date >= self.maturity_date:
                raise InvalidBondError("Penultimate coupon date must be before maturity")
        else:
            if self.coupon_rate != 0:
                raise InvalidBondError(f"{self.bond_type.value} instruments must have a zero coupon")
        if self.bond_type is BondType.TBILL and self.yield_convention is not YieldConvention.MONEY_MARKET:
            raise InvalidBondError("Treasury bills must use the MONEY_MARKET yield convention")
        if self.yield_frequency is not None and self.yield_frequency not in VALID_FREQUENCIES:
            raise InvalidBondError(f"Yield frequency must be one of {VALID_FREQUENCIES}")
        if self.money_market_basis not in (360, 365):
            raise InvalidBondError("Money-market basis must be 360 or 365")
        return self

    @property
    def compounding(self) -> int:
        if self.yield_frequency:
            return self.yield_frequency
        if self.bond_type is BondType.FIXED:
            return self.frequency
        return 2

    @property
    def coupon_amount_regular(self) -> Decimal:
        return self.face_value * self.coupon_rate / Decimal(self.frequency)

    def with_(self, **kwargs) -> "Bond":
        return replace(self, **kwargs)


def indian_gsec(
    identifier: str,
    coupon_pct: Decimal | str | float,
    maturity: date,
    issue_date: date | None = None,
    first_coupon_date: date | None = None,
    **kwargs,
) -> Bond:
    """Central Government dated security under the documented G-Sec convention:
    semi-annual coupons, 30E/360 day count, semi-annual compounded yield,
    face value ₹100, redemption at par, accrual dates unadjusted.
    """
    return Bond(
        identifier=identifier,
        coupon_rate=Decimal(str(coupon_pct)) / Decimal(100),
        maturity_date=maturity,
        issue_date=issue_date,
        first_coupon_date=first_coupon_date,
        frequency=2,
        day_count=DayCount.THIRTY_E_360,
        issuer=kwargs.pop("issuer", "Government of India"),
        **kwargs,
    ).validate()


def indian_tbill(identifier: str, maturity: date, issue_date: date | None = None, **kwargs) -> Bond:
    """Government of India Treasury Bill: discount instrument, yield quoted as
    (100 - P) / P * 365 / days (RBI convention)."""
    return Bond(
        identifier=identifier,
        maturity_date=maturity,
        issue_date=issue_date,
        bond_type=BondType.TBILL,
        yield_convention=YieldConvention.MONEY_MARKET,
        day_count=DayCount.ACT_365F,
        money_market_basis=365,
        issuer=kwargs.pop("issuer", "Government of India"),
        **kwargs,
    ).validate()
