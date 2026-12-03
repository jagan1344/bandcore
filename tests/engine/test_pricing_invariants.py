"""Pricing invariants (see TESTING.md, invariants 1-9 and 14)."""

import random
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal

import pytest

from bondcore.engine.cashflows import build_cashflows
from bondcore.engine.daycount import DayCount
from bondcore.engine.errors import ConvergenceError, InvalidSettlementError
from bondcore.engine.instruments import Bond, BondType, indian_gsec, indian_tbill
from bondcore.engine.pricing import (
    dirty_price_decimal,
    dirty_price_from_yield,
    price_from_yield,
    yield_from_price,
)

SETTLE = date(2026, 11, 30)


def _random_bonds(n=60, seed=7):
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        freq = rnd.choice([1, 2, 4, 12])
        dc = rnd.choice(list(DayCount))
        mat = SETTLE + timedelta(days=rnd.randint(20, 40 * 365))
        coupon = Decimal(rnd.randint(0, 1500)) / Decimal(10000)
        out.append(Bond(identifier=f"R{i}", coupon_rate=coupon, maturity_date=mat, frequency=freq, day_count=dc).validate())
    return out


def test_identical_inputs_identical_outputs():
    b = indian_gsec("7.10% GS 2034", "7.10", date(2034, 4, 8))
    r1 = price_from_yield(b, SETTLE, 0.0712)
    r2 = price_from_yield(b, SETTLE, 0.0712)
    assert r1.dirty_price == r2.dirty_price and r1.risk == r2.risk and r1.clean_price == r2.clean_price


@pytest.mark.parametrize("bond", _random_bonds())
def test_dirty_equals_clean_plus_accrued_and_roundtrip(bond):
    for y in (-0.005, 0.0, 0.03, 0.0725, 0.15):
        r = price_from_yield(bond, SETTLE, y)
        assert r.dirty_price == r.clean_price + r.accrued_interest  # exact in Decimal
        back = yield_from_price(bond, SETTLE, r.clean_price)
        assert abs(float(back.ytm) - y) < 1e-9
        assert abs(back.dirty_price - r.dirty_price) <= Decimal("1e-9")


@pytest.mark.parametrize("bond", _random_bonds(25, seed=11))
def test_price_strictly_decreasing_in_yield(bond):
    cfs = build_cashflows(bond, SETTLE)
    ys = [-0.02 + 0.005 * i for i in range(60)]
    prices = [dirty_price_from_yield(cfs, y) for y in ys]
    assert all(a > b for a, b in zip(prices, prices[1:]))


def test_par_bond_on_coupon_date_prices_at_par():
    b = indian_gsec("PAR", "7.26", date(2033, 8, 22))
    r = price_from_yield(b, date(2026, 8, 22), 0.0726)
    assert r.accrued_interest == 0
    assert abs(r.clean_price - Decimal(100)) < Decimal("1e-9")


def test_coupon_amounts_follow_convention():
    b = indian_gsec("C", "6.57", date(2033, 12, 5))
    cfs = build_cashflows(b, SETTLE)
    regular = [f for f in cfs.flows if f.regular]
    assert all(f.coupon == Decimal("3.285") for f in regular)


def test_accrued_30e360_hand_computed():
    # 7.26% GS 2033 (coupons Feb 22 / Aug 22). Settlement 30 Nov 2026:
    # 30E/360 days from 22 Aug to 30 Nov = 98 -> accrued = 7.26 * 98 / 360
    b = indian_gsec("7.26% GS 2033", "7.26", date(2033, 8, 22))
    r = price_from_yield(b, SETTLE, 0.07)
    assert r.accrued_interest == (Decimal("7.26") * 98 / 360).quantize(Decimal("1e-10"))


def test_zero_coupon_closed_form():
    b = Bond(identifier="Z", maturity_date=date(2031, 11, 30), bond_type=BondType.ZERO,
             day_count=DayCount.ACT_365F, yield_frequency=2).validate()
    r = price_from_yield(b, SETTLE, 0.07)
    t = (date(2031, 11, 30) - SETTLE).days / 365
    assert abs(float(r.dirty_price) - 100 / (1.035 ** (2 * t))) < 1e-9
    assert abs(float(r.risk.macaulay_duration) - t) < 1e-9


