# BondCore final audit report

Audit date: 2026-12-03. Machine: Windows 11, AMD Ryzen (family 25 model 80), 12 logical CPUs, Python 3.13.5, PostgreSQL 18 (local), Node 24.14.0.

Recovery snapshot before any audit change: git tag `pre-audit-2026-12-03` (commit `aed6692`). Nothing was pushed; the repository has no remote.

Security and operational closure: 2026-12-05, same machine (on battery). Recovery point before any change: git tag `pre-security-2026-12-05` (commit `fa4a8b1`) plus `pg_dump` archives of both databases, restored into a scratch database and compared before work began. Section 11 covers this phase; sections 5 to 10 are updated where it changed their findings.

Every claim below has a command in the last section that reproduces it. Where something could not be verified, this report says so.

## Summary

| Area | Status |
|---|---|
| RBI dataset provenance | Verified: 200/200 hashes, 200/200 live URLs, no future-dated records |
| Pricing engine | Verified against QuantLib, a from-scratch reference and hand calculations; one solver bug found and fixed |
| Out-of-sample accuracy | Verified: 18.1 bp RMSE reproduced, no look-ahead; error sources identified |
| Intraday integration | Not connected. Framework only, not wired into the running API; one batch-crash bug fixed |
| Freshness and category labels | Verified in API responses and dashboard |
| Dashboard | Ten screens (sign-in plus pages A to H, bond detail) captured at 1440 and 390 px with no horizontal overflow and no console errors; production build passes |
| Database privileges | Fixed 2026-12-05: the API runs as `bondcore_app` (no superuser, no DDL, owns nothing); migrations run as `bondcore_migrator` (not a superuser). 31 privilege tests |
| Dashboard authentication | Fixed 2026-12-05: password sign-in, server-side sessions, HttpOnly cookies, CSRF, sign-in throttling; anonymous API access off by default. 28 API tests and 43 end-to-end checks |
| Docker | Not verified. Docker engine still not running on 2026-12-05 |
| Security | Both open findings from 2026-12-03 fixed; remaining items in section 11 |
| Tests | 391 passed on 2026-12-05 (332 after the first audit, 297 before it) |

## Requirements

### Verified (with evidence)

- Deterministic pricing: price from yield, yield from price, accrued interest, clean/dirty, Macaulay and modified duration, convexity, DV01, effective duration, key-rate DV01, Z-spread. Evidence: engine tests and the reference comparisons below.
- Day counts 30E/360, 30/360, ACT/365F, ACT/360, ACT/ACT-ISDA, ACT/ACT-ICMA; front and back stubs; leap years; settlement validation.
- Real market data: 200 RBI press releases with provenance, re-verified against rbi.org.in today.
- Data validation and rejection with stored reasons.
- Model curve (NSS) with walk-forward validation and no look-ahead.
- Price elasticity estimate with stated caveats.
- REST API with API keys and dashboard sessions, three roles, rate limiting, audit log, uniform error envelope.
- Dashboard sign-in and sign-out, with role boundaries enforced by the API (section 11).
- PostgreSQL schema (21 tables plus `alembic_version`) with two Alembic revisions; `alembic check` shows no drift. Separate migration and runtime roles (section 11).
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
- User management in the dashboard or API. Accounts and passwords are set with the `bondcore set-password` command; there is no self-service password change or reset.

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

`npx tsc --noEmit` and `npm run build` pass.

Rechecked on 2026-12-05 after sign-in was added, against the production standalone server (`node server.js`, as in the dashboard image). `audit/capture_screenshots.py` signs in as the local admin, loads each screen in headless Edge and records the page width against the viewport and any console errors (`audit/out/screenshots_desktop.json`, `audit/out/screenshots_mobile.json`):

| Viewport | Screens | Horizontal overflow | Console errors |
|---|---|---|---|
| 1440 × 1300 | sign-in, A, B list, B detail, C, D, E, F, G, H | none | none |
| 390 × 844, touch | same ten | none | none |

