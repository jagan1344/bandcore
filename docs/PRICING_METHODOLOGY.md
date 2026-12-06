# Pricing methodology

All amounts are per 100 of face value. Code references are to `src/bondcore/engine/`.

## Conventions

| Instrument | Day count | Coupon frequency | Yield quote |
|---|---|---|---|
| G-Sec (dated security) | 30E/360 | semi-annual | semi-annual compounded yield, ISMA fractional first period |
| Treasury Bill | ACT/365F | none | money-market yield (100 − P) / P × 365 / d |
| Zero-coupon bond | as specified | none | compounded at the stated yield frequency |

The other supported day counts are 30/360, ACT/360, ACT/ACT-ISDA and ACT/ACT-ICMA (`daycount.py`, ISDA 2006 section 4.16 and ICMA rule 251). Year fractions are exact `Fraction` values.

## Schedule

`schedule.py` generates regular coupon dates backward from maturity, each computed directly from the anchor date (`anchor − k × 12/f` months) so day-of-month does not drift. A first period that is not a full regular period is a front stub (short or long); a last irregular period is a back stub. Accrual dates are unadjusted. Payment dates are adjusted with the bond's business-day convention and calendar.

The built-in calendar treats only Saturday and Sunday as holidays. Official holiday lists can be passed in as explicit dates; none are invented.

## Cash flows and accrued interest

`cashflows.py` returns, for a settlement date, the remaining flows with exact `Decimal` coupon and principal amounts. Accrued interest = coupon × accrual fraction from the period start to settlement, in `Decimal`. Settlement on or after maturity is rejected.

## Price from yield

For a coupon bond with yield y and frequency f:

    dirty = Σ CF_i × (1 + y/f)^(−f × t_i)

where `f × t_i` is the number of coupon periods to payment i, with the first one fractional (days to next coupon ÷ days in the period, under the bond's day count). Clean = dirty − accrued, computed in `Decimal`, so `dirty == clean + accrued` exactly in the output.

Discounting runs in float64. For 100 face and up to 200 flows, the relative rounding error is below 1e-13. The test suite checks this against `dirty_price_decimal`, a 28-digit `Decimal` implementation, to 1e-10.

Outputs are rounded half-even to 10 decimal places for prices and 12 for yields.

## Yield from price

`solve_yield` runs Newton–Raphson with the analytic first derivative, keeping each step inside the domain y > −f. It stops when the step is below 1e-12 and the price residual is at most 1e-9 per 100 (50 iterations at most). If Newton stalls, leaves the domain or exceeds its iteration budget, it falls back to Brent's method on a bracket from max(−f × 0.999, −50%) to 500% (`xtol` 1e-14). If no root exists in that bracket the solver raises a `ConvergenceError` saying so; it never returns a nearest guess. Every result carries a solver report (method, iterations, residual).

## Risk

From the same cash flows, analytically:

- Macaulay duration = Σ t_i × PV_i / dirty
- Modified duration = Macaulay / (1 + y/f)
- Convexity = second derivative of price with respect to yield ÷ dirty
- DV01 = modified duration × dirty × 0.0001

Tests confirm each against central finite differences with a 1e-5 bump.

## Curve pricing

`price_on_curve` discounts each flow at the curve's discount factor for its payment time (ACT/365F from settlement). It also returns:

- effective duration and convexity from ±1 bp parallel shifts;
- key-rate DV01 at 0.25, 1, 2, 5, 10, 20 and 30 years using triangular bumps, which sum to the parallel DV01 (tested to 1e-8);
- the Z-spread that reprices the curve price to an observed price.

Zero curves interpolate linearly in zero rate or log-linearly in discount factor and hold rates flat outside the nodes. The API reports `extrapolated: true` for any tenor outside the observed maturities.

## Model curve (Nelson–Siegel–Svensson)

    r(t) = β0 + β1 × (1 − e^(−t/τ1)) / (t/τ1)
              + β2 × [(1 − e^(−t/τ1)) / (t/τ1) − e^(−t/τ1)]
              + β3 × [(1 − e^(−t/τ2)) / (t/τ2) − e^(−t/τ2)]

with r continuously compounded.

Fit inputs are RBI auction cut-off prices (G-Secs and T-Bills) in a trailing 28-day window, at least 8 observations, each with its settlement date. The objective is bounded least squares (`scipy.optimize.least_squares`, trust-region reflective) on price errors divided by (dirty × modified duration), which approximates yield error in decimal. The optimiser works with the short rate s = β0 + β1 instead of β1. Bounds:

| Parameter | Lower | Upper |
|---|---|---|
| β0 | −2% | 30% |
| s = β0 + β1 | 0 | 30% |
| β2, β3 | −30% | 30% |
| τ1, τ2 | 0.25 y | 30 y |

τ1 ≥ 0.25 y because nothing shorter than a 91-day bill is observed. The fit starts from a fixed list of (τ1, τ2) pairs and keeps the lowest cost, so results are deterministic.

After fitting, `validate_curve` rejects curves with non-positive discount factors, discount factors above 1.5, zero rates outside −5% to 50%, or forward rates outside −10% to 60%. A rejected curve is not stored.

The fitted curve shows a real short-end hump in this data: RBI 91-day bills cleared near 5.88% while 182-day bills cleared near 6.52% over the same weeks.

## Validation against the market

- Convention reproduction: for each RBI auction with both a published cut-off price and yield, the engine solves the yield from the price. Over 244 cases the mean absolute difference is 0.0024 bp and the maximum 0.0050 bp. RBI publishes yields to 4 decimal places of a percent, which is 0.01 bp, so the residual is rounding.
- Walk-forward out-of-sample: for each auction date, a curve fitted only to earlier auctions prices that day's securities. Over 229 predictions the yield RMSE is 18.1 bp (G-Sec 22.1, T-Bill 14.3), MAE 12.9 bp, price RMSE 0.962 per 100, maximum error 114 bp. In-sample, the median fit RMSE across 47 curves is 8.3 bp.
- QuantLib: on 80 randomly generated bonds the two libraries agree to 1e-9 on accrued interest, 1e-8 on clean price and yield, 1e-7 on Macaulay and modified duration, and 1e-5 on convexity (`tests/engine/test_quantlib_reference.py`). The one known exception is 30/360 US with settlement on the 31st, described in `docs/KNOWN_LIMITATIONS.md`.

## Price elasticity of demand

E = d ln Q / d ln P, where Q is bid-to-cover (competitive bids received ÷ notified amount) and P is the cut-off price ÷ the walk-forward model price. OLS with an intercept and HC1 standard errors. Estimates with n < 30 are flagged unreliable.

Measured on this data: G-Sec E = 2.17 (SE 1.27, 95% CI −0.32 to 4.66, R² 0.03, n = 100). The interval includes zero, so the data does not show a significant relationship. The T-Bill estimate (about 152) is dominated by tiny price deviations and should not be used.

Caveats reported with every estimate: the cut-off price is set by demand itself (simultaneity bias, no public instrument), bid schedules are not public, and notified size, tenor and market conditions are not controlled for. This is a behavioural estimate and is separate from duration.