def test_tbill_matches_rbi_published_yields():
    """RBI press release 2026-2027/1625 (Treasury Bills: Full Auction Result,
    auction 2 Dec 2026, settlement 3 Dec 2026): cut-off price -> YTM."""
    s = date(2026, 12, 3)
    for days, price, rbi_ytm in ((91, "98.5000", "6.1081"), (182, "96.7946", "6.6413"), (364, "93.6974", "6.7450")):
        b = indian_tbill(f"{days}D", s + timedelta(days=days), issue_date=s)
        r = yield_from_price(b, s, price)
        assert (r.ytm * 100).quantize(Decimal("0.0001")) == Decimal(rbi_ytm)


def test_near_maturity_bond():
    b = indian_gsec("NEAR", "7.00", date(2026, 12, 1))
    r = yield_from_price(b, SETTLE, "99.99")
    assert len(r.cashflows.flows) == 1
    assert 0 < float(r.ytm) < 1.0


def test_negative_yield_supported():
    b = indian_gsec("NEG", "0.10", date(2029, 6, 1))
    r = yield_from_price(b, SETTLE, "102.5")
    assert float(r.ytm) < 0
    assert abs(float(price_from_yield(b, SETTLE, r.ytm).clean_price) - 102.5) < 1e-8


def test_extreme_yields_and_no_solution():
    b = indian_gsec("X", "7.00", date(2056, 6, 1))
    r = price_from_yield(b, SETTLE, 1.5)  # 150 %
    assert r.dirty_price > 0
    with pytest.raises(ConvergenceError):
        # a 2-year bond cannot exceed ~180 even at the -50% solver floor
        yield_from_price(indian_gsec("S", "7.00", date(2028, 11, 30)), SETTLE, "1000")
    with pytest.raises(ConvergenceError):
        yield_from_price(b, SETTLE, "-5")


def test_settlement_validation():
    b = indian_gsec("X", "7.00", date(2030, 6, 1), issue_date=date(2020, 6, 1))
    with pytest.raises(InvalidSettlementError):
        price_from_yield(b, date(2030, 6, 1), 0.07)
    with pytest.raises(InvalidSettlementError):
        price_from_yield(b, date(2019, 6, 1), 0.07)


@pytest.mark.parametrize("bond", _random_bonds(20, seed=3))
def test_float_kernel_matches_decimal_reference(bond):
    cfs = build_cashflows(bond, SETTLE)
    for y in (0.0123, 0.0725, 0.2):
        f = dirty_price_from_yield(cfs, y)
        d = dirty_price_decimal(cfs, Decimal(repr(y)))
        assert abs(Decimal(repr(f)) - d) < Decimal("1e-10")


def test_risk_measures_match_finite_differences():
    b = indian_gsec("R", "7.18", date(2037, 7, 24))
    y, h = 0.0712, 1e-5
    r = price_from_yield(b, SETTLE, y)
    cfs = build_cashflows(b, SETTLE)
    p0, pu, pd = (dirty_price_from_yield(cfs, x) for x in (y, y + h, y - h))
    assert abs(float(r.risk.modified_duration) - (pd - pu) / (2 * h * p0)) < 1e-6
    assert abs(float(r.risk.convexity) - (pu + pd - 2 * p0) / (h * h * p0)) < 1e-2
    assert abs(float(r.risk.dv01) - float(r.risk.modified_duration) * float(r.dirty_price) * 1e-4) < 1e-9  # 10dp output rounding
    assert float(r.risk.macaulay_duration) > float(r.risk.modified_duration)


def test_concurrent_valuations_do_not_interfere():
    bonds = _random_bonds(40, seed=99)
    serial = [price_from_yield(b, SETTLE, 0.07).dirty_price for b in bonds]
    with ThreadPoolExecutor(max_workers=8) as ex:
        parallel = list(ex.map(lambda b: price_from_yield(b, SETTLE, 0.07).dirty_price, bonds * 5))
    assert parallel == serial * 5
