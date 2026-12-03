# BondCore final audit report

Audit date: 2026-12-03. Machine: Windows 11, AMD Ryzen (family 25 model 80), 12 logical CPUs, Python 3.13.5, PostgreSQL 18 (local), Node 24.14.0.

Recovery snapshot before any audit change: git tag `pre-audit-2026-12-03` (commit `aed6692`). Nothing was pushed; the repository has no remote.

Every claim below has a command in the last section that reproduces it. Where something could not be verified, this report says so.

## Summary

| Area | Status |
|---|---|
| RBI dataset provenance | Verified: 200/200 hashes, 200/200 live URLs, no future-dated records |
| Pricing engine | Verified against QuantLib, a from-scratch reference and hand calculations; one solver bug found and fixed |
| Out-of-sample accuracy | Verified: 18.1 bp RMSE reproduced, no look-ahead; error sources identified |
| Intraday integration | Not connected. Framework only, not wired into the running API; one batch-crash bug fixed |
| Freshness and category labels | Verified in API responses and dashboard |
| Dashboard | Eight pages checked at 1440, 768 and 375 px; responsive layout fixed; production build passes |
| Docker | Not verified. Docker engine not running on this machine |
| Security | Reviewed; two design findings open (database superuser, dashboard without login) |
| Tests | 332 passed after the audit fixes (297 before) |

## Requirements

### Verified (with evidence)

- Deterministic pricing: price from yield, yield from price, accrued interest, clean/dirty, Macaulay and modified duration, convexity, DV01, effective duration, key-rate DV01, Z-spread. Evidence: engine tests and the reference comparisons below.
- Day counts 30E/360, 30/360, ACT/365F, ACT/360, ACT/ACT-ISDA, ACT/ACT-ICMA; front and back stubs; leap years; settlement validation.
- Real market data: 200 RBI press releases with provenance, re-verified against rbi.org.in today.
- Data validation and rejection with stored reasons.
- Model curve (NSS) with walk-forward validation and no look-ahead.
- Price elasticity estimate with stated caveats.
- REST API with API keys, three roles, rate limiting, audit log, uniform error envelope.
- PostgreSQL schema (20 tables) with Alembic; `alembic check` shows no drift.
- One-command demo without Docker (`python -m bondcore.demo`, 28.5 s measured earlier).
- Dashboard pages A to H with category and freshness labels.
- Pinned dependencies (`requirements.lock`, exact npm versions), no known vulnerabilities (pip-audit, npm audit, run 2026-12-03 before the audit).
- Benchmarks with raw outputs in `benchmarks/results/`.

### Partially verified

- `make run` / `docker run`: the Dockerfile steps were run individually on the host, but no image was built (see Docker section). The 3-minute one-command requirement is met by the non-Docker demo only.
- Full-stack compose deployment: `docker compose config --quiet` validates; the stack was never started.
- Linux: all tests ran on Windows only.
- API load figures are from the pre-audit run (2026-12-03 16:30 IST). The audit changes touch the solver's bound check, one overview query and one status field, none of which sit on the benchmarked hot paths, but the Locust runs were not repeated.

### Not implemented

- Live or intraday market data. No authorised provider is connected and no credentials exist. The connector code is a tested framework, and nothing in the running API starts it.
- Automated CCIL or FBIL retrieval (their terms forbid it or were not confirmed); manual file import only. No CCIL or FBIL data is in the database.
- Official holiday calendar (weekends only); ex-coupon periods; floating-rate, inflation-indexed and callable bonds.
- Dashboard user login.

## 1. RBI dataset

`audit/audit_dataset.py` reads the archive and the database directly. It locates dates, release numbers and values in the document text with its own regular expressions instead of reusing the ingestion parser.

| Check | Result |
|---|---|
| Documents | 200 (G-Sec notices 50, G-Sec results 49, T-Bill notices 50, T-Bill results 51) |
| SHA-256 of archived HTML matches manifest | 200/200 |
| URL is `https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=N` for its own prid | 200/200 |
| Date printed in the document equals manifest date | 200/200 |
| Press-release number printed in the document equals manifest | 200/200 |
| Document dates | 2025-12-01 to 2026-12-02 |
| Live re-download (2 s apart): HTTP 200 | 200/200 |
| Live copy: same date and release number | 200/200 |
| Live copy: every number in the archived copy still present | 200/200 |
| Live copy byte-identical | 1/200 (RBI pages contain per-request markup; content compared instead) |
| Stored observations checked | 2250; each value found literally in its source document |
| Bonds: coupon and maturity year agree with the RBI security name; maturity date printed in an RBI notice | 119/119 |
| Engine yield from RBI price vs RBI published yield | n=244, max 0.0050 bp, none over the 0.5 bp tolerance |

