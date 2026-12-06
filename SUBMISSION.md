**Submission Header:** Problem 1 – High-Precision Bond Pricing Engine
**Candidate Name:** Kethemreddy Jagan Kumar Reddy
**Institution & Roll Identifier:** Vellore Institute of Technology, Vellore — 23BCT0117
**GitHub Repository Link:** https://github.com/jagan1344/bandcore.git
**Target Commit Hash:** _to be completed after the code commit_

## 1. Problem definition

Price bonds deterministically and fast under term-sheet conventions (day count, frequency, stubs, yield quoting), on real market data, and estimate how auction demand responds to price. A 1e-6 price error is a real loss at scale, and market data arrives late or missing.

## 2. Solution approach with use case

An analyst picks 6.57% GS 2033, presses "use last RBI auction" and gets clean/dirty price, accrued, duration, convexity, DV01 and cash flows, linked to the RBI press release behind the input. They can also price on the model curve (key-rate DV01, Z-spread) or run rate shocks.

Trade-offs:
- Exact `Fraction`/`Decimal` for contractual amounts, float64 for discounting. Exactness costs about 0.2 ms per bond; the vectorised batch path recovers it.
- RBI auction results are the only automated source because they are public and licensed for reuse. CCIL/FBIL terms forbid scraping, so their curves are imported manually. Nothing is labelled live.

## 3. User interface

A Next.js dashboard with nine pages: overview, bond explorer, pricing workbench, curve analytics, market-data centre, risk, scenario lab, system/audit and identifier review (an admin confirms ISINs matched from RBI's outstanding list). Every value carries a category badge (Observed, Model, Benchmark, Synthetic) and a freshness label. Sign-in uses an HttpOnly session cookie held by a server-side proxy, with viewer, analyst and admin roles.

## 4. System architecture & technical approach

Price = Σ CF·(1+y/f)^(−f·t), with t from the ISMA fractional period and accrual on unadjusted dates; T-Bills use RBI's money-market yield (100−P)/P·365/d. Yield solving is Newton with a bracketed Brent fallback (|Δy| < 1e-12 and price residual ≤ 1e-9). Curves are Nelson–Siegel–Svensson fits (bounded least squares, duration-weighted residuals, deterministic multi-start) to auction cut-off prices in a 28-day window. Elasticity is OLS of ln(bid-to-cover) on ln(cut-off price ÷ out-of-sample model price) with HC1 errors.

Stack: Python 3.13, NumPy/SciPy, FastAPI, SQLAlchemy/PostgreSQL (24 tables, Alembic), Next.js. Ingestion stores each raw document (gzip, SHA-256) before parsing, so every observation traces to its source.

## 5. Invariants, concurrency & edge conditions

Tested invariants: dirty = clean + accrued exactly; price↔yield round trip to 1e-9; price strictly decreasing in yield; par bonds price at 100 on coupon dates; the float kernel matches a 28-digit Decimal reference to 1e-10; identical inputs give identical outputs, including across 8 threads; risk measures equal finite differences; key-rate DV01s sum to parallel DV01; agreement with QuantLib on 80 random bonds (except 30/360 US settled on a 31st, up to 0.032 per 100; G-Secs unaffected).

Edge cases: settlement on or after maturity, stubs, negative and extreme yields, unsolvable prices, auctions with no cut-off, duplicate re-ingestion, out-of-order and stale quotes, provider outages, malformed uploads.

## 6. Empirical benchmarks & performance metrics

Environment: AMD Ryzen (family 25 model 80), 12 logical CPUs, Windows 11, Python 3.13.5, NumPy 2.5.5, local PostgreSQL 18. Data: 200 RBI releases, Dec 2025 to Dec 2026.

- Engine reproduces RBI's published yields: n=244, MAE 0.0024 bp, max 0.005 bp.
- Out-of-sample curve (each auction priced by a curve fitted only on earlier auctions): n=229, yield RMSE 18.1 bp, price RMSE 0.96 per 100.
- Single 10y price-from-yield: p50 283–640 µs across runs. Batch of 10,000: 408k–486k prices/s.
- API (Locust, mixed workload): 1 worker/1 user p50 12 ms; 4 workers/50 users 115 req/s, 0 failures.

## 7. Trade-off analysis & scalability limits

At 10× load the first limit is the Python process: the API saturates near 60 req/s per worker because each valuation persists about 20 rows through the ORM. Remedies: bulk inserts or an async write queue, more workers, and a shared Redis rate limiter instead of the per-process one. At 10× data, the backtest (about 20 s) should become a scheduled job, and observations need date partitioning. Large portfolios use the batch kernel.

## 8. AI assistance audit log

Tool: Claude via Claude Code, for design, code, tests and docs. AI-introduced bugs caught by tests:

1. RBI result parser: an unanchored regex matched "Competitive" inside "Non-Competitive", so non-competitive rows overwrote competitive bid amounts. Fixed with anchored section matching and a regression test on a real RBI page.
2. NSS fit: β1 ran to its bound and produced an implausible short rate. Fixed by reparametrising with a bounded short rate (β0+β1) and τ1 ≥ 0.25y, plus a short-end validation check.
3. `/system/status` used the session connection as a context manager, which closed it and returned HTTP 500. Fixed; every dashboard endpoint now has a smoke test.
4. `latest_curve` could pick an imported SYNTHETIC curve as the default for pricing. Synthetic curves are now excluded unless requested.
