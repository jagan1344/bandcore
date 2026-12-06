"""Independent validation against QuantLib (an established open-source library).

BondCore does not call QuantLib at runtime; QuantLib is a test-only reference.
Bonds are generated from a fixed seed across frequencies, day counts,
settlement dates and stub configurations.
"""

import random
from datetime import date, timedelta
from decimal import Decimal

import pytest

ql = pytest.importorskip("QuantLib")

from bondcore.engine.daycount import DayCount  # noqa: E402
from bondcore.engine.instruments import Bond  # noqa: E402
from bondcore.engine.pricing import price_from_yield, yield_from_price  # noqa: E402

QL_DC = {
    DayCount.THIRTY_E_360: lambda: ql.Thirty360(ql.Thirty360.European),
    DayCount.THIRTY_360_US: lambda: ql.Thirty360(ql.Thirty360.BondBasis),
    DayCount.ACT_ACT_ICMA: lambda: ql.ActualActual(ql.ActualActual.ISMA),
}
QL_FREQ = {1: ql.Annual, 2: ql.Semiannual, 4: ql.Quarterly, 12: ql.Monthly}


def qd(d: date) -> "ql.Date":
    return ql.Date(d.day, d.month, d.year)


def ql_bond(b: Bond, settle: date):
    ql.Settings.instance().evaluationDate = qd(settle)
    tenor = ql.Period(QL_FREQ[b.frequency])
    issue = b.issue_date
    builder = ql.MakeSchedule(
        effectiveDate=qd(issue), terminationDate=qd(b.maturity_date), tenor=tenor,
        calendar=ql.NullCalendar(), convention=ql.Unadjusted, terminalDateConvention=ql.Unadjusted,
        rule=ql.DateGeneration.Backward, endOfMonth=False,
        firstDate=qd(b.first_coupon_date) if b.first_coupon_date else ql.Date(),
    )
    dc = QL_DC[b.day_count]()
    bond = ql.FixedRateBond(0, 100.0, builder, [float(b.coupon_rate)], dc, ql.Unadjusted, 100.0, qd(issue))
    return bond, dc


def _cases(n=80, seed=2024):
    rnd = random.Random(seed)
    cases = []
    for i in range(n):
        freq = rnd.choice([1, 2, 2, 2, 4])
        dc = rnd.choice(list(QL_DC))
        step = 12 // freq
        maturity = date(2027, 1, 1) + timedelta(days=rnd.randint(0, 30 * 365))
        if maturity.day > 28:
            maturity = maturity.replace(day=28)
        issue = maturity.replace(year=maturity.year - rnd.randint(3, 30))
        first = None
        if rnd.random() < 0.3:  # irregular front stub
            issue = issue + timedelta(days=rnd.randint(5, 25 * step))
        settle = issue + timedelta(days=rnd.randint(0, (maturity - issue).days - 2))
        coupon = Decimal(rnd.randint(25, 1400)) / Decimal(10000)
        y = rnd.uniform(-0.005, 0.14)
        b = Bond(identifier=f"Q{i}", coupon_rate=coupon, maturity_date=maturity, issue_date=issue,
                 first_coupon_date=first, frequency=freq, day_count=dc).validate()
        cases.append((b, settle, y))
    return cases


@pytest.mark.parametrize("bond,settle,y", _cases())
def test_against_quantlib(bond, settle, y):
    qb, dc = ql_bond(bond, settle)
    freq = QL_FREQ[bond.frequency]
    ours = price_from_yield(bond, settle, y)

    ql_clean = qb.cleanPrice(y, dc, ql.Compounded, freq, qd(settle))
    ql_accr = qb.accruedAmount(qd(settle))
    rate = ql.InterestRate(y, dc, ql.Compounded, freq)
    ql_mod = ql.BondFunctions.duration(qb, rate, ql.Duration.Modified, qd(settle))
    ql_mac = ql.BondFunctions.duration(qb, rate, ql.Duration.Macaulay, qd(settle))
    ql_cx = ql.BondFunctions.convexity(qb, rate, qd(settle))

    assert abs(float(ours.accrued_interest) - ql_accr) < 1e-9, "accrued"
    assert abs(float(ours.clean_price) - ql_clean) < 1e-8, "clean price"
    assert abs(float(ours.risk.modified_duration) - ql_mod) < 1e-7, "modified duration"
    assert abs(float(ours.risk.macaulay_duration) - ql_mac) < 1e-7, "macaulay duration"
    assert abs(float(ours.risk.convexity) - ql_cx) < 1e-5, "convexity"

    # yield solve against QuantLib's solver
    ql_y = qb.bondYield(ql.BondPrice(ql_clean, ql.BondPrice.Clean), dc, ql.Compounded, freq, qd(settle), 1e-12, 200)
    back = yield_from_price(bond, settle, Decimal(repr(ql_clean)))
    assert abs(float(back.ytm) - ql_y) < 1e-8


def test_known_gap_30_360_us_settlement_on_the_31st():
    """Documented difference (docs/KNOWN_LIMITATIONS.md): 30/360 US with settlement on the 31st.

    Settlement 31 Mar, coupons on the 13th: 30/360 US counts 108 days accrued but 73 days to the
    next coupon, so the two parts add to 181 in a 180-day period. BondCore discounts the first
    flow over the direct day count (73); QuantLib, like the SIFMA formula DSC = E - A, uses
    180 - 108 = 72. Accrued interest agrees; the price differs by one day of discounting.
    30E/360 (Indian G-Secs) and ACT/ACT are unaffected. If this test fails, the engine changed:
    update the limitation note.
    """
    bond = Bond(identifier="GAP", coupon_rate=Decimal("0.0312"), maturity_date=date(2039, 6, 13),
                issue_date=date(2035, 6, 13), frequency=2, day_count=DayCount.THIRTY_360_US).validate()
    settle, y = date(2039, 3, 31), 0.12045
    qb, dc = ql_bond(bond, settle)
    ours = price_from_yield(bond, settle, y)
    ql_dirty = qb.dirtyPrice(y, dc, ql.Compounded, ql.Semiannual, qd(settle))
    ours_dirty = float(ours.clean_price) + float(ours.accrued_interest)

    assert abs(float(ours.accrued_interest) - qb.accruedAmount(qd(settle))) < 1e-9
    final_flow = 100 + 100 * 0.0312 / 2
    assert abs(ql_dirty - final_flow / (1 + y / 2) ** (72 / 180)) < 1e-9  # QuantLib: E - A days
    assert abs(ours_dirty - final_flow / (1 + y / 2) ** (73 / 180)) < 1e-8  # BondCore: direct count
    assert 0.03 < ql_dirty - ours_dirty < 0.035

    # Same bond settled on the 30th: no gap.
    settle30 = date(2039, 3, 30)
    qb30, dc30 = ql_bond(bond, settle30)
    ql30 = qb30.cleanPrice(y, dc30, ql.Compounded, ql.Semiannual, qd(settle30))
    assert abs(float(price_from_yield(bond, settle30, y).clean_price) - ql30) < 1e-8