### Future-dated records

None. No document is dated after 2026-12-03, no observation date is after 2026-12-02, and the latest settlement date is 2026-12-03 (the T-Bills auctioned 2026-12-02, settling T+1). Every `retrieved_at` is 2026-12-03, on or after the publication date of its document. The live re-download confirms each release exists on rbi.org.in today with the same content.

### Rejected and flagged records

22 distinct failed checks. Each is stored twice in `data_quality_results`, because the idempotent re-ingest records its checks again.

| Check | Records | Reason |
|---|---|---|
| missing_value (rejected) | 18 values: cut-off price and yield for 91/182/364-day bills on 2026-03-25, 182/364-day on 2026-06-03, 91/182/364-day on 2026-10-21, 182-day on 2026-11-04 | RBI printed "-" for cut-off price/yield; no competitive bids were accepted (for 2026-03-25, prid 62440, section IV shows "-" for bids accepted) |
| settlement_date (stored, excluded from fitting) | 91/182/364-day bills auctioned 2025-12-03 | Their auction notice predates the archive window |
| outlier_vs_previous (warning, kept) | 6.53% GS 2031 on 2026-10-23 | +82.9 bp over 49 days against a 77 bp limit; the RBI value is as published |

Full detail: `audit/out/dataset_audit.json` and `audit/out/dataset_audit_live.json`.

## 2. Pricing engine

### What was checked

| Reference | Cases | Tolerance | Result |
|---|---|---|---|
| QuantLib 1.44, random bonds (existing) | 80 | accrued 1e-9, clean 1e-8, durations 1e-7, convexity 1e-5, yield 1e-8 | pass |
| QuantLib, targeted edge cases (new) | 14: long and short front stubs, short back stub, month-end 31st maturity, settlement on a coupon date, at issue, one day before maturity, leap-day maturity under ACT/ACT-ICMA, −3% and 60% yields, monthly ICMA 40-year, near-zero coupon | same | pass |
| From-scratch Decimal implementation of the G-Sec formula (new, 40 digits, no engine code) | 9, including leap-day settlement, −1% and 25% yields, 39-year bond | accrued 1e-10, dirty 1e-9 | pass |
| Hand-worked examples (new) | accrued on 7.18% GS 2037 = 2.5927777778; 31st-day rule; final-period price (103.5 / 1.04^0.5); par on coupon date; T-Bill money-market yield; Macaulay = time for one remaining flow | exact or 1e-9 | pass |
| RBI published yields | 244 auctions | 0.5 bp | max 0.0050 bp |

### Bug found and fixed

`yield_from_price` with a clean price of 0 returned a yield of 2172%. The documented solver range is −50% to 500%, but the Newton path never checked the upper bound, and a zero price was not rejected. Fixed in `src/bondcore/engine/pricing.py`:
- a Newton root outside the range is no longer accepted, so the bracketed solver reports that no yield in range exists;
- the money-market closed form checks the same range;
- a clean price ≤ 0 is rejected.

Regression tests are in `tests/engine/test_independent_audit.py`.

### Convention difference, not a bug

For a 30E/360 bond maturing on 29 February, consecutive coupon periods are 179 and 181 days. QuantLib's `FixedRateBond` pays coupon × day-count fraction (3.6049 and 3.6451), while Indian G-Sec practice, and BondCore, pay the fixed half-coupon (3.625) every regular period. Accrued interest agrees exactly, and BondCore matches the fixed-coupon reference to 1e-9. The clean price differs from QuantLib by 1.96e-5, which is the coupon-convention effect. The test documents this instead of hiding it.

### Errors in my own test arithmetic

One hand example in the new test file was wrong when first written: I counted 15 days from 31 Mar to 15 May under 30E/360 instead of 45. The engine's 1.00 was correct. The comment and expected value were corrected, and a second case (30 Sep to 31 Oct = 30 days, accrued 0.6667) was added. No other expected value was changed.

## 3. Out-of-sample error

`audit/oos_error_report.py` re-runs the walk-forward test with the production functions and reproduces the service's figures: n=229, RMSE 18.13 bp, MAE 12.90 bp.

Look-ahead: for every target date, every training observation was checked to be dated strictly before it. Violations: 0. The training window is the 28 days before the auction date, and the target auction's own result is never in its training set. One caveat on new issues: their coupon is set from the auction result, so the term sheet is only known after the auction. That affects the coupon, not the curve, and the curve error is measured in yield.

