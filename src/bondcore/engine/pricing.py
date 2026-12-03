"""Yield-based pricing, yield-to-maturity solver and analytic risk measures.

Numerical design
----------------
* Contractual amounts and accrued interest are exact ``Decimal`` values.
* Discounting uses IEEE-754 double precision. For a 100-face bond the
  relative rounding error of a sum of <= 200 discounted flows is below 1e-13,
  i.e. < 1e-11 in price - four orders of magnitude below the 1e-7 reporting
  tolerance. A Decimal reference implementation
  (:func:`dirty_price_decimal`) is used in the test-suite to verify this.
* Results are quantised to fixed decimal places (``PRICE_DP``, ``YIELD_DP``)
  with ROUND_HALF_EVEN, and clean price is derived as ``dirty - accrued`` in
  Decimal, so ``dirty == clean + accrued`` holds exactly in the output.
* All functions are pure; identical inputs produce identical outputs.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

from .cashflows import CashFlowSchedule, build_cashflows
from .errors import ConvergenceError, EngineError
from .instruments import Bond, YieldConvention

PRICE_DP = Decimal("1e-10")
YIELD_DP = Decimal("1e-12")
RISK_DP = Decimal("1e-10")

YTM_TOLERANCE = 1e-12  # |delta y| convergence threshold (decimal yield)
PRICE_TOLERANCE = 1e-9  # |P(y) - P*| per 100 face accepted at convergence
MAX_NEWTON_ITER = 50
YIELD_UPPER_BOUND = 5.0  # 500 % - beyond this the solver reports no solution
YIELD_LOWER_BOUND = -0.5  # -50 % - documented floor for negative-yield support


def q(x: float | Decimal, quantum: Decimal = PRICE_DP) -> Decimal:
    if isinstance(x, float):
        if not math.isfinite(x):
            raise EngineError("Non-finite numerical result")
        x = Decimal(repr(x))
    return x.quantize(quantum, rounding=ROUND_HALF_EVEN)


# --------------------------------------------------------------------------- kernels
def _compounded_price_and_derivs(amounts, times, y: float, m: int):
    """Return (P, dP/dy, d2P/dy2) for P = sum a * (1 + y/m)^(-m t)."""
    base = 1.0 + y / m
    if base <= 0.0:
        raise ConvergenceError(f"Yield {y:.6%} is below the compounding domain (-{m * 100}%)")
    log_base = math.log(base)
    p = d1 = d2 = 0.0
    for a, t in zip(amounts, times):
        v = math.exp(-m * t * log_base)
        p += a * v
        d1 -= a * t * v / base
        d2 += a * t * (t + 1.0 / m) * v / (base * base)
    return p, d1, d2


def _mm_price_and_derivs(redemption: float, t: float, y: float):
    """Money-market: P = R / (1 + y t)."""
    denom = 1.0 + y * t
    if denom <= 0.0:
        raise ConvergenceError("Money-market yield outside valid domain")
    p = redemption / denom
    d1 = -redemption * t / denom**2
    d2 = 2.0 * redemption * t * t / denom**3
    return p, d1, d2


def price_and_derivatives(cfs: CashFlowSchedule, y: float):
    bond = cfs.bond
    if bond.yield_convention is YieldConvention.MONEY_MARKET:
        f = cfs.flows[0]
        return _mm_price_and_derivs(float(f.amount), float(f.yield_time), y)
    return _compounded_price_and_derivs(cfs.amounts, cfs.yield_times, y, bond.compounding)


def dirty_price_from_yield(cfs: CashFlowSchedule, y: float) -> float:
    return price_and_derivatives(cfs, y)[0]


def dirty_price_decimal(cfs: CashFlowSchedule, y: Decimal, prec: int = 40) -> Decimal:
    """High-precision reference implementation used to verify the float kernel."""
    bond = cfs.bond
    with localcontext() as ctx:
        ctx.prec = prec
        if bond.yield_convention is YieldConvention.MONEY_MARKET:
            f = cfs.flows[0]
            t = Decimal(f.yield_time.numerator) / Decimal(f.yield_time.denominator)
            return f.amount / (1 + y * t)
        m = Decimal(bond.compounding)
        base = 1 + y / m
        total = Decimal(0)
        for f in cfs.flows:
            t = Decimal(f.yield_time.numerator) / Decimal(f.yield_time.denominator)
            total += f.amount * (base ** (-m * t))
        return +total


# --------------------------------------------------------------------------- solver
@dataclass(frozen=True)
class SolverReport:
    method: str
    iterations: int
    residual: float


def solve_yield(cfs: CashFlowSchedule, dirty_target: float) -> tuple[float, SolverReport]:
    """Solve P(y) = dirty_target. Newton-Raphson with analytic derivative,
    falling back to Brent's method on a bracketed interval."""
    if not math.isfinite(dirty_target) or dirty_target <= 0:
        raise ConvergenceError("Target price must be positive and finite")
    bond = cfs.bond
    if bond.yield_convention is YieldConvention.MONEY_MARKET:
        f = cfs.flows[0]
        t = float(f.yield_time)
        y = (float(f.amount) / dirty_target - 1.0) / t
        if not YIELD_LOWER_BOUND <= y <= YIELD_UPPER_BOUND:
            raise ConvergenceError(f"Implied money-market yield {y:.2%} is outside [{YIELD_LOWER_BOUND:.0%}, {YIELD_UPPER_BOUND:.0%}]")
        resid = _mm_price_and_derivs(float(f.amount), t, y)[0] - dirty_target
        return y, SolverReport("closed_form", 0, resid)

    m = bond.compounding
    lower = max(-m * 0.999, YIELD_LOWER_BOUND)
    total_cf = sum(cfs.amounts)
    # Initial guess: simple yield approximation from total undiscounted cash
    horizon = max(cfs.yield_times[-1], 1e-6)
    y = (total_cf / dirty_target - 1.0) / horizon
    y = min(max(y, lower * 0.5), 1.0)

    for it in range(1, MAX_NEWTON_ITER + 1):
        p, d1, _ = price_and_derivatives(cfs, y)
        diff = p - dirty_target
        if d1 == 0.0 or not math.isfinite(d1):
            break
        step = diff / d1
        y_new = y - step
        # keep iterate inside the domain
        while y_new <= lower:
            step *= 0.5
            y_new = y - step
        if abs(y_new - y) < YTM_TOLERANCE:
            resid = dirty_price_from_yield(cfs, y_new) - dirty_target
            # a Newton root outside the documented range is not accepted: the bracketed
            # solver below then reports that no yield in range reproduces the price
            if abs(resid) <= PRICE_TOLERANCE * max(1.0, dirty_target / 100.0) and lower < y_new <= YIELD_UPPER_BOUND:
                return y_new, SolverReport("newton", it, resid)
            break
        y = y_new

    return _brent(cfs, dirty_target, lower + 1e-9, YIELD_UPPER_BOUND)


