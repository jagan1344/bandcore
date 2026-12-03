"""Scenario analysis: deterministic yield / curve shocks and full revaluation.

Every scenario is a *hypothetical* input. Results carry ``synthetic_inputs=True``
so the API and dashboard label them as such.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum

from .cashflows import build_cashflows
from .curves import Curve, ShiftedCurve, dirty_price_on_curve
from .errors import EngineError
from .instruments import Bond
from .pricing import dirty_price_from_yield, risk_from_yield, solve_yield


class ShockKind(str, Enum):
    PARALLEL = "PARALLEL"
    STEEPENER = "STEEPENER"  # short end down / long end up around a pivot
    FLATTENER = "FLATTENER"
    BUTTERFLY = "BUTTERFLY"  # wings up, belly down (positive size)


@dataclass(frozen=True)
class Shock:
    kind: ShockKind
    size_bp: float
    pivot_years: float = 5.0
    name: str = ""

    def bp_at(self, t: float) -> float:
        s = self.size_bp
        if self.kind is ShockKind.PARALLEL:
            return s
        if self.kind in (ShockKind.STEEPENER, ShockKind.FLATTENER):
            sign = 1.0 if self.kind is ShockKind.STEEPENER else -1.0
            # linear twist: -s/2 at t=0, 0 at pivot, +s/2 at 2*pivot, capped
            x = max(min((t - self.pivot_years) / self.pivot_years, 1.0), -1.0)
            return sign * s * x / 2.0
        if self.kind is ShockKind.BUTTERFLY:
            x = min(abs(t - self.pivot_years) / self.pivot_years, 1.0)
            return s * (2 * x - 1)
        raise EngineError(f"Unknown shock {self.kind}")


STANDARD_SHOCKS = (
    Shock(ShockKind.PARALLEL, -200, name="-200bp parallel"),
    Shock(ShockKind.PARALLEL, -100, name="-100bp parallel"),
    Shock(ShockKind.PARALLEL, -25, name="-25bp parallel"),
    Shock(ShockKind.PARALLEL, 25, name="+25bp parallel"),
    Shock(ShockKind.PARALLEL, 100, name="+100bp parallel"),
    Shock(ShockKind.PARALLEL, 200, name="+200bp parallel"),
    Shock(ShockKind.STEEPENER, 50, name="Bear steepener 50bp"),
    Shock(ShockKind.FLATTENER, 50, name="Flattener 50bp"),
)


@dataclass(frozen=True)
class ScenarioOutcome:
    name: str
    shock_bp_at_maturity: float
    base_dirty: float
    shocked_dirty: float
    pnl_per_100: float
    pct_change: float
    approx_duration_convexity: float  # 2nd-order Taylor estimate of pct change
    base_yield: float
    shocked_yield: float
    synthetic_inputs: bool = True


def run_yield_scenarios(bond: Bond, settlement: date, base_yield: float, shocks=STANDARD_SHOCKS):
    """Shock the bond's own YTM (a yield shock equals the shock evaluated at maturity)."""
    cfs = build_cashflows(bond, settlement)
    p0 = dirty_price_from_yield(cfs, base_yield)
    risk = risk_from_yield(cfs, base_yield)
    md, cx = float(risk.modified_duration), float(risk.convexity)
    t_mat = cfs.flows[-1].curve_time
    out = []
    for sh in shocks:
        dy = sh.bp_at(t_mat) / 10_000.0
        p1 = dirty_price_from_yield(cfs, base_yield + dy)
        out.append(
            ScenarioOutcome(
                name=sh.name or f"{sh.kind.value} {sh.size_bp:+g}bp",
                shock_bp_at_maturity=dy * 1e4,
                base_dirty=p0,
                shocked_dirty=p1,
                pnl_per_100=p1 - p0,
                pct_change=(p1 - p0) / p0,
                approx_duration_convexity=-md * dy + 0.5 * cx * dy * dy,
                base_yield=base_yield,
                shocked_yield=base_yield + dy,
            )
        )
    return out


def run_curve_scenarios(bond: Bond, settlement: date, curve: Curve, shocks=STANDARD_SHOCKS):
    """Full revaluation of every cash flow on a shocked term structure."""
    cfs = build_cashflows(bond, settlement)
    p0 = dirty_price_on_curve(cfs, curve)
    y0, _ = solve_yield(cfs, p0)
    risk = risk_from_yield(cfs, y0)
    md, cx = float(risk.modified_duration), float(risk.convexity)
    t_mat = cfs.flows[-1].curve_time
    out = []
    for sh in shocks:
        shocked = ShiftedCurve(curve, sh.bp_at)
        p1 = dirty_price_on_curve(cfs, shocked)
        y1, _ = solve_yield(cfs, p1)
        dy = y1 - y0
        out.append(
            ScenarioOutcome(
                name=sh.name or f"{sh.kind.value} {sh.size_bp:+g}bp",
                shock_bp_at_maturity=sh.bp_at(t_mat),
                base_dirty=p0,
                shocked_dirty=p1,
                pnl_per_100=p1 - p0,
                pct_change=(p1 - p0) / p0,
                approx_duration_convexity=-md * dy + 0.5 * cx * dy * dy,
                base_yield=y0,
                shocked_yield=y1,
            )
        )
    return out