Error = model yield − RBI cut-off yield, in bp:

| Group | n | Mean | MAE | RMSE | Max |
|---|---|---|---|---|---|
| All | 229 | −4.5 | 12.9 | 18.1 | 114.1 |
| T-Bills | 129 | −4.1 | 11.2 | 14.3 | 54.0 |
| G-Secs | 100 | −5.1 | 15.1 | 22.1 | 114.1 |
| Short (≤ 3y) | 139 | −4.9 | 11.6 | 15.2 | 54.0 |
| Medium (3–10y) | 36 | −6.8 | 18.9 | 28.6 | 114.1 |
| Long (> 10y) | 54 | −2.1 | 12.1 | 15.8 | 45.2 |
| 0–1y | 129 | −4.1 | 11.2 | 14.3 | 54.0 |
| 1–3y | 10 | −15.4 | 17.7 | 24.0 | 48.9 |
| 3–7y | 23 | −14.3 | 21.2 | 33.4 | 114.1 |
| 7–15y | 25 | −0.7 | 17.8 | 20.4 | 45.2 |
| 15–30y | 17 | +0.8 | 7.8 | 9.5 | 16.6 |
| 30y+ | 25 | −1.0 | 10.8 | 14.7 | 40.9 |
| Target outside training maturities (extrapolated) | 10 | −1.3 | 10.7 | 15.5 | 40.9 |
| Nearest training maturity > 2 years away | 64 | −2.5 | 14.4 | 22.7 | 114.1 |

By tenor within T-Bills: 91-day RMSE 11.5 bp (mean +1.7), 182-day 19.1 bp (mean −13.7), 364-day 11.2 bp (mean −0.6).

By quarter: 2025Q4 RMSE 41.2 (n=8), 2026Q1 11.7, Q2 21.5, Q3 11.4, Q4 21.0. By month the mean error ranges from −19.9 bp (October 2026) to +14.5 bp (June 2026).

What drives the error:

- Sparse medium tenors. The worst prediction (6.01% GS 2030 on 2025-12-19, −114 bp) came from a window with 9 observations, 6 of them T-Bills, and the nearest training maturity 3.6 years away. The 3–7y bucket has the largest RMSE (33.4 bp).
- The short-end hump. 182-day bills cleared well above both 91-day and 364-day bills in this period. NSS with τ1 ≥ 0.25 y cannot bend that sharply, so 182-day predictions are biased low by 13.7 bp on average. Even with a bill of the same maturity in the training set, the 2026-10-28 182-day bill was predicted 54 bp low.
- Changing auction mix. Each window contains whatever RBI happened to auction, so curve shape shifts with composition. The early archive weeks (December 2025) had the thinnest windows.
- Extrapolation is not the main problem: the 10 extrapolated targets have a lower RMSE than the rest.
- Naive comparison: only 9 targets had the same security in their training window. On those, the model (RMSE 27.5 bp) and "repeat the last own cut-off yield" (27.5 bp) are equal.

What the model can and cannot do:
- It can give a smooth, source-traceable curve for analytics and relative value, with errors around 10–15 bp at the very short end and for long bonds.
- It cannot give trading-grade fair values for 1–7 year G-Secs, the 182-day bill, or any date whose window lacks nearby maturities. Errors there are routinely 20–50 bp and reach 114 bp.

These numbers are reported as measured; nothing was tuned during the audit.

## 4. Real-time integration

Classification: an unconnected integration framework.

- `src/bondcore/marketdata/intraday.py` has the provider interface, a REST polling adapter, quote validation, de-duplication, ordering, freshness classification and a supervisor with backoff.
- No provider is configured (`BONDCORE_INTRADAY_*` unset), no credentials exist, and no request has ever been made to an intraday provider.
- Nothing in the API process starts the supervisor, and there is no code path that persists intraday quotes to the database. Wiring it in would be required even after a provider is contracted.
- `GET /market-data/providers` hard-codes `realtime: false` for every provider, so nothing can be labelled LIVE today.

Bug found and fixed: a single quote with a timestamp lacking a timezone made the whole batch fail with `TypeError` (naive and aware datetimes compared while sorting), and the supervisor's `tick()`, documented as never raising, would have raised. The batch is now ordered with naive timestamps treated as UTC for sorting only; the quote itself is rejected as INVALID and the rest of the batch is processed. Regression test: `test_missing_and_malformed_quotes_rejected`.