def _brent(cfs: CashFlowSchedule, target: float, a: float, b: float) -> tuple[float, SolverReport]:
    from scipy.optimize import brentq

    def g(y: float) -> float:
        return dirty_price_from_yield(cfs, y) - target

    ga, gb = g(a), g(b)
    if ga * gb > 0:
        raise ConvergenceError(
            "No yield in [{:.2%}, {:.0%}] reproduces dirty price {:.6f}".format(a, b, target)
        )
    root, res = brentq(g, a, b, xtol=1e-14, rtol=4 * 2.220446049250313e-16, maxiter=500, full_output=True)
    if not res.converged:
        raise ConvergenceError("Brent solver did not converge")
    return root, SolverReport("brent", res.iterations, g(root))


# --------------------------------------------------------------------------- results
@dataclass(frozen=True)
class RiskMetrics:
    macaulay_duration: Decimal  # years
    modified_duration: Decimal  # years
    convexity: Decimal  # years^2
    dv01: Decimal  # price change per 100 face for a 1bp fall in yield
    pv01_per_face: Decimal  # DV01 scaled to the bond's face value


@dataclass(frozen=True)
class PricingResult:
    bond_id: str
    settlement: date
    method: str
    clean_price: Decimal
    dirty_price: Decimal
    accrued_interest: Decimal
    ytm: Decimal  # decimal fraction, convention given by yield_convention / compounding
    yield_convention: str
    compounding: int | None
    risk: RiskMetrics
    cashflows: CashFlowSchedule
    solver: SolverReport | None = None
    diagnostics: dict = field(default_factory=dict)


def risk_from_yield(cfs: CashFlowSchedule, y: float) -> RiskMetrics:
    p, d1, d2 = price_and_derivatives(cfs, y)
    bond = cfs.bond
    modified = -d1 / p
    convexity = d2 / p
    if bond.yield_convention is YieldConvention.MONEY_MARKET:
        macaulay = float(cfs.flows[0].yield_time)
    else:
        macaulay = modified * (1.0 + y / bond.compounding)
    dv01 = -d1 * 1e-4
    return RiskMetrics(
        macaulay_duration=q(macaulay, RISK_DP),
        modified_duration=q(modified, RISK_DP),
        convexity=q(convexity, RISK_DP),
        dv01=q(dv01, RISK_DP),
        pv01_per_face=q(dv01 * float(bond.face_value) / 100.0, RISK_DP),
    )


def _assemble(cfs: CashFlowSchedule, y: float, dirty: float, method: str, solver=None, **diag) -> PricingResult:
    bond = cfs.bond
    dirty_q = q(dirty)
    accrued_q = q(cfs.accrued)
    return PricingResult(
        bond_id=bond.identifier,
        settlement=cfs.settlement,
        method=method,
        clean_price=dirty_q - accrued_q,
        dirty_price=dirty_q,
        accrued_interest=accrued_q,
        ytm=q(y, YIELD_DP),
        yield_convention=bond.yield_convention.value,
        compounding=None if bond.yield_convention is YieldConvention.MONEY_MARKET else bond.compounding,
        risk=risk_from_yield(cfs, y),
        cashflows=cfs,
        solver=solver,
        diagnostics=diag,
    )


def price_from_yield(bond: Bond, settlement: date, ytm: float | Decimal) -> PricingResult:
    """Price a bond from its yield to maturity."""
    y = float(ytm)
    if not math.isfinite(y):
        raise EngineError("Yield must be finite")
    cfs = build_cashflows(bond, settlement)
    dirty = dirty_price_from_yield(cfs, y)
    return _assemble(cfs, y, dirty, "yield")


def yield_from_price(bond: Bond, settlement: date, clean_price: float | Decimal) -> PricingResult:
    """Solve the yield to maturity implied by a clean price (per 100 face)."""
    if not Decimal(str(clean_price)) > 0:
        raise ConvergenceError("Clean price must be positive")
    cfs = build_cashflows(bond, settlement)
    dirty_target = Decimal(str(clean_price)) + cfs.accrued
    y, report = solve_yield(cfs, float(dirty_target))
    # report the price implied by the input exactly (not the re-priced float)
    dirty_q = q(dirty_target)
    res = _assemble(cfs, y, float(dirty_target), "price", solver=report)
    if res.dirty_price != dirty_q:  # pragma: no cover - defensive
        raise EngineError("Price round-trip mismatch")
    return res
