"""Data-quality checks applied during ingestion.

Each check returns a :class:`CheckResult`; the pipeline persists every result
(passed or not) in ``data_quality_results`` so the Market Data Centre can show
exactly what was checked.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from bondcore.engine.errors import EngineError
from bondcore.engine.instruments import Bond
from bondcore.engine.pricing import yield_from_price

ERROR, WARNING, INFO = "ERROR", "WARNING", "INFO"


@dataclass
class CheckResult:
    check_name: str
    severity: str
    passed: bool
    message: str
    subject: str = ""


RANGES = {
    # observation_type -> (min, max) on normalised value
    "AUCTION_CUTOFF_PRICE": (Decimal("40"), Decimal("250")),
    "AUCTION_WAP": (Decimal("40"), Decimal("250")),
    "AUCTION_CUTOFF_YIELD": (Decimal("-0.05"), Decimal("0.30")),
    "AUCTION_WAY": (Decimal("-0.05"), Decimal("0.30")),
    "AUCTION_NOTIFIED_AMOUNT": (Decimal("0"), Decimal("200000")),
    "AUCTION_COMP_BIDS_RECEIVED_AMOUNT": (Decimal("0"), Decimal("2000000")),
    "CURVE_ZERO_RATE": (Decimal("-0.05"), Decimal("0.30")),
}


def check_present(obs_type: str, value: Decimal | None, subject: str) -> CheckResult:
    if value is None:
        return CheckResult("missing_value", ERROR, False, f"{obs_type} missing or not numeric in source", subject)
    return CheckResult("missing_value", INFO, True, "value present", subject)


def check_range(obs_type: str, value: Decimal, subject: str) -> CheckResult:
    lo_hi = RANGES.get(obs_type)
    if not lo_hi:
        return CheckResult("range", INFO, True, "no range rule", subject)
    lo, hi = lo_hi
    ok = lo <= value <= hi
    return CheckResult("range", INFO if ok else ERROR, ok, f"{value} {'within' if ok else 'outside'} [{lo}, {hi}]", subject)


def check_tbill_price(value: Decimal, subject: str) -> CheckResult:
    ok = Decimal(0) < value <= Decimal(100)
    return CheckResult("tbill_price_le_par", INFO if ok else ERROR, ok, f"T-Bill price {value} {'<=' if ok else '>'} 100", subject)


def cross_check_yield(bond: Bond, settlement: date, clean_price: Decimal, published_yield: Decimal,
                      tolerance_bp: float, subject: str) -> tuple[CheckResult, float | None]:
    """Recompute the yield from the published price with BondCore's engine and compare
    with the published yield. Returns (result, difference in bp)."""
    try:
        res = yield_from_price(bond, settlement, clean_price)
    except EngineError as exc:
        return CheckResult("yield_cross_check", WARNING, False, f"engine could not solve yield: {exc}", subject), None
    diff_bp = float((res.ytm - published_yield) * Decimal(10000))
    ok = abs(diff_bp) <= tolerance_bp
    return (
        CheckResult(
            "yield_cross_check",
            INFO if ok else WARNING,
            ok,
            f"engine YTM {res.ytm * 100:.4f}% vs published {published_yield * 100:.4f}% (diff {diff_bp:+.3f}bp, tol {tolerance_bp}bp)",
            subject,
        ),
        diff_bp,
    )


def check_jump(prev_value: Decimal | None, prev_date: date | None, value: Decimal, obs_date: date,
               max_bp: float, subject: str) -> CheckResult:
    if prev_value is None or prev_date is None:
        return CheckResult("outlier_vs_previous", INFO, True, "no previous observation", subject)
    days = max((obs_date - prev_date).days, 1)
    jump_bp = float((value - prev_value) * Decimal(10000))
    limit = max_bp * max(1.0, (days / 30.0) ** 0.5)
    ok = abs(jump_bp) <= limit
    return CheckResult(
        "outlier_vs_previous",
        INFO if ok else WARNING,
        ok,
        f"change {jump_bp:+.1f}bp over {days}d vs limit {limit:.0f}bp",
        subject,
    )


def check_settlement_known(settlement: date | None, subject: str) -> CheckResult:
    if settlement is None:
        return CheckResult("settlement_date", ERROR, False, "settlement date not found in matching auction notice", subject)
    return CheckResult("settlement_date", INFO, True, f"settlement {settlement}", subject)
