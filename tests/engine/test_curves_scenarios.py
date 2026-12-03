"""Curve discounting, NSS fitting, par curve, key-rate risk, scenarios, batch, elasticity.

Synthetic inputs in this file are test fixtures only (generated from known
parameters so that the expected answer is known exactly)."""

import math
import random
from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pytest

from bondcore.engine.batch import batch_dirty_prices, batch_yields, pack
from bondcore.engine.cashflows import build_cashflows
from bondcore.engine.curves import (
    CONTINUOUS, FitObservation, NSSCurve, ZeroCurve, dirty_price_on_curve, fit_nss, key_rate_dv01,
    price_on_curve, solve_z_spread, validate_curve,
)
from bondcore.engine.daycount import DayCount
from bondcore.engine.elasticity import DemandObservation, constant_elasticity_demand, estimate_elasticity
from bondcore.engine.errors import CurveError
from bondcore.engine.instruments import Bond, BondType, indian_gsec, indian_tbill
from bondcore.engine.pricing import dirty_price_from_yield, price_from_yield, yield_from_price
from bondcore.engine.scenario import Shock, ShockKind, run_curve_scenarios, run_yield_scenarios

SETTLE = date(2026, 11, 30)


def test_flat_curve_zero_bond_equals_yield_pricing():
    b = Bond(identifier="Z", maturity_date=date(2036, 5, 30), bond_type=BondType.ZERO,
             day_count=DayCount.ACT_365F, yield_frequency=2).validate()
    curve = ZeroCurve((0.5, 30.0), (0.07, 0.07), compounding=2)
    on_curve = price_on_curve(b, SETTLE, curve)
    on_yield = price_from_yield(b, SETTLE, 0.07)
    assert abs(on_curve.dirty_price - on_yield.dirty_price) < Decimal("1e-9")
    assert abs(float(on_curve.ytm) - 0.07) < 1e-10


def test_term_structure_differs_from_single_yield():
    """Each cash flow is discounted at its own tenor; an upward sloping curve
    must price differently from a single flat yield equal to the long rate."""
    b = indian_gsec("7.10% GS 2034", "7.10", date(2034, 4, 8))
    steep = ZeroCurve((0.25, 1, 5, 10), (0.055, 0.06, 0.068, 0.072))
    flat = ZeroCurve((0.25, 10), (0.072, 0.072))
    assert price_on_curve(b, SETTLE, steep).dirty_price > price_on_curve(b, SETTLE, flat).dirty_price


def test_par_yield_on_flat_periodic_curve():
    curve = ZeroCurve((0.5, 40), (0.068, 0.068), compounding=2)
    for t in (1, 5, 10, 30):
        assert abs(curve.par_yield(t, 2) - 0.068) < 1e-12


def test_log_linear_and_linear_interpolation_hit_nodes():
    for interp in ("linear_zero", "log_linear_df"):
        c = ZeroCurve((1, 2, 5), (0.06, 0.065, 0.07), interpolation=interp)
        for t, r in ((1, 0.06), (2, 0.065), (5, 0.07)):
            assert abs(c.zero_rate(t) - r) < 1e-12
        assert c.discount_factor(0) == 1.0
        dfs = [c.discount_factor(t) for t in np.linspace(0.1, 20, 100)]
        assert all(a > b for a, b in zip(dfs, dfs[1:]))


def test_bad_curves_rejected():
    with pytest.raises(CurveError):
        ZeroCurve((1, 1), (0.05, 0.06))
    with pytest.raises(CurveError):
        ZeroCurve((1, 2), (0.05, float("nan")))
    with pytest.raises(CurveError):
        NSSCurve(0.07, -0.01, 0, 0, -1, 2)
    assert validate_curve(ZeroCurve((1, 30), (0.06, 0.07))) == []
    assert validate_curve(ZeroCurve((1, 30), (0.06, 0.9)))  # implausible


def test_nss_fit_recovers_known_curve():
    true = NSSCurve(0.0735, -0.0183, 0.0466, 0.0292, 20.0, 2.13)  # synthetic fixture parameters
    rnd = random.Random(5)
    obs = []
    for i in range(25):
        mat = SETTLE + timedelta(days=rnd.randint(200, 39 * 365))
        b = indian_gsec(f"S{i}", Decimal(rnd.randint(550, 780)) / 100, mat)
        cfs = build_cashflows(b, SETTLE)
        clean = dirty_price_on_curve(cfs, true) - float(cfs.accrued)
        obs.append(FitObservation(b, SETTLE, clean))
    fit = fit_nss(obs)
    assert fit.rmse_yield_bp < 0.5
    for t in (0.5, 2, 5, 10, 30):
        assert abs(fit.curve.zero_rate(t) - true.zero_rate(t)) < 2e-4