The first desktop run found the Overview page 97 px wider than the viewport: the Data sources table did not fit its column at 1440 px, because the table-scroll rule from the first audit applied only below 1100 px. The rule now applies at every width. The System page's access card said "Key required"; it now says "Sign-in required" and shows the caller's role. The screenshots in `docs/screenshots/` (desktop) and `docs/screenshots/mobile/` were captured after both fixes.

## 6. Docker

Not verified. Docker Desktop's UI processes are running, but its `docker-desktop` WSL distribution is stopped, and `docker version` and `docker info` time out after 20 s. No image was built, no container was started, and no migration or valuation was run inside Docker. This remains an outstanding verification item. What was verified on the host:
- `docker compose config --quiet` passes;
- each Dockerfile step (`pip install -r requirements.lock`, `npm ci`, `next build`, `bondcore demo`) succeeds on the host.

Rechecked 2026-12-05: `docker info` fails with "open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified", and `wsl -l -v` lists `docker-desktop` as Stopped. The engine was not started for this check. The compose file with the new role variables passes `docker compose config --quiet`. Not verified in containers: the PostgreSQL init script that creates the two roles, migrations as `bondcore_migrator` inside the API container, the API running as `bondcore_app`, `FORWARDED_ALLOW_IPS` handling, and sign-in through the web container. Each of these was exercised on the host against the local PostgreSQL 18 cluster and the standalone Next.js server.

## 7. Security and data integrity

