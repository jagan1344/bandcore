"""Day-count and schedule tests with independently hand-computed references."""

from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from bondcore.engine.calendar import BusinessDayConvention, HolidayCalendar, register_calendar
from bondcore.engine.daycount import DayCount, day_count_days, year_fraction
from bondcore.engine.errors import InvalidBondError, InvalidSettlementError
from bondcore.engine.instruments import Bond, BondType, YieldConvention, indian_gsec
from bondcore.engine.schedule import add_months, generate_schedule
from bondcore.engine.cashflows import build_cashflows


class TestDayCounts:
    def test_30e360_end_of_month(self):
        # 30E/360: day 31 -> 30 on both ends; Feb 28 is not adjusted
        assert day_count_days(DayCount.THIRTY_E_360, date(2024, 1, 31), date(2024, 3, 31)) == 60
        assert day_count_days(DayCount.THIRTY_E_360, date(2023, 2, 28), date(2023, 3, 31)) == 32
        assert day_count_days(DayCount.THIRTY_E_360, date(2024, 1, 15), date(2024, 7, 15)) == 180

    def test_30360_us_rule(self):
        # 30/360 bond basis: d2=31 becomes 30 only if d1 >= 30
        assert day_count_days(DayCount.THIRTY_360_US, date(2024, 1, 30), date(2024, 3, 31)) == 60
        assert day_count_days(DayCount.THIRTY_360_US, date(2024, 1, 15), date(2024, 3, 31)) == 76
        assert day_count_days(DayCount.THIRTY_E_360, date(2024, 1, 15), date(2024, 3, 31)) == 75

    def test_act_act_isda_across_leap_year(self):
        # ISDA example style: 2 days in 2023 (365 basis) + 1 day in 2024 (366 basis)
        yf = year_fraction(DayCount.ACT_ACT_ISDA, date(2023, 12, 30), date(2024, 1, 2))
        assert yf == Fraction(2, 365) + Fraction(1, 366)

    def test_act_act_icma(self):
        yf = year_fraction(
            DayCount.ACT_ACT_ICMA, date(2024, 1, 15), date(2024, 3, 1),
            ref_start=date(2024, 1, 15), ref_end=date(2024, 7, 15), frequency=2,
        )
        assert yf == Fraction(46, 182 * 2)

    def test_act365_act360(self):
        assert year_fraction(DayCount.ACT_365F, date(2024, 1, 1), date(2025, 1, 1)) == Fraction(366, 365)
        assert year_fraction(DayCount.ACT_360, date(2024, 1, 1), date(2024, 1, 31)) == Fraction(30, 360)


