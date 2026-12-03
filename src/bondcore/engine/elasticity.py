"""Price elasticity of demand for government securities.

Economic definition
-------------------
The price elasticity of demand is the percentage change in the quantity
demanded for a one-percent change in price, holding other factors constant:

    E = (dQ / Q) / (dP / P) = d ln Q / d ln P

This is **not** the same as bond price sensitivity to yield (duration), which
is a deterministic property of the cash flows. Elasticity is a behavioural,
statistical quantity that must be estimated from demand observations.

Data used
---------
RBI primary-auction results publish, for each security and auction, the
notified amount, the amount of competitive bids received and the cut-off
price. Bids received is a genuine observation of quantity demanded at or
around the auction price. We measure:

    Q_i = competitive bids received / notified amount       (bid-to-cover)
    P_i = cut-off price / model "fair" price                (relative price)

where the fair price comes from a yield curve fitted only to *earlier*
auctions (walk-forward, out-of-sample), so the regressor captures how rich or cheap the
auction cleared relative to the rest of the curve.

Estimator
---------
OLS of ln Q on ln P (plus an intercept) with heteroskedasticity-robust (HC1)
standard errors. The slope is the elasticity estimate.

Limitations (reported with every estimate)
------------------------------------------
* Simultaneity: the cut-off price is itself determined by demand, so OLS is
  biased; there is no valid instrument in public data.
* Individual bid schedules (the actual demand curve) are not public.
* Bid-to-cover is affected by notified size, tenor, market conditions and
  devolvement/underwriting rules, none of which are fully controlled for.
* Small samples produce wide confidence intervals; estimates with n < 30 are
  flagged as unreliable.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

import numpy as np


@dataclass(frozen=True)
class DemandObservation:
    label: str
    quantity: float  # e.g. bid-to-cover ratio (dimensionless) - must be > 0
    price: float  # relative price (cut-off / fair) - must be > 0
    observed: bool = True  # False for synthetic / scenario data


@dataclass
class ElasticityEstimate:
    elasticity: float | None
    std_error: float | None
    ci95: tuple[float, float] | None
    intercept: float | None
    r_squared: float | None
    n: int
    reliable: bool
    data_category: str
    method: str = "OLS ln(Q) ~ ln(P), HC1 robust SE"
    warnings: list[str] = field(default_factory=list)


MIN_RELIABLE_N = 30

STANDARD_LIMITATIONS = [
    "Cut-off price is jointly determined with demand (simultaneity bias); OLS slope is not a causal elasticity.",
    "Individual bid schedules are not public; bid-to-cover is an aggregate proxy for quantity demanded.",
    "Tenor, auction size, underwriting and market-wide conditions are only partially controlled for.",
]


def estimate_elasticity(obs: Sequence[DemandObservation]) -> ElasticityEstimate:
    rows = [o for o in obs if o.quantity > 0 and o.price > 0 and math.isfinite(o.quantity) and math.isfinite(o.price)]
    observed_flags = {o.observed for o in rows}
    category = "OBSERVED" if observed_flags == {True} else ("SYNTHETIC" if observed_flags == {False} else "MIXED")
    warnings = list(STANDARD_LIMITATIONS)
    n = len(rows)
    if n < 3:
        return ElasticityEstimate(None, None, None, None, None, n, False, category, warnings=warnings + ["Fewer than 3 usable observations; no estimate produced."])
    x = np.log([o.price for o in rows])
    y = np.log([o.quantity for o in rows])
    if float(np.std(x)) < 1e-9:
        return ElasticityEstimate(None, None, None, None, None, n, False, category, warnings=warnings + ["No price variation in the sample; elasticity is not identified."])
    X = np.column_stack([np.ones(n), x])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    xtx_inv = np.linalg.inv(X.T @ X)
    meat = X.T @ (X * (resid**2)[:, None])
    cov = xtx_inv @ meat @ xtx_inv * (n / max(n - 2, 1))  # HC1
    se = float(math.sqrt(max(cov[1, 1], 0.0)))
    ss_tot = float(np.sum((y - y.mean()) ** 2))
    r2 = 1.0 - float(np.sum(resid**2)) / ss_tot if ss_tot > 0 else 0.0
    slope = float(beta[1])
    reliable = n >= MIN_RELIABLE_N and category == "OBSERVED"
    if n < MIN_RELIABLE_N:
        warnings.append(f"Only {n} observations (< {MIN_RELIABLE_N}); treat the estimate as indicative only.")
    if category != "OBSERVED":
        warnings.append("Sample contains synthetic observations; this is NOT a real-world estimate.")
    if se > 0 and abs(slope) / se < 2:
        warnings.append("Slope is not statistically different from zero at ~95% confidence.")
    return ElasticityEstimate(
        elasticity=slope,
        std_error=se,
        ci95=(slope - 1.96 * se, slope + 1.96 * se),
        intercept=float(beta[0]),
        r_squared=r2,
        n=n,
        reliable=reliable,
        data_category=category,
        warnings=warnings,
    )


def constant_elasticity_demand(
    reference_price: float, reference_quantity: float, elasticity: float, prices: Sequence[float]
) -> list[dict]:
    """Scenario demonstration (SYNTHETIC): Q(P) = Q0 * (P / P0) ** E."""
    out = []
    for p in prices:
        q = reference_quantity * (p / reference_price) ** elasticity
        out.append({"price": p, "quantity": q, "revenue": p * q / 100.0, "synthetic": True})
    return out


def yield_to_price_elasticity(elasticity_wrt_price: float, modified_duration: float) -> float:
    """Convert d lnQ/d lnP into d lnQ / dy (per unit of yield) using
    d lnP ≈ -D_mod dy: d lnQ/dy = -E * D_mod."""
    return -elasticity_wrt_price * modified_duration