| Area | Finding |
|---|---|
| Authentication | Dashboard users sign in with a password (scrypt) and get a server-side session; programmatic clients use API keys compared with `hmac.compare_digest` and stored as SHA-256. Unknown key or session → 401 (tested). Details in section 11 |
| Authorisation | Write routes declare permissions; analyst cannot ingest or read audit; audit needs `read_audit`; the same checks hold for sessions (tested) |
| Anonymous access | Off by default since 2026-12-05: every API route except `/api/health*` needs a session or key (tested). `BONDCORE_ALLOW_ANONYMOUS_READ=true` re-enables read-only access |
| Rate limiting | Token bucket per key/IP, 429 with `Retry-After` (tested). Per process, so N workers allow N times the limit |
| SQL | All queries through SQLAlchemy with bound parameters; the only literal SQL is two constant health queries |
| Error handling | Unhandled exceptions return a generic 500 with a request id; only the exception type is logged |
| Secrets | `.env` and `frontend/.env.local` untracked; settings use `SecretStr`. Scan of tracked files, `logs/`, `audit/out/`, `out/` and `benchmarks/results/` for the actual values of every key and the database password: no matches |
| Dashboard proxy | Forwards only `/api/v1/*` and `/api/health*` with the signed-in user's session token, strips client headers except content type and request id, caps bodies at 6 MB, requires a same-origin CSRF token on POST; X-Frame-Options DENY confirmed (it blocked an iframe during testing). The shared analyst key it used to add was removed on 2026-12-05 |
| Database role | Fixed 2026-12-05 (was open on 2026-12-03): runtime and migration roles separated, neither a superuser. Section 11 |
| Dashboard login | Fixed 2026-12-05 (was open on 2026-12-03): sign-in required for every page and data request. Section 11 |
| Commit timing (found 2026-12-05) | The request database session committed after the response had been sent (FastAPI's default for `yield` dependencies). A client acting on a response at once could miss the write, and a failed commit would not have changed the status code. Now committed before the response on every route (section 11) |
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
- Docker build and compose stack unverified, including the role-creation init script and sign-in through the containers.
- Sign-in limits that depend on the client address can be evaded by a client that sets `X-Forwarded-For` (section 11). The per-username limit cannot.
- Model curve accuracy is weak for 1–7 year G-Secs and 182-day bills (see section 3).
- Elasticity: G-Sec E = 2.17, 95% CI −0.32 to 4.66, R² 0.03. Not significant.
- Weekend-only calendar, no ex-coupon handling, fixed-coupon bullet bonds and T-Bills only.
- Windows-only test environment; rate limiter per process.

## 10. Reproducing the results

Setup (PowerShell or Git Bash, from the repository root):

```bash
python -m venv .venv && . .venv/Scripts/activate
pip install -r requirements.lock && pip install --no-deps -e .
cp .env.example .env            # set the role passwords, both database URLs and the admin key
# once, as the PostgreSQL superuser, per database (bondcore and bondcore_test):
BONDCORE_DB_NAME=bondcore psql -h HOST -U SUPERUSER -d postgres -f docker/postgres/roles.sql
bondcore migrate && bondcore seed
bondcore set-password admin --role admin --generate-to .secrets/dashboard-admin.txt
```

| Result | Command |
|---|---|
| All tests (391) | `python -m pytest -q` |
| Database privilege tests | `python -m pytest -q tests/integration/test_db_privileges.py` |
| Sign-in and session tests | `python -m pytest -q tests/integration/test_auth.py` |
| End-to-end sign-in checks (API on 8000, dashboard on 3000, users admin/analyst/viewer) | `python audit/e2e_auth_check.py` |
| Screenshots and overflow check | `python audit/capture_screenshots.py` and `python audit/capture_screenshots.py --mobile` |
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

## 11. Security and operational closure (2026-12-05)

### Recovery point

Taken before any change and verified:

| Item | Result |
|---|---|
| Git tag | `pre-security-2026-12-05` on `fa4a8b1`, working tree clean |
| Dumps | `pg_dump -Fc` of `bondcore` and `bondcore_test` in `backups/` (gitignored), SHA-256 in `backups/SHA256SUMS` |
| Restore test | `bondcore` dump restored into a scratch database: row counts identical in all 21 tables; MD5 over every row of `market_observations` and `raw_documents` identical; scratch database dropped |
| Previous `.env` | Copied to `backups/` before the database URLs changed |

### Database privileges

Two roles, created by `docker/postgres/roles.sql` (run by the cluster superuser; passwords come from environment variables through `\getenv`, never from the command line):

| Role | Attributes | Used by |
|---|---|---|
| `bondcore_migrator` | LOGIN, not superuser, no CREATEROLE, no CREATEDB, connection limit 5. Owns both databases, the `public` schema (through `pg_database_owner`) and every table | `bondcore migrate` and Alembic only (`BONDCORE_MIGRATION_DATABASE_URL`) |
| `bondcore_app` | LOGIN, not superuser, no CREATEROLE, no CREATEDB, NOINHERIT, member of no role, connection limit 60, `statement_timeout` 120 s, `idle_in_transaction_session_timeout` 60 s | API, seeding, ingestion, CLI (`BONDCORE_DATABASE_URL`) |

`REVOKE ALL ON DATABASE ... FROM PUBLIC` leaves `CONNECT` for `bondcore_app` only, and removes `TEMP`. Nobody but the owner may create objects in `public`. The cluster's bootstrap superuser `bondcore` is no longer used by anything in the application; its password stays in `.env` as `POSTGRES_PASSWORD` for administration and compose.

Table grants are applied by the migration step itself (`src/bondcore/db/privileges.py`, called from `migrations/env.py` after every run), so a table added by a later migration is covered when it is created:

| Tables | `bondcore_app` privileges |
|---|---|
| 19 data tables | SELECT, INSERT, UPDATE (the application never deletes rows) |
| `audit_events` | SELECT, INSERT: the API cannot change or erase the audit trail |
| `alembic_version` | SELECT |
| `user_sessions` | SELECT, INSERT, UPDATE, DELETE (expired sessions are purged) |
| all sequences | USAGE, SELECT |

Verified by `tests/integration/test_db_privileges.py` (31 tests, connecting as the real roles):
- role attributes as above; `bondcore_app` owns no relation and not the database; `bondcore_migrator` owns every table and is not a superuser;
- the grants on every table equal the policy above;
- `bondcore_app` can read, insert and update (in a rolled-back transaction);
- refused with SQLSTATE 42501 for `bondcore_app`: CREATE TABLE, CREATE SCHEMA, CREATE TEMP TABLE, DROP TABLE, ALTER TABLE, CREATE INDEX, TRUNCATE, DELETE on data tables, UPDATE and DELETE on `audit_events`, UPDATE on `alembic_version`, CREATE ROLE, SET ROLE `bondcore_migrator`, `pg_read_file`, COPY TO PROGRAM, CREATE DATABASE, ALTER SYSTEM;
- a GRANT issued by `bondcore_app` grants nothing (PostgreSQL only warns, so the test checks the resulting privileges);
- six Alembic operations (add, alter and drop column or table, create and drop index) run on a `bondcore_app` connection are refused; the same operations succeed for `bondcore_migrator`.

Operational checks on the host: `bondcore migrate` as the migrator applied the new revision and the grants; the API started as `bondcore_app` and `/api/health/ready` reports `"least_privilege_role": true`; the API logs a warning at start-up if its role is a superuser, owns the database or can create in the schema. The integration suite migrates `bondcore_test` down to base and up to head as the migrator on every run, then seeds and serves as `bondcore_app`.

### Dashboard authentication

How it works:
- Accounts are users with a password, created with `bondcore set-password NAME --role ROLE` (prompt, `--password-stdin`, or `--generate-to FILE`, which writes a random password to a file and does not print it). Minimum 12 characters. Changing a password ends the user's sessions; `bondcore revoke-sessions NAME` does so directly.
- Passwords are hashed with scrypt (N=2^17, r=8, p=1, 16-byte salt; Python standard library, no new dependency). An unknown user costs the same hash computation as a known one.
- `POST /api/v1/auth/login` returns a 256-bit random session token. The database stores only its SHA-256 in `user_sessions`. Sessions end 8 hours after sign-in or after 30 minutes without a request, and on sign-out, password change or account deactivation.
- Every failure returns the same 401 `invalid_credentials` message. Failures are written to `audit_events` (attempted name, client address, reason, never the password). Five failures for a username within 15 minutes, counted since its last successful sign-in, block that username; 20 failures from one client address within 15 minutes block that address. Both return 429 with `Retry-After`. The counts come from the database, so they hold across API workers and restarts.
- The Next.js server keeps the token in the `__Host-bc_session` cookie (HttpOnly, Secure, SameSite=Strict, Path=/, at most 8 h). Browser JavaScript never sees it. `__Host-bc_csrf` holds a SHA-256 derived from the token; page scripts copy it into an `X-CSRF-Token` header on every POST. POST requests also need an `Origin` matching the dashboard host and a same-origin `Sec-Fetch-Site` when one is sent.
- `src/proxy.ts` (Next.js 16's renamed middleware) redirects page requests without a session cookie to `/login?next=...` and answers API requests with 401. It checks only that the cookie exists. The API validates the token on every data request, so a forged or expired cookie gets 401, and the dashboard clears the cookies and sends the user to sign in. The post-sign-in redirect accepts same-site paths only.
- The shared dashboard API key (`BONDCORE_UI_API_KEY`) is removed. Anonymous API access is off by default. API keys remain for programmatic clients; the admin key in `.env` is unchanged.

Test results:

| Suite | Result |
|---|---|
| `tests/integration/test_auth.py` | 28 passed: sign-in and `me`; case-insensitive usernames; token stored only as a hash; scrypt parameters in the stored hash; wrong password, unknown user, disabled account and API-key-only user all give the identical response; a 300-character password in a validation error is not echoed; failed and successful sign-ins audited without the password; malformed `Authorization` headers; unknown token; a bad session token is not rescued by an API key; absolute expiry; idle expiry; activity refreshes the idle timer; sign-out revokes the token; sign-out needs a session; deactivating a user ends their sessions; viewer, analyst and admin boundaries through sessions (analyst prices but cannot ingest or read the audit log; admin reads it); per-username lockout with `Retry-After`; success resets the username count; per-address limit with a second address unaffected |
| `tests/integration/test_api.py` | 45 passed, now with anonymous access off: requests without credentials get 401 `authentication_required`, health probes stay open, and the default test client is a viewer API user |
| `audit/e2e_auth_check.py` against the production standalone dashboard and the API | 43 of 43 checks passed, three runs in a row (`audit/out/e2e_auth.json`): unauthenticated pages redirect to sign-in; proxy and direct API return 401; wrong and unknown credentials; sign-in without `Origin` or from another origin refused; the data proxy does not expose the API's sign-in route; cookie attributes; no token in the response body; CSRF missing, wrong, or right token from another origin all refused; analyst prices, cannot ingest or read the audit log; viewer cannot price; admin reads the audit log, which holds no attempted passwords; forged cookie gives 401 and is cleared; the session token is not accepted as an API key; forged-CSRF sign-out refused; sign-out clears both cookies and revokes the token at the API; per-username throttling (5 × 401 then 429) and per-address throttling (20 × 401 then 429, another address unaffected) through the dashboard |
| Expiry through the dashboard (ad hoc, same stack) | After moving a live session's `expires_at` into the past, and separately its `last_seen_at` back 31 minutes: data request 401 `session_expired`, both cookies cleared, next page load redirected to sign-in |

Problems found while testing, and fixed:
- Commit after response. The `get_db` dependency committed after FastAPI had sent the response (the default for `yield` dependencies in FastAPI 0.165). A browser that signed in and posted immediately could reach the API before the session row was committed, and the end-to-end check "viewer cannot price" failed intermittently with 401 `invalid_session`. Every route now uses `Depends(get_db, scope="function")`, which commits before the response is sent. This also affected earlier write routes: a commit failure there would have returned a success status. Sign-in and sign-out also commit explicitly.
- The first version of the migration privilege test relied on a full Alembic downgrade, which the new revision's guard stops first when password users exist. The test now drives Alembic operations directly.
- The end-to-end script reused fixed throwaway usernames and one client address, so a second run inside 15 minutes hit the limits it was testing. It now uses fresh names and random addresses per run.

### Findings remaining

| Finding | Detail |
|---|---|
| Spoofable client address | The dashboard forwards `X-Forwarded-For`, and Next.js keeps a client-supplied value instead of replacing it. A client can therefore change the address the per-address limit sees. The per-username limit does not depend on it. A shared deployment should put a reverse proxy in front that overwrites `X-Forwarded-For` |
| Username lockout as denial of service | Five wrong passwords block a username for up to 15 minutes, including its real owner |
| Rate limiter per process | The general request limiter is still in memory per worker (sign-in limits are not) |
| No account management interface | Users are created, changed and disabled from the CLI or the database; no password change or reset in the dashboard; no multi-factor authentication |
| Superuser password in `.env` | `POSTGRES_PASSWORD` sits in the same file as the application settings. The application does not read it; compose passes it only to the database container |
| Local secret files | `.secrets/` and `backups/` are gitignored. NTFS ignores the 0600 mode requested for generated password files, so they carry the folder's default Windows permissions |
| Dependency audit not repeated | No dependency was added in this phase; `pip-audit` and `npm audit` were not re-run |

### Operational verification

| Check | Result |
|---|---|
| Full test suite | 391 passed (engine 265, market data 21, API 45, sign-in 28, database privileges 31, demo 1) in 135 s |
| Schema drift | `alembic check`: no new upgrade operations |
| Dashboard | `npx tsc --noEmit` passes; `npm run build` passes and lists the route guard (Proxy) and the `/login`, `/api/auth/login`, `/api/auth/logout` routes |
| API and dashboard integration | Production standalone server on 127.0.0.1:3000 against the API on 127.0.0.1:8000: end-to-end checks above |
| Screenshots | 10 desktop and 10 mobile captures, no overflow, no console errors (section 5) |
| Secret scan | The actual values of the admin key, both role passwords, the superuser password (current and pre-change) and the three dashboard passwords searched for in all 350 tracked files, 31 untracked files, `logs/` and `audit/out/`, PNG bytes included: no matches. Pattern search (connection strings with passwords, API-key prefixes, bearer tokens, private keys) in committable files found only the `CHANGE_ME` and `USER:PASS` placeholders |
| Git | No remote configured (`git remote -v` empty); tags `pre-audit-2026-12-03` and `pre-security-2026-12-05` present; work committed locally only |
| Docker | Not verified (section 6) |

### Not verified

- Anything inside Docker: image builds, the role init script on a fresh PostgreSQL volume, migrations and serving under the two roles in containers, cookies and `X-Forwarded-For` through the web container.
- Linux and macOS; browsers other than headless Edge for the screenshots (cookie attributes were checked from the raw `Set-Cookie` headers).
- Behaviour behind a TLS reverse proxy on a host name other than localhost.
