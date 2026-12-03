# Implementation log

All work was done on 2026-12-03 in `D:\yubi`, with local git commits only. No remote is configured and nothing was pushed or deployed.

## Commits

| Commit | Time (IST) | Content |
|---|---|---|
| f015785 | 15:26 | Pricing engine, day counts, schedules, risk, curves, scenarios, batch, elasticity; engine tests including QuantLib comparison |
| 79ab5e0 | 16:05 | PostgreSQL schema and Alembic migration, RBI retrieval and parsers, ingestion pipeline with validation, REST API with auth, RBAC and rate limiting, integration tests |
| 5f6351b | 16:23 | Next.js dashboard, pages A to H, server-side API proxy |
| 352fae1 | 16:41 | Benchmarks, one-command demo, Dockerfiles and compose, dashboard API key |
| (this snapshot) | | README, SUBMISSION, docs, Makefile, Docker command changes |

Each commit was made after the test suite passed, so any of them is a working recovery point.

## Decisions

| Decision | Reason |
|---|---|
| Exact `Fraction`/`Decimal` for contractual amounts, float64 for discounting | Accrued interest and coupons must be exact; float discounting error (< 1e-13 relative) is far below reporting precision and is verified against a Decimal reference |
| Newton with Brent fallback, explicit −50% to 500% bracket | Fast in the normal case, guaranteed to terminate, and reports "no solution" instead of guessing |
| RBI auction results as the only automated source | Public, dated, licensed for reuse with acknowledgement; CCIL forbids automated collection and FBIL terms were not confirmed |
| Store raw HTML with SHA-256 before parsing | Every observation can be traced and re-parsed if a parser changes |
| NSS on cut-off prices, 28-day window, duration-weighted residuals | Enough observations per fit (minimum 8) while staying close to the date; weighting makes residuals comparable to yield errors |
| Short rate β0+β1 as a bounded parameter, τ1 ≥ 0.25 y | Unbounded β1 produced implausible short rates; nothing shorter than a 91-day bill is observed |
| Walk-forward out-of-sample test as the accuracy measure | In-sample fit error flatters the model; pricing each auction with a curve built only from earlier ones measures real predictive error |
| Elasticity on bid-to-cover vs price relative to the walk-forward model price | Bid-to-cover is the only public demand quantity; using an out-of-sample reference avoids fitting the regressor to itself |
| Synthetic curves excluded from the default | An imported test curve must never silently price real bonds |
| SQLite for the one-command demo | Meets the 3-minute, no-setup requirement without a database server; production uses PostgreSQL |
| API key held by the Next.js server, not the browser | Keeps credentials out of client code |

## Problems found and fixed

| Problem | How it showed up | Fix |
|---|---|---|
| RBI parser regex matched "Competitive" inside "Non-Competitive" | Bid amounts disagreed with the RBI page in a parser test | Anchored section matching; regression fixture |
| NSS β1 ran to its bound | Implausible short-end rates in curve validation | Reparametrised on the short rate; τ1 lower bound |
| QuantLib API change in the reference test | Test errors after a QuantLib upgrade | Updated to the current call signature |
| `/system/status` returned 500 | Dashboard console error; `with db.connection()` closed the session's connection | Read the revision without the context manager; smoke tests for every dashboard GET |
| `/audit` readable anonymously | Review of route permissions | Requires `read_audit` |
| Imported SYNTHETIC curve became the default curve | Integration test after a CCIL-format import | `latest_curve` excludes SYNTHETIC unless asked |
| `interpolate` always reported `extrapolated: false` | Integration test at 50 years | Compares the tenor with the fit inputs' maturities |
| Out-of-sample endpoint took 85 s | Dashboard accuracy tab timed out | Vectorised NSS residuals with `np.add.reduceat` (about 20 s, results within 0.01 bp); start-up cache warm-up |
| A test printed the database URL with its password | pytest failure output included the fixture value | Fixture no longer returns the URL |
| First benchmark run was contaminated | Warm-up threads competing with Locust | Warm-up disabled for benchmark runs; benchmarks repeated |
| Demo on SQLite failed on BIGINT primary keys | `NOT NULL constraint failed: market_observations.id` | BIGINT with an INTEGER variant on SQLite |
| Demo wrote its report to a folder named `demo` | The module read the CLI subcommand as the output path | Argument handling fixed |
| A test assumed a price of 100,000 has no yield | It does at very negative yields | Lower bound documented at −50%; test corrected |
| Submission overstated the round-trip tolerance (1e-12) | Checked against the test while writing docs | Corrected to 1e-9, the tested value |

## Final audit (2026-12-03)

Recovery tag `pre-audit-2026-12-03` was created before any change. Findings and fixes, with evidence, are in `FINAL_AUDIT_REPORT.md`:

| Problem | Fix |
|---|---|
| A clean price of 0 returned a 2172% yield; the Newton path ignored the 500% bound | Newton roots outside the range are rejected; money-market closed form checks the range; non-positive clean prices rejected |
| One intraday quote without a timezone made the whole batch raise `TypeError` | Ordering treats naive timestamps as UTC; the quote is rejected as INVALID |
| Overview reported 44 data-quality failures; each of 22 was stored twice (original ingest and idempotent re-ingest) | Alert counts distinct failures |
| System page requested the audit log with a key that cannot read it (403 on every visit) | `/system/status` reports the caller's role; the page explains instead of requesting |
| Below 1100 px the sidebar filled the first screen and pages overflowed horizontally | Compact header with a scrollable nav row; tables, tabs and selects fit the viewport |

Audit tooling added: `audit/audit_dataset.py` (archive, database and live RBI verification), `audit/oos_error_report.py` (out-of-sample breakdown), `tests/engine/test_independent_audit.py`.

## Checks run before the final snapshot

- Full test suite (297 tests).
- `next build` and `tsc --noEmit` for the dashboard.
- `alembic check` for schema drift.
- `pip-audit` and `npm audit --omit=dev`.
- `docker compose config --quiet`.
- Secret scan of tracked files for keys, passwords and connection strings.
