"""Term-structure objects, curve discounting, NSS fitting and par curves.

Conventions
-----------
* Curve time is ACT/365F years from the valuation (settlement) date to the
  cash-flow payment date.
* Zero rates are stored with an explicit compounding convention:
  ``continuous`` or periodic with frequency m (1, 2, 4, 12).
* ``ZeroCurve`` interpolates either linearly in zero rate or log-linearly in
  discount factor; outside the node range zero rates are held flat (documented
  extrapolation). DF(0) = 1.
* ``NSSCurve`` implements Nelson-Siegel-Svensson with parameters expressed as
  decimal rates (0.0735 for 7.35 %), continuously compounded unless stated.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol, Sequence

import numpy as np

from .cashflows import CashFlowSchedule, build_cashflows
from .errors import ConvergenceError, CurveError
from .instruments import Bond
from .pricing import PricingResult, _assemble, solve_yield

CONTINUOUS = 0


def to_continuous(rate: float, t: float, compounding: int) -> float:
    if compounding == CONTINUOUS:
        return rate
    return compounding * math.log1p(rate / compounding)


def from_continuous(rate: float, compounding: int) -> float:
    if compounding == CONTINUOUS:
        return rate
    return compounding * math.expm1(rate / compounding)


class Curve(Protocol):
    def discount_factor(self, t: float) -> float: ...

    def zero_rate(self, t: float, compounding: int = CONTINUOUS) -> float: ...


class _CurveMixin:
    def zero_rate(self, t: float, compounding: int = CONTINUOUS) -> float:
        if t <= 0:
            t = 1e-6
        df = self.discount_factor(t)
        if df <= 0:
            raise CurveError("Non-positive discount factor")
        r = -math.log(df) / t
        return from_continuous(r, compounding)

    def forward_rate(self, t1: float, t2: float) -> float:
        """Continuously compounded instantaneous-average forward between t1 and t2."""
        if t2 <= t1:
            raise CurveError("Forward period must be positive")
        return math.log(self.discount_factor(t1) / self.discount_factor(t2)) / (t2 - t1)

    def par_yield(self, maturity: float, frequency: int = 2) -> float:
        n = int(round(maturity * frequency))
        if n < 1:
            raise CurveError("Par yield needs at least one coupon period")
        dfs = [self.discount_factor(i / frequency) for i in range(1, n + 1)]
        annuity = sum(dfs)
        return frequency * (1.0 - dfs[-1]) / annuity


@dataclass(frozen=True)
class ZeroCurve(_CurveMixin):
    tenors: tuple[float, ...]  # years, strictly increasing, > 0
    rates: tuple[float, ...]  # decimal zero rates under `compounding`
    compounding: int = CONTINUOUS
    interpolation: str = "linear_zero"  # or "log_linear_df"

    def __post_init__(self):
        if len(self.tenors) != len(self.rates) or len(self.tenors) < 1:
            raise CurveError("Curve needs matching, non-empty tenor and rate arrays")
        if any(t <= 0 for t in self.tenors):
            raise CurveError("Curve tenors must be positive")
        if any(b <= a for a, b in zip(self.tenors, self.tenors[1:])):
            raise CurveError("Curve tenors must be strictly increasing")
        if any(not math.isfinite(r) for r in self.rates):
            raise CurveError("Curve rates must be finite")
        if self.interpolation not in ("linear_zero", "log_linear_df"):
            raise CurveError(f"Unknown interpolation {self.interpolation}")
        cc = tuple(to_continuous(r, t, self.compounding) for r, t in zip(self.rates, self.tenors))
        object.__setattr__(self, "_cc", cc)

    def _cc_rate(self, t: float) -> float:
        ts, rs = self.tenors, self._cc  # type: ignore[attr-defined]
        if t <= ts[0]:
            return rs[0]
        if t >= ts[-1]:
            return rs[-1]
        i = bisect_left(ts, t)
        t0, t1 = ts[i - 1], ts[i]
        r0, r1 = rs[i - 1], rs[i]
        if self.interpolation == "linear_zero":
            return r0 + (r1 - r0) * (t - t0) / (t1 - t0)
        # log-linear in DF: ln DF linear in t
        l0, l1 = -r0 * t0, -r1 * t1
        lt = l0 + (l1 - l0) * (t - t0) / (t1 - t0)
        return -lt / t

    def discount_factor(self, t: float) -> float:
        if t <= 0:
            return 1.0
        return math.exp(-self._cc_rate(t) * t)

    def shifted(self, bp: float) -> "ZeroCurve":
        """Parallel shift of the *continuously compounded* zero curve by bp basis points."""
        shift = bp / 10_000.0
        cc = [r + shift for r in self._cc]  # type: ignore[attr-defined]
        return ZeroCurve(self.tenors, tuple(cc), CONTINUOUS, self.interpolation)

    def bumped(self, shifts: Sequence[float]) -> "ZeroCurve":
        """Node-wise shift (in bp) of the continuous zero curve."""
        if len(shifts) != len(self.tenors):
            raise CurveError("Shift vector length must equal number of nodes")
        cc = [r + s / 10_000.0 for r, s in zip(self._cc, shifts)]  # type: ignore[attr-defined]
        return ZeroCurve(self.tenors, tuple(cc), CONTINUOUS, self.interpolation)


@dataclass(frozen=True)
class NSSCurve(_CurveMixin):
    beta0: float
    beta1: float
    beta2: float
    beta3: float
    tau1: float
    tau2: float
    compounding: int = CONTINUOUS  # compounding of the rate produced by the NSS formula

    def __post_init__(self):
        if self.tau1 <= 0 or self.tau2 <= 0:
            raise CurveError("NSS decay parameters tau1, tau2 must be positive")

    def nss_rate(self, t: float) -> float:
        t = max(t, 1e-8)
        x1 = t / self.tau1
        x2 = t / self.tau2
        e1 = math.exp(-x1)
        e2 = math.exp(-x2)
        f1 = (1 - e1) / x1
        f2 = (1 - e2) / x2
        return self.beta0 + self.beta1 * f1 + self.beta2 * (f1 - e1) + self.beta3 * (f2 - e2)

    def discount_factor(self, t: float) -> float:
        if t <= 0:
            return 1.0
        r = to_continuous(self.nss_rate(t), t, self.compounding)
        return math.exp(-r * t)

    def to_zero_curve(self, tenors: Sequence[float]) -> ZeroCurve:
        return ZeroCurve(
            tuple(tenors), tuple(self.zero_rate(t, CONTINUOUS) for t in tenors), CONTINUOUS, "linear_zero"
        )

    @property
    def params(self) -> dict:
        return {
            "beta0": self.beta0,
            "beta1": self.beta1,
            "beta2": self.beta2,
            "beta3": self.beta3,
            "tau1": self.tau1,
            "tau2": self.tau2,
            "compounding": self.compounding,
        }


@dataclass(frozen=True)
class ShiftedCurve(_CurveMixin):
    """Wraps a curve and adds a (possibly tenor-dependent) continuous spread in bp."""

    base: object
    shift_fn: object  # callable t -> bp

    def discount_factor(self, t: float) -> float:
        if t <= 0:
            return 1.0
        return self.base.discount_factor(t) * math.exp(-self.shift_fn(t) / 10_000.0 * t)  # type: ignore


# --------------------------------------------------------------------------- pricing on a curve
def dirty_price_on_curve(cfs: CashFlowSchedule, curve: Curve, z_spread: float = 0.0) -> float:
    total = 0.0
    for f in cfs.flows:
        t = f.curve_time
        df = curve.discount_factor(t)
        if z_spread:
            df *= math.exp(-z_spread * t)
        total += float(f.amount) * df
    return total


def price_on_curve(bond: Bond, settlement: date, curve: Curve) -> PricingResult:
    """Discount each cash flow with the term structure (not a single yield),
    then report the model-implied yield to maturity."""
    cfs = build_cashflows(bond, settlement)
    dirty = dirty_price_on_curve(cfs, curve)
    if not math.isfinite(dirty) or dirty <= 0:
        raise CurveError("Curve produced a non-positive price")
    y, report = solve_yield(cfs, dirty)
    eff = effective_risk(cfs, curve, dirty)
    return _assemble(cfs, y, dirty, "curve", solver=report, **eff)


def effective_risk(cfs: CashFlowSchedule, curve: Curve, base_dirty: float | None = None, bp: float = 1.0):
    p0 = base_dirty if base_dirty is not None else dirty_price_on_curve(cfs, curve)
    up = ShiftedCurve(curve, lambda t: bp)
    dn = ShiftedCurve(curve, lambda t: -bp)
    pu = dirty_price_on_curve(cfs, up)
    pd = dirty_price_on_curve(cfs, dn)
    h = bp / 10_000.0
    return {
        "effective_duration": (pd - pu) / (2 * p0 * h),
        "effective_convexity": (pu + pd - 2 * p0) / (p0 * h * h),
        "curve_dv01": (pd - pu) / 2 / bp,
    }


KEY_RATE_TENORS = (0.25, 1.0, 2.0, 5.0, 10.0, 20.0, 30.0)


def key_rate_dv01(cfs: CashFlowSchedule, curve: Curve, tenors: Sequence[float] = KEY_RATE_TENORS) -> dict:
    """Key-rate DV01 using triangular (tent) bumps of 1bp centred on each tenor.
    The tents sum to a parallel 1bp shift, so KRDs sum to the parallel DV01."""
    tenors = list(tenors)

    def tent(i: int):
        def fn(t: float) -> float:
            if i == 0 and t <= tenors[0]:
                return 1.0
            if i == len(tenors) - 1 and t >= tenors[-1]:
                return 1.0
            left = tenors[i - 1] if i > 0 else None
            right = tenors[i + 1] if i < len(tenors) - 1 else None
            c = tenors[i]
            if left is not None and left < t <= c:
                return (t - left) / (c - left)
            if right is not None and c <= t < right:
                return (right - t) / (right - c)
            return 0.0

        return fn

    out = {}
    for i, ten in enumerate(tenors):
        fn = tent(i)
        pu = dirty_price_on_curve(cfs, ShiftedCurve(curve, fn))
        pd = dirty_price_on_curve(cfs, ShiftedCurve(curve, lambda t, fn=fn: -fn(t)))
        out[ten] = (pd - pu) / 2.0  # central difference, per 1bp
    return out


def solve_z_spread(cfs: CashFlowSchedule, curve: Curve, dirty_target: float) -> float:
    from scipy.optimize import brentq

    def g(s: float) -> float:
        return dirty_price_on_curve(cfs, curve, s) - dirty_target

    a, b = -0.5, 0.5
    if g(a) * g(b) > 0:
        raise ConvergenceError("Z-spread outside +/-5000bp")
    return brentq(g, a, b, xtol=1e-12)


# --------------------------------------------------------------------------- NSS fitting
@dataclass(frozen=True)
class FitObservation:
    bond: Bond
    settlement: date
    clean_price: float
    weight: float = 1.0
    label: str = ""


@dataclass
class FitResult:
    curve: NSSCurve
    rmse_price: float
    rmse_yield_bp: float
    n_obs: int
    residuals: list[dict] = field(default_factory=list)
    converged: bool = True
    message: str = ""


_STARTS = (
    (1.0, 3.0),
    (0.5, 5.0),
    (2.0, 10.0),
    (0.3, 2.0),
    (4.0, 15.0),
)


def fit_nss(observations: Sequence[FitObservation], compounding: int = CONTINUOUS) -> FitResult:
    """Fit Nelson-Siegel-Svensson parameters by minimising duration-weighted
    price errors (≈ yield errors). Deterministic multi-start (fixed start
    points), bounded least squares. Raises if fewer than 4 observations."""
    from scipy.optimize import least_squares

    if len(observations) < 4:
        raise CurveError("NSS fit needs at least 4 observations")
    prepared = []
    for o in observations:
        cfs = build_cashflows(o.bond, o.settlement)
        dirty = o.clean_price + float(cfs.accrued)
        y, _ = solve_yield(cfs, dirty)
        from .pricing import risk_from_yield

        md = float(risk_from_yield(cfs, y).modified_duration)
        times = np.array([f.curve_time for f in cfs.flows])
        amts = np.array([float(f.amount) for f in cfs.flows])
        prepared.append((o, cfs, dirty, y, max(md, 0.05), times, amts))

    long_yield = float(np.median([p[3] for p in prepared if p[5][-1] > 5] or [p[3] for p in prepared]))
    short_yield = float(np.median([p[3] for p in prepared if p[5][-1] <= 1] or [p[3] for p in prepared]))

    def to_nss(params):
        """Optimiser parameters are (beta0, short, beta2, beta3, tau1, tau2) with short = beta0 + beta1,
        the instantaneous short rate. Bounding `short` keeps the curve economically plausible at t -> 0."""
        b0, short, b2, b3, t1, t2 = params
        return b0, short - b0, b2, b3, t1, t2

    def _pv(params, t, amts):
        b0, b1, b2, b3, t1, t2 = to_nss(params)
        x1, x2 = t / t1, t / t2
        e1, e2 = np.exp(-x1), np.exp(-x2)
        f1, f2 = (1 - e1) / x1, (1 - e2) / x2
        r = b0 + b1 * f1 + b2 * (f1 - e1) + b3 * (f2 - e2)
        if compounding != CONTINUOUS:
            r = compounding * np.log1p(r / compounding)
        return amts * np.exp(-r * t)

    def model_dirty(params, times, amts):
        return float(np.sum(_pv(params, np.maximum(times, 1e-8), amts)))

    # all cash flows of all bonds in one flat array: one vectorised evaluation per residual call
    all_t = np.maximum(np.concatenate([p[5] for p in prepared]), 1e-8)
    all_a = np.concatenate([p[6] for p in prepared])
    starts = np.cumsum([0] + [len(p[5]) for p in prepared[:-1]])
    dirties = np.array([p[2] for p in prepared])
    # price error divided by (price * modified duration) ~= yield error
    scale = np.array([math.sqrt(p[0].weight) / (p[2] * p[4]) for p in prepared])

    def residuals(params):
        return (np.add.reduceat(_pv(params, all_t, all_a), starts) - dirties) * scale

    lb = [-0.02, 0.0, -0.30, -0.30, 0.25, 0.25]  # tau1 >= 0.25y: no observations shorter than 91-day bills
    ub = [0.30, 0.30, 0.30, 0.30, 30.0, 30.0]
    best = None
    for t1, t2 in _STARTS:
        x0 = [long_yield, short_yield, 0.0, 0.0, t1, t2]
        x0 = [min(max(v, lo + 1e-9), hi - 1e-9) for v, lo, hi in zip(x0, lb, ub)]
        try:
            res = least_squares(residuals, x0, bounds=(lb, ub), method="trf", xtol=1e-12, ftol=1e-12, max_nfev=4000)
        except Exception:  # pragma: no cover - scipy internal failure on a start point
            continue
        if best is None or res.cost < best.cost - 1e-18:
            best = res
    if best is None:
        raise ConvergenceError("NSS fit failed for all start points")
    b0, b1, b2, b3, t1, t2 = (float(v) for v in to_nss(best.x))
    curve = NSSCurve(b0, b1, b2, b3, t1, t2, compounding)
    rows = []
    se_p = se_y = 0.0
    for o, cfs, dirty, y, md, times, amts in prepared:
        mdirty = model_dirty(best.x, times, amts)
        my, _ = solve_yield(cfs, mdirty)
        rows.append(
            {
                "label": o.label or o.bond.identifier,
                "settlement": o.settlement.isoformat(),
                "maturity": o.bond.maturity_date.isoformat(),
                "observed_clean": o.clean_price,
                "model_clean": mdirty - float(cfs.accrued),
                "observed_yield": y,
                "model_yield": my,
                "error_bp": (my - y) * 1e4,
            }
        )
        se_p += (mdirty - dirty) ** 2
        se_y += ((my - y) * 1e4) ** 2
    n = len(prepared)
    return FitResult(
        curve=curve,
        rmse_price=math.sqrt(se_p / n),
        rmse_yield_bp=math.sqrt(se_y / n),
        n_obs=n,
        residuals=rows,
        converged=bool(best.success),
        message=str(best.message),
    )


# --------------------------------------------------------------------------- curve validation
def validate_curve(curve: Curve, max_tenor: float = 40.0) -> list[str]:
    """Return a list of problems (empty when the curve passes)."""
    problems = []
    grid = np.linspace(0.1, max_tenor, 200)
    prev_df = 1.0
    for t in grid:
        df = curve.discount_factor(float(t))
        if not math.isfinite(df) or df <= 0:
            problems.append(f"Invalid discount factor at t={t:.2f}")
            break
        if df > 1.5:
            problems.append(f"Discount factor {df:.4f} > 1.5 at t={t:.2f} (implausibly negative rates)")
            break
        prev_df = df
    rates = [curve.zero_rate(float(t)) for t in grid] + [curve.zero_rate(0.02)]
    if max(rates) > 0.5 or min(rates) < -0.05:
        problems.append("Zero rates outside [-5%, 50%]")
    for a, b in zip(grid[:-1], grid[1:]):
        fwd = curve.forward_rate(float(a), float(b)) if hasattr(curve, "forward_rate") else 0.0
        if fwd < -0.10 or fwd > 0.60:
            problems.append(f"Implausible forward rate {fwd:.2%} between {a:.2f}y and {b:.2f}y")
            break
    _ = prev_df
    return problems