Behaviour tested with an in-memory transport (21 tests in `tests/marketdata/test_ingestion_units.py`):
- duplicate events become DUPLICATE;
- late quotes become OUT_OF_ORDER;
- quotes with no price/yield, out-of-range values, crossed bid/ask, naive or future timestamps become INVALID;
- quotes older than 20 minutes become STALE and are not used for revaluation;
- 503 is retried, 404 is not;
- connection errors mark the provider DOWN after 3 failures, with exponential backoff and recovery;
- 429 honours `Retry-After`.

Labels observed in the running system on 2026-12-03:

| Source | Category | Freshness |
|---|---|---|
| RBI | HISTORICAL_OBSERVED | CURRENT (latest 2026-12-02, cadence 8 days) |
| BondCore model curve (2026-11-27) | MODEL_DERIVED | CURRENT |
| CCIL, FBIL, MANUAL | (no data) | UNAVAILABLE |
| INTRADAY | (none) | UNCONFIGURED / UNAVAILABLE |

The dashboard header shows the same data and states "Prices shown are historical or model-derived, not live quotes". A market valuation of 6.48% GS 2035, last auctioned 2026-04-10, returned `OK_STALE_INPUT`, and the pricing page showed the stale-input warning.

## 5. Dashboard

Checked in the built-in browser at 1440×900, 768×1024 and 375×812.

| Page | Data loads | Interaction checked |
|---|---|---|
| A Overview | yes | curve chart, key tenors, latest auctions, alerts |
| B Bond explorer | yes | list and summary |
| C Pricing workbench | yes | security search, method select, market valuation with stale warning, provenance link, cash-flow table |
| D Curves | yes | curve chart, metadata, interpolation panel |
| E Market data | yes | provider cards with terms and freshness |
| F Risk | yes | illustrative portfolio, DV01 and duration charts with chart/table toggle |
| G Scenario lab | yes | form renders; scenario POST covered by the integration tests |
| H System & audit | yes | counts, connectors, audit gate |

Error state seen while the API was restarting: "BondCore API unreachable (TypeError)" in the header.

Fixed during the audit:
- Below 1100 px the sidebar stacked into a full-screen list and the page overflowed horizontally (1268 px wide content in a 753 px viewport). The sidebar is now a compact header with one scrollable row of links that keeps the current page in view. Tables and tab strips scroll inside their cards, and selects shrink to fit. Measured after the fix: page width equals viewport width on all eight pages at 375 px.
- The overview alert said 44 data-quality failures; it now counts distinct failures (22).
- The System page requested the audit log with the analyst key and logged a 403 on every visit. `/system/status` now reports the caller's role, and the page shows an explanation instead of making the request. The audit card text no longer claims valuations are audited, and its example action is one that exists.

Console: after the fixes, page loads produced no new errors. The 500, 502 and 403 entries in the console log came from earlier loads: the fixed `/system/status` bug, the API restarts, and the old audit request.

`npx tsc --noEmit` and `npm run build` pass. Screenshots in `docs/screenshots/` predate these layout changes.

## 6. Docker

Not verified. Docker Desktop's UI processes are running, but its `docker-desktop` WSL distribution is stopped, and `docker version` and `docker info` time out after 20 s. No image was built, no container was started, and no migration or valuation was run inside Docker. This remains an outstanding verification item. What was verified on the host:
- `docker compose config --quiet` passes;
- each Dockerfile step (`pip install -r requirements.lock`, `npm ci`, `next build`, `bondcore demo`) succeeds on the host.

## 7. Security and data integrity

| Area | Finding |
|---|---|
| Authentication | API keys compared with `hmac.compare_digest`; user keys stored as SHA-256; unknown key → 401 (tested) |
| Authorisation | Write routes declare permissions; analyst cannot ingest or read audit; audit needs `read_audit` (tested) |
| Anonymous access | Read-only GETs are open by default (`BONDCORE_ALLOW_ANONYMOUS_READ=true`). Acceptable on localhost; must be off when shared |
| Rate limiting | Token bucket per key/IP, 429 with `Retry-After` (tested). Per process, so N workers allow N times the limit |
| SQL | All queries through SQLAlchemy with bound parameters; the only literal SQL is two constant health queries |
| Error handling | Unhandled exceptions return a generic 500 with a request id; only the exception type is logged |
| Secrets | `.env` and `frontend/.env.local` untracked; settings use `SecretStr`. Scan of tracked files, `logs/`, `audit/out/`, `out/` and `benchmarks/results/` for the actual values of every key and the database password: no matches |
| Dashboard proxy | Forwards only `/api/v1/*` and `/api/health*`, strips client headers except content type and request id, caps bodies at 6 MB; X-Frame-Options DENY confirmed (it blocked an iframe during testing) |
| Database role (open finding) | The application connects as `bondcore`, which is a PostgreSQL superuser locally; in compose it is `POSTGRES_USER`, also a superuser. Recommended: a migration role that owns the schema and a runtime role with SELECT/INSERT/UPDATE/DELETE only. Not changed in this audit because it needs a second connection setting and could not be tested in Docker |
| Dashboard login (open finding) | The dashboard has no login. Anyone who can reach port 3000 acts with the server-side analyst key (price, import, fit curves). Compose binds it to 127.0.0.1. A shared deployment needs authentication in front of it |
| Network | Only rbi.org.in is contacted, at most one request per 2 s |