def test_key_rate_dv01_sums_to_parallel():
    b = indian_gsec("7.18% GS 2037", "7.18", date(2037, 7, 24))
    c = ZeroCurve((0.25, 1, 2, 5, 10, 20, 30), (0.058, 0.061, 0.064, 0.068, 0.071, 0.073, 0.074))
    cfs = build_cashflows(b, SETTLE)
    krd = key_rate_dv01(cfs, c)
    res = price_on_curve(b, SETTLE, c)
    assert abs(sum(krd.values()) - res.diagnostics["curve_dv01"]) < 1e-8  # third-order cross terms
    assert krd[10.0] > krd[2.0] > 0


def test_z_spread_round_trip():
    b = indian_gsec("Z", "7.00", date(2035, 6, 1))
    c = ZeroCurve((1, 10), (0.065, 0.07))
    cfs = build_cashflows(b, SETTLE)
    target = dirty_price_on_curve(cfs, c, 0.0035)
    assert abs(solve_z_spread(cfs, c, target) - 0.0035) < 1e-10


def test_yield_scenarios_monotone_and_taylor():
    b = indian_gsec("7.10% GS 2034", "7.10", date(2034, 4, 8))
    outs = {o.name: o for o in run_yield_scenarios(b, SETTLE, 0.0712)}
    assert outs["+100bp parallel"].pnl_per_100 < 0 < outs["-100bp parallel"].pnl_per_100
    for name in ("+25bp parallel", "-25bp parallel"):
        o = outs[name]
        assert abs(o.pct_change - o.approx_duration_convexity) < 2e-5
    assert all(o.synthetic_inputs for o in outs.values())


def test_curve_scenarios_full_revaluation():
    b = indian_gsec("7.34% GS 2064", "7.34", date(2064, 4, 22))
    c = ZeroCurve((0.25, 1, 5, 10, 30, 40), (0.058, 0.061, 0.068, 0.071, 0.074, 0.075))
    outs = run_curve_scenarios(b, SETTLE, c, [Shock(ShockKind.PARALLEL, 300), Shock(ShockKind.STEEPENER, 100)])
    assert outs[0].pnl_per_100 < 0 and outs[1].pnl_per_100 < 0
    # convexity: Taylor approximation error grows with shock size but sign is right
    assert outs[0].pct_change > -float(price_from_yield(b, SETTLE, outs[0].base_yield).risk.modified_duration) * 0.03


def test_batch_matches_scalar():
    rnd = random.Random(1)
    bonds = [indian_gsec(f"B{i}", Decimal(rnd.randint(500, 800)) / 100, SETTLE + timedelta(days=rnd.randint(30, 14000)))
             for i in range(200)]
    bonds.append(indian_tbill("TB", SETTLE + timedelta(days=91), issue_date=SETTLE))
    settles = [SETTLE] * len(bonds)
    pb = pack(bonds, settles)
    ys = np.array([rnd.uniform(0.05, 0.08) for _ in bonds])
    prices = batch_dirty_prices(pb, ys)
    for i in range(0, len(bonds), 17):
        assert abs(prices[i] - dirty_price_from_yield(pb.schedules[i], ys[i])) < 1e-10
    clean = prices - pb.accrued
    ys_back = batch_yields(pb, clean)
    assert np.max(np.abs(ys_back - ys)) < 1e-10
    one = yield_from_price(bonds[5], SETTLE, Decimal(repr(float(clean[5]))))
    assert abs(float(one.ytm) - ys_back[5]) < 1e-10


class TestElasticity:
    def test_recovers_synthetic_elasticity(self):
        rnd = random.Random(3)
        obs = []
        for i in range(200):
            p = math.exp(rnd.gauss(0, 0.01))
            q = 2.5 * p ** (-3.0) * math.exp(rnd.gauss(0, 0.02))
            obs.append(DemandObservation(f"s{i}", q, p, observed=False))
        est = estimate_elasticity(obs)
        assert est.data_category == "SYNTHETIC"
        assert not est.reliable  # synthetic data is never reported as reliable
        assert abs(est.elasticity + 3.0) < 3 * est.std_error + 0.1
        assert est.ci95[0] < -3.0 < est.ci95[1] or abs(est.elasticity + 3) < 0.2

    def test_insufficient_data(self):
        est = estimate_elasticity([DemandObservation("a", 2.0, 1.0), DemandObservation("b", 2.1, 1.0)])
        assert est.elasticity is None and not est.reliable
        est2 = estimate_elasticity([DemandObservation(str(i), 2.0 + i, 1.0) for i in range(5)])
        assert est2.elasticity is None  # no price variation -> not identified

    def test_small_observed_sample_flagged(self):
        obs = [DemandObservation(str(i), 2 + 0.1 * i, 1 + 0.001 * i) for i in range(10)]
        est = estimate_elasticity(obs)
        assert est.data_category == "OBSERVED" and not est.reliable
        assert any("Only 10 observations" in w for w in est.warnings)

    def test_scenario_curve_labelled_synthetic(self):
        rows = constant_elasticity_demand(100, 3.0, -2.0, [99, 100, 101])
        assert all(r["synthetic"] for r in rows)
        assert rows[0]["quantity"] > rows[1]["quantity"] > rows[2]["quantity"]