class TestSchedule:
    def test_add_months_no_drift(self):
        assert add_months(date(2033, 8, 31), -6) == date(2033, 2, 28)
        assert add_months(date(2033, 8, 31), -12) == date(2032, 8, 31)
        assert add_months(date(2024, 2, 29), 12) == date(2025, 2, 28)
        assert add_months(date(2023, 2, 28), 6, end_of_month=True) == date(2023, 8, 31)

    def test_regular_schedule_chronological_and_ends_at_maturity(self):
        b = indian_gsec("7.26% GS 2033", "7.26", date(2033, 8, 22), issue_date=date(2023, 8, 22))
        periods = generate_schedule(b)
        assert len(periods) == 20
        assert periods[0].accrual_start == date(2023, 8, 22)
        assert periods[-1].accrual_end == date(2033, 8, 22)
        ends = [p.accrual_end for p in periods]
        assert ends == sorted(ends)
        assert all(p.regular for p in periods)
        assert all(a.accrual_end == b_.accrual_start for a, b_ in zip(periods, periods[1:]))

    def test_short_front_stub(self):
        b = indian_gsec("NEW", "7.00", date(2030, 6, 15), issue_date=date(2025, 3, 1))
        periods = generate_schedule(b)
        first = periods[0]
        assert first.accrual_start == date(2025, 3, 1)
        assert first.accrual_end == date(2025, 6, 15)
        assert not first.regular
        cfs = build_cashflows(b, date(2025, 3, 1))
        # 30E/360 days 2025-03-01 -> 2025-06-15 = 104 ; coupon = 7 * 104/360
        assert abs(cfs.flows[0].coupon - Decimal(7) * Decimal(104) / Decimal(360)) < Decimal("1e-24")

    def test_long_front_stub(self):
        b = Bond(
            identifier="LONGSTUB", coupon_rate=Decimal("0.06"), maturity_date=date(2030, 6, 15),
            issue_date=date(2024, 10, 1), first_coupon_date=date(2025, 6, 15), frequency=2,
            day_count=DayCount.ACT_ACT_ICMA,
        ).validate()
        periods = generate_schedule(b)
        first = periods[0]
        assert first.accrual_end == date(2025, 6, 15)
        assert len(first.segments) == 2 and not first.regular
        cfs = build_cashflows(b, date(2024, 10, 1))
        # ICMA long stub: 3 + (Dec15->Oct1 part) ... fraction = 1 + days(Oct1,Dec15)/days(Jun15,Dec15)
        expected_periods = Fraction(1) + Fraction((date(2024, 12, 15) - date(2024, 10, 1)).days,
                                                   (date(2024, 12, 15) - date(2024, 6, 15)).days)
        expected = Decimal(6) / 2 * (Decimal(expected_periods.numerator) / Decimal(expected_periods.denominator))
        assert abs(cfs.flows[0].coupon - expected) < Decimal("1e-24")

    def test_back_stub(self):
        b = Bond(
            identifier="BACKSTUB", coupon_rate=Decimal("0.08"), maturity_date=date(2030, 9, 1),
            issue_date=date(2025, 6, 15), penultimate_coupon_date=date(2030, 6, 15), frequency=2,
        ).validate()
        periods = generate_schedule(b)
        assert periods[-1].accrual_start == date(2030, 6, 15)
        assert periods[-1].accrual_end == date(2030, 9, 1)
        assert not periods[-1].regular
        assert periods[0].regular

    def test_off_cycle_first_coupon_rejected(self):
        bond = Bond(identifier="X", coupon_rate=Decimal("0.05"), maturity_date=date(2030, 6, 15),
                    issue_date=date(2025, 1, 1), first_coupon_date=date(2025, 7, 1))
        with pytest.raises(InvalidBondError):
            generate_schedule(bond)

    def test_leap_year_maturity_eom(self):
        b = Bond(identifier="EOM", coupon_rate=Decimal("0.05"), maturity_date=date(2028, 2, 29),
                 issue_date=date(2024, 2, 29), end_of_month=True, day_count=DayCount.ACT_ACT_ICMA).validate()
        ends = [p.accrual_end for p in generate_schedule(b)]
        assert date(2026, 8, 31) in ends and date(2027, 2, 28) in ends and ends[-1] == date(2028, 2, 29)

    def test_business_day_adjustment_only_moves_payment_date(self):
        cal = HolidayCalendar("TEST_CAL", frozenset({date(2026, 8, 24)}))
        register_calendar(cal)
        b = indian_gsec("ADJ", "7", date(2030, 2, 22), issue_date=date(2025, 2, 22), calendar="TEST_CAL",
                        business_day_convention=BusinessDayConvention.FOLLOWING)
        p = [x for x in generate_schedule(b) if x.accrual_end == date(2026, 8, 22)][0]
        assert p.accrual_end == date(2026, 8, 22)  # Saturday, unadjusted accrual
        assert p.payment_date == date(2026, 8, 25)  # Sat -> Mon 24 is holiday -> Tue 25

    def test_no_cashflow_after_maturity_and_validation(self):
        b = indian_gsec("7.10% GS 2034", "7.10", date(2034, 4, 8))
        cfs = build_cashflows(b, date(2026, 11, 30))
        assert all(f.payment_date <= b.maturity_date for f in cfs.flows)
        assert cfs.flows[-1].principal == Decimal(100)
        with pytest.raises(InvalidSettlementError):
            build_cashflows(b, date(2034, 4, 8))
        with pytest.raises(InvalidSettlementError):
            build_cashflows(b.with_(issue_date=date(2024, 4, 8)), date(2024, 1, 1))


class TestInvalidBonds:
    @pytest.mark.parametrize("kwargs", [
        dict(face_value=Decimal(0)),
        dict(coupon_rate=Decimal("-0.01")),
        dict(coupon_rate=Decimal("7.5")),  # percent passed instead of decimal
        dict(frequency=3),
        dict(issue_date=date(2031, 1, 1)),
        dict(identifier=""),
    ])
    def test_rejected(self, kwargs):
        base = dict(identifier="B", coupon_rate=Decimal("0.07"), maturity_date=date(2030, 1, 1))
        base.update(kwargs)
        with pytest.raises(InvalidBondError):
            Bond(**base).validate()

    def test_tbill_must_be_money_market(self):
        with pytest.raises(InvalidBondError):
            Bond(identifier="T", maturity_date=date(2027, 1, 1), bond_type=BondType.TBILL,
                 yield_convention=YieldConvention.COMPOUNDED).validate()