## 8. Performance

Engine figures from `benchmarks/results/engine_20261203T162632.json` (before the audit) and the post-audit re-run in `benchmarks/results/engine_20261203T175852.json` (console output in `audit/out/bench_engine_post_audit.log`):

| Operation | p50 µs, before audit (mains power) | p50 µs, after audit (battery) |
|---|---|---|
| build cash flows, 10y | 224.5 | 512.3 |
| price from yield, 10y | 283 | 640 |
| price from yield, 40y | 1021 | 2366 |
| yield from price, 10y | 349 | 836 |
| yield from price, 40y | 1283 | 2976 |
| T-Bill yield from price | 24.8 | 57.7 |
| price on curve, 10y | 399 | 914 |
| key-rate DV01 | 332 | 743 |
| batch 10,000: prices/s | 486k | 281k |
| batch 10,000: yields/s | 76k | 49k |

The post-audit run is about 2.2 times slower across the board, including cash-flow construction, which the audit did not change. The laptop was running on battery (Windows reports the battery discharging, Balanced power plan) for the second run and on mains power for the first. To separate code from machine, the same 10y price-from-yield loop was timed back to back on the pre-audit tag and on the current code: p50 470.6 and 490.9 µs (pre-audit) against 474.8 and 461.3 µs (current). The audit fixes have no measurable cost; the absolute figures depend on the power state. A first post-audit attempt that overlapped with the test suite was discarded. The numbers in `README.md` and `SUBMISSION.md` are the mains-power figures.

API (Locust, mixed workload, before the audit): 1 worker, 1 user p50 12 ms; 4 workers, 50 users 115 req/s; 0 failures in all six runs. Pipeline: 200 documents ingested in 7.69 s; 47 curves in 9.86 s. Details: `docs/PERFORMANCE_REPORT.md`.

## 9. Remaining limitations

- No live data and no connected intraday provider.
- Docker build and compose stack unverified.
- Runtime database role is a superuser; the dashboard has no login.
- Model curve accuracy is weak for 1–7 year G-Secs and 182-day bills (see section 3).
- Elasticity: G-Sec E = 2.17, 95% CI −0.32 to 4.66, R² 0.03. Not significant.
- Weekend-only calendar, no ex-coupon handling, fixed-coupon bullet bonds and T-Bills only.
- Windows-only test environment; rate limiter per process.
- `docs/screenshots/` predate the responsive layout fix.

## 10. Reproducing the results

Setup (PowerShell or Git Bash, from the repository root):

```bash
python -m venv .venv && . .venv/Scripts/activate
pip install -r requirements.lock && pip install --no-deps -e .
cp .env.example .env            # set BONDCORE_DATABASE_URL and keys
bondcore migrate && bondcore seed
```

| Result | Command |
|---|---|
| All tests (332) | `python -m pytest -q` |
| Engine audit tests only | `python -m pytest -q tests/engine/test_independent_audit.py` |
| QuantLib random comparison | `python -m pytest -q tests/engine/test_quantlib_reference.py` |
| Dataset audit (offline) | `python audit/audit_dataset.py` |
| Dataset audit with live RBI re-download (~8 min) | `python audit/audit_dataset.py --live` |
| Out-of-sample breakdown | `python audit/oos_error_report.py` |
| One-command demo | `python -m bondcore.demo` |
| Engine benchmark | `python benchmarks/bench_engine.py` |
| Pipeline benchmark (resets a `_test`/`_bench` database) | `python benchmarks/bench_pipeline.py` |
| API load test | `bash benchmarks/run_api_bench.sh 4 30s` |
| Schema drift | `alembic check` |
| Dashboard type check and build | `cd frontend && npx tsc --noEmit && npm run build` |
| Engine A/B timing, pre-audit tag vs current | `python -I audit/ab_timing.py src` (see the file header for the tagged copy) |
| Compose file validation | `docker compose config --quiet` |
| Docker run (not yet verified) | `make run` |
