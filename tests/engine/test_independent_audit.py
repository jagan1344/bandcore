"""Independent audit of the pricing engine (added in the final audit).

Three kinds of reference, none of which reuses engine code:

1. Hand-worked examples whose expected values are written out as exact arithmetic.
2. A from-scratch implementation of the Indian G-Sec convention (30E/360, semi-annual,
   fractional first period) in 40-digit Decimal, written here from the textbook formula.
3. QuantLib on targeted edge cases: long and short front stubs, back stubs, leap-year and
   month-end maturities, settlement on a coupon date, one day before maturity, at issue,
   negative and extreme yields, monthly ACT/ACT-ICMA over 40 years.

Expected values are never taken from the engine's own output.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction

import pytest

from bondcore.engine.daycount import DayCount
from bondcore.engine.errors import EngineError
from bondcore.engine.instruments import Bond, indian_gsec, indian_tbill
from bondcore.engine.pricing import price_from_yield, yield_from_price

# --------------------------------------------------------------------------- 1. hand-worked examples


def test_hand_accrued_7_18_gs_2037():
    # coupons 24 Jan / 24 Jul; settlement 4 Dec 2026.
    # 30E/360 days 24 Jul -> 4 Dec = (12 - 7) * 30 + (4 - 24) = 130; period = 180 days.
    # accrued = 7.18 / 2 * 130 / 180 = 933.4 / 360 = 2.592777...
    b = indian_gsec("7.18% GS 2037", "7.18", date(2037, 7, 24))
    r = price_from_yield(b, date(2026, 12, 4), Decimal("0.07"))
    assert r.accrued_interest == Decimal("2.5927777778")  # 2.59277777... rounded half-even to 10 dp
    assert r.dirty_price == r.clean_price + r.accrued_interest


def test_hand_accrued_31st_day_rule():
    # maturity 31 Mar: coupon dates 30 Sep / 31 Mar. Under 30E/360 day 31 counts as 30.
    # 31 Mar 2026 -> 15 May 2026 = 2 * 30 + (15 - 30) = 45 days -> accrued = 8.00 / 2 * 45 / 180 = 1.00
    # (30 Sep 2026 -> 31 Oct 2026 = 30 + (30 - 30) = 30 days -> accrued = 4 * 30 / 180 = 0.6666...)
    b = indian_gsec("8.00% GS 2036", "8.00", date(2036, 3, 31))
    assert price_from_yield(b, date(2026, 5, 15), Decimal("0.07")).accrued_interest == Decimal("1.0000000000")
    assert price_from_yield(b, date(2026, 10, 31), Decimal("0.07")).accrued_interest == Decimal("0.6666666667")


def test_hand_one_period_left():
    # Final coupon period, settlement exactly 90 of 180 days before maturity, yield 8% semi-annual:
    # dirty = (100 + 3.5) / 1.04 ** 0.5 ; accrued = 3.5 * 90 / 180 = 1.75
    b = indian_gsec("7.00% GS 2027", "7.00", date(2027, 6, 15))
    r = price_from_yield(b, date(2027, 3, 15), Decimal("0.08"))
    with localcontext() as ctx:
        ctx.prec = 40
        dirty = Decimal("103.5") / (Decimal("1.04").ln() * Decimal("0.5")).exp()
    assert abs(r.dirty_price - dirty) < Decimal("1e-10")
    assert r.accrued_interest == Decimal("1.75")


def test_hand_par_on_coupon_date_and_settlement_on_coupon_date():
    b = indian_gsec("6.79% GS 2034", "6.79", date(2034, 10, 7))
    r = price_from_yield(b, date(2026, 10, 7), Decimal("0.0679"))
    assert r.accrued_interest == 0
    assert abs(r.clean_price - Decimal(100)) < Decimal("1e-9")


def test_hand_tbill_money_market_yield():
    # RBI convention: y = (100 - P) / P * 365 / d. P = 98.5, d = 91 -> y = 1.5 / 98.5 * 365 / 91
    settle = date(2026, 12, 4)
    b = indian_tbill("91D", date(2027, 3, 5), issue_date=settle)
    assert (b.maturity_date - settle).days == 91
    r = yield_from_price(b, settle, Decimal("98.5"))
    expected = Fraction(15, 10) / Fraction(985, 10) * Fraction(365, 91)
    assert abs(Fraction(r.ytm) - expected) < Fraction(1, 10**11)


def test_hand_macaulay_of_final_cash_flow_equals_time():
    # one cash flow left: Macaulay duration = time to it in years (90/180 periods = 0.25 y)
    b = indian_gsec("7.00% GS 2027", "7.00", date(2027, 6, 15))
    r = price_from_yield(b, date(2027, 3, 15), Decimal("0.08"))
    assert abs(r.risk.macaulay_duration - Decimal("0.25")) < Decimal("1e-9")
    assert abs(r.risk.modified_duration - Decimal("0.25") / Decimal("1.04")) < Decimal("1e-9")


# --------------------------------------------------------------------------- 2. from-scratch reference


def _d30e(a: date, b: date) -> int:
    return 360 * (b.year - a.year) + 30 * (b.month - a.month) + (min(b.day, 30) - min(a.day, 30))


def _minus_months(d: date, k: int) -> date:
    y, m = divmod(d.year * 12 + (d.month - 1) - k, 12)
    m += 1
    last = [31, 29 if (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
    return date(y, m, min(d.day, last))


def reference_gsec(coupon_pct: str, maturity: date, settle: date, y: str) -> tuple[Decimal, Decimal]:
    """Textbook G-Sec price: semi-annual, 30E/360, fractional first period. Returns (dirty, accrued)."""
    with localcontext() as ctx:
        ctx.prec = 40
        c = Decimal(coupon_pct) / 2
        dates = []
        k = 0
        while True:
            d = _minus_months(maturity, 6 * k)
            dates.append(d)
            if d <= settle:
                break
            k += 1
        dates.reverse()  # dates[0] = previous coupon, dates[1] = next coupon ... maturity
        prev, nxt = dates[0], dates[1]
        accrued = c * Decimal(_d30e(prev, settle)) / Decimal(180)
        f = Decimal(_d30e(settle, nxt)) / Decimal(180)
        v = (Decimal(1) + Decimal(y) / 2).ln()
        dirty = Decimal(0)
        for i, _ in enumerate(dates[1:]):
            cf = c + (Decimal(100) if i == len(dates) - 2 else 0)
            dirty += cf * (-(f + i) * v).exp()
        return dirty, accrued


REFERENCE_CASES = [
    ("7.18", date(2037, 7, 24), date(2026, 12, 4), "0.0712"),
    ("6.79", date(2034, 10, 7), date(2026, 12, 4), "0.0655"),
    ("7.09", date(2054, 8, 5), date(2026, 12, 4), "0.0730"),
    ("6.33", date(2035, 5, 5), date(2026, 2, 28), "0.0640"),
    ("8.24", date(2027, 2, 15), date(2026, 12, 31), "0.0590"),
    ("7.26", date(2033, 2, 6), date(2028, 2, 29), "0.0700"),  # leap-day settlement
    ("6.10", date(2031, 7, 12), date(2026, 7, 11), "-0.0100"),  # negative yield
    ("7.50", date(2056, 3, 31), date(2026, 9, 30), "0.2500"),  # 25% yield, month-end maturity
    ("5.15", date(2025 + 40, 11, 9), date(2026, 1, 1), "0.0050"),  # 39-year, near-zero yield
]


@pytest.mark.parametrize("cpn,mat,settle,y", REFERENCE_CASES)
def test_engine_matches_from_scratch_reference(cpn, mat, settle, y):
    dirty, accrued = reference_gsec(cpn, mat, settle, y)
    r = price_from_yield(indian_gsec("REF", cpn, mat), settle, Decimal(y))
    assert abs(r.accrued_interest - accrued) <= Decimal("1e-10")
    assert abs(r.dirty_price - dirty) <= Decimal("1e-9")


# --------------------------------------------------------------------------- 3. QuantLib edge cases

ql = pytest.importorskip("QuantLib")
QL_DC = {DayCount.THIRTY_E_360: lambda: ql.Thirty360(ql.Thirty360.European),
         DayCount.ACT_ACT_ICMA: lambda: ql.ActualActual(ql.ActualActual.ISMA)}
QL_FREQ = {1: ql.Annual, 2: ql.Semiannual, 4: ql.Quarterly, 12: ql.Monthly}


def qd(d: date):
    return ql.Date(d.day, d.month, d.year)


def ql_price(b: Bond, settle: date, y: float):
    ql.Settings.instance().evaluationDate = qd(settle)
    sched = ql.MakeSchedule(effectiveDate=qd(b.issue_date), terminationDate=qd(b.maturity_date),
                            tenor=ql.Period(QL_FREQ[b.frequency]), calendar=ql.NullCalendar(), convention=ql.Unadjusted,
                            terminalDateConvention=ql.Unadjusted, rule=ql.DateGeneration.Backward, endOfMonth=False,
                            firstDate=qd(b.first_coupon_date) if b.first_coupon_date else ql.Date(),
                            nextToLastDate=qd(b.penultimate_coupon_date) if b.penultimate_coupon_date else ql.Date())
    dc = QL_DC[b.day_count]()
    bond = ql.FixedRateBond(0, 100.0, sched, [float(b.coupon_rate)], dc, ql.Unadjusted, 100.0, qd(b.issue_date))
    freq = QL_FREQ[b.frequency]
    rate = ql.InterestRate(y, dc, ql.Compounded, freq)
    return dict(clean=bond.cleanPrice(y, dc, ql.Compounded, freq, qd(settle)), accrued=bond.accruedAmount(qd(settle)),
                mod=ql.BondFunctions.duration(bond, rate, ql.Duration.Modified, qd(settle)),
                cx=ql.BondFunctions.convexity(bond, rate, qd(settle)), bond=bond, dc=dc, freq=freq)


def B(**kw) -> Bond:
    kw.setdefault("identifier", "EDGE")
    kw.setdefault("coupon_rate", Decimal("0.0725"))
    return Bond(**kw).validate()


EDGE = {
    "long front stub, settle in stub": (B(maturity_date=date(2035, 6, 15), issue_date=date(2025, 9, 1),
                                          first_coupon_date=date(2026, 6, 15)), date(2025, 11, 10), 0.07),
    "long front stub, settle after it": (B(maturity_date=date(2035, 6, 15), issue_date=date(2025, 9, 1),
                                           first_coupon_date=date(2026, 6, 15)), date(2026, 8, 1), 0.07),
    "short front stub": (B(maturity_date=date(2035, 6, 15), issue_date=date(2026, 3, 1),
                           first_coupon_date=date(2026, 6, 15)), date(2026, 4, 20), 0.065),
    "short back stub": (B(maturity_date=date(2035, 3, 15), issue_date=date(2025, 6, 15),
                          penultimate_coupon_date=date(2034, 12, 15)), date(2034, 12, 20), 0.07),
    "short back stub, early settle": (B(maturity_date=date(2035, 3, 15), issue_date=date(2025, 6, 15),
                                        penultimate_coupon_date=date(2034, 12, 15)), date(2027, 1, 10), 0.07),
    "leap-day maturity ACT/ACT-ICMA": (B(maturity_date=date(2032, 2, 29), issue_date=date(2022, 2, 28),
                                         day_count=DayCount.ACT_ACT_ICMA), date(2028, 3, 1), 0.068),
    "month-end 31st maturity": (B(maturity_date=date(2036, 3, 31), issue_date=date(2026, 3, 31)), date(2026, 8, 31), 0.07),
    "settle on coupon date": (B(maturity_date=date(2036, 3, 31), issue_date=date(2026, 3, 31)), date(2030, 9, 30), 0.07),
    "settle at issue": (B(maturity_date=date(2036, 3, 31), issue_date=date(2026, 3, 31)), date(2026, 3, 31), 0.07),
    "one day before maturity": (B(maturity_date=date(2030, 6, 15), issue_date=date(2020, 6, 15)), date(2030, 6, 14), 0.07),
    "negative yield -3%": (B(maturity_date=date(2031, 6, 15), issue_date=date(2021, 6, 15)), date(2026, 12, 4), -0.03),
    "extreme yield 60%": (B(maturity_date=date(2046, 6, 15), issue_date=date(2016, 6, 15)), date(2026, 12, 4), 0.60),
    "monthly ICMA 40y": (B(maturity_date=date(2066, 5, 18), issue_date=date(2026, 5, 18), frequency=12,
                           day_count=DayCount.ACT_ACT_ICMA), date(2026, 12, 4), 0.0745),
    "annual zero-ish coupon": (B(maturity_date=date(2040, 1, 10), issue_date=date(2020, 1, 10), frequency=1,
                                 coupon_rate=Decimal("0.0001")), date(2026, 12, 4), 0.07),
}


@pytest.mark.parametrize("name", list(EDGE))
def test_edge_case_against_quantlib(name):
    b, settle, y = EDGE[name]
    q = ql_price(b, settle, y)
    ours = price_from_yield(b, settle, y)
    assert abs(float(ours.accrued_interest) - q["accrued"]) < 1e-9, "accrued"
    assert abs(float(ours.clean_price) - q["clean"]) < 1e-8, "clean"
    assert abs(float(ours.risk.modified_duration) - q["mod"]) < 1e-7, "modified duration"
    assert abs(float(ours.risk.convexity) - q["cx"]) < max(1e-5, 1e-8 * q["cx"]), "convexity"
    if -0.05 < y < 0.5:
        ql_y = q["bond"].bondYield(ql.BondPrice(q["clean"], ql.BondPrice.Clean), q["dc"], ql.Compounded, q["freq"],
                                   qd(settle), 1e-12, 500)
        back = yield_from_price(b, settle, Decimal(repr(q["clean"])))
        assert abs(float(back.ytm) - ql_y) < 1e-8


def test_leap_day_maturity_30e360_convention_difference_with_quantlib():
    """Coupon periods Feb 28 -> Aug 29 are 181 days and Aug 29 -> Feb 28 are 179 days under 30E/360.
    G-Sec practice (and BondCore) pays the fixed half-coupon every regular period; QuantLib's
    FixedRateBond pays rate x day-count fraction. Accrued interest agrees; the price differs only
    by that coupon convention, and BondCore matches the from-scratch fixed-coupon reference."""
    b = B(maturity_date=date(2032, 2, 29), issue_date=date(2022, 2, 28))
    s, y = date(2028, 2, 29), 0.068
    q = ql_price(b, s, y)
    amounts = {round(cf.amount(), 10) for cf in q["bond"].cashflows() if ql.as_coupon(cf)}
    assert amounts == {3.625, 3.6048611111, 3.6451388889}  # QuantLib: 7.25 * 179/360 and 7.25 * 181/360
    ours = price_from_yield(b, s, y)
    assert {cf.coupon for cf in ours.cashflows.flows} == {Decimal("3.6250000000")}
    assert abs(float(ours.accrued_interest) - q["accrued"]) < 1e-9
    dirty, _ = reference_gsec("7.25", b.maturity_date, s, "0.068")
    assert abs(ours.dirty_price - dirty) <= Decimal("1e-9")
    assert abs(float(ours.clean_price) - q["clean"]) < 1e-4  # measured 1.96e-5, the convention effect


def test_settlement_on_or_after_maturity_rejected():
    b = indian_gsec("X", "7.00", date(2030, 6, 15))
    for s in (date(2030, 6, 15), date(2030, 6, 16)):
        with pytest.raises(EngineError):
            price_from_yield(b, s, Decimal("0.07"))


def test_price_with_no_yield_in_range_is_an_error_not_a_guess():
    b = indian_gsec("X", "7.00", date(2030, 6, 15))
    with pytest.raises(EngineError):
        yield_from_price(b, date(2026, 12, 4), Decimal("1000000"))
    with pytest.raises(EngineError):
        yield_from_price(b, date(2026, 12, 4), Decimal("0"))  # found in audit: returned 2172% before the fix
    with pytest.raises(EngineError):
        yield_from_price(b, date(2026, 12, 4), Decimal("0.5"))  # implied yield far above the 500% bound
    tb = indian_tbill("91D", date(2027, 3, 5), issue_date=date(2026, 12, 4))
    with pytest.raises(EngineError):
        yield_from_price(tb, date(2026, 12, 4), Decimal("10"))  # money-market yield ~3600%
