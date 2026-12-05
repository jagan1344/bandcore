# Testing

```bash
python -m pytest -q                 # everything (391 tests)
python -m pytest -q -m "not db"     # no database needed
python -m pytest -q tests/engine    # engine only
```

Last full run on the development machine (2026-12-05, after the security closure): 391 passed in 135 s.

| Suite | File | Tests |
|---|---|---|
| Pricing invariants | `tests/engine/test_pricing_invariants.py` | 117 |
| QuantLib reference | `tests/engine/test_quantlib_reference.py` | 80 |
| Day count and schedule | `tests/engine/test_daycount_schedule.py` | 21 |
| Independent audit (hand examples, from-scratch reference, QuantLib edge cases) | `tests/engine/test_independent_audit.py` | 32 |
| Curves, scenarios, batch, elasticity | `tests/engine/test_curves_scenarios.py` | 15 |
| Market-data units | `tests/marketdata/test_ingestion_units.py` | 21 |
| API and database integration | `tests/integration/test_api.py` | 45 |
| Sign-in, sessions, throttling | `tests/integration/test_auth.py` | 28 |
| PostgreSQL role privileges | `tests/integration/test_db_privileges.py` | 31 |
| End-to-end demo | `tests/demo/test_demo.py` | 1 |

Counts include parametrised cases. Markers: `db` (needs PostgreSQL), `slow`, `network` (none of the default tests touch the network).

## Engine invariants

These hold for every bond in a seeded random set (fixed seeds, so failures reproduce):

- identical inputs give bit-identical outputs;
- dirty = clean + accrued exactly, and yield → price → yield round-trips to 1e-9 in both yield and price;
- price is strictly decreasing in yield;
- a bond whose yield equals its coupon prices at 100 on a coupon date;
- coupon amounts and accrued interest match hand calculations under 30E/360;
- the float kernel matches the 28-digit `Decimal` reference to 1e-10;
- Macaulay, modified duration, convexity and DV01 match central finite differences;
- 8 threads pricing 200 valuations concurrently get the same answers as a serial run;
- key-rate DV01s sum to the curve DV01 (1e-8);
- the batch kernel matches the scalar path;
- on a flat curve, curve pricing equals yield pricing.

Edge cases: settlement on or after maturity, near-maturity bonds, negative yields, yields near the ±bounds, prices with no yield in range (a clear error, not a guess), short and long front stubs, back stubs, end-of-month and leap-year maturities, an off-cycle first coupon (rejected), business-day adjustment that moves only the payment date, T-Bills that must use the money-market convention.

## QuantLib reference

80 random G-Sec-style bonds (seed 2024) priced by BondCore and by QuantLib 1.44 with the matching conventions. Tolerances: accrued 1e-9, clean price 1e-8, yield 1e-8, Macaulay and modified duration 1e-7, convexity 1e-5. QuantLib is a test dependency only.

## Market data

- Parsers on archived RBI pages (`tests/fixtures/rbi/`), including the page that exposed the "Non-Competitive" regex bug and a results page with a "–" cut-off.
- HTTP client: 503 is retried, 404 is not, connection errors mark the provider DOWN, 429 honours `Retry-After`.
- Freshness labels at the boundaries.
- Intraday adapter: per-quote outcomes in one batch are exactly ACCEPTED, ACCEPTED, DUPLICATE, INVALID, ACCEPTED, INVALID; a batch is processed in timestamp order; a quote older than one already accepted in an earlier batch is OUT_OF_ORDER; the supervisor backs off and recovers.
- File import: valid and malformed CSV.

## Integration

Runs against a separate database (`BONDCORE_TEST_DATABASE_URL` and `BONDCORE_TEST_MIGRATION_DATABASE_URL`, or the configured URLs with the database name changed to `bondcore_test`). The fixture downgrades to base and upgrades to head as the migration role, then ingests the archive, fits curves and serves requests as the runtime role, once per session, with random keys and passwords generated for the run. Anonymous access is off, as in production; the default test client is a viewer API user. Skipped if the database is unreachable.

What it covers:

- health, readiness and security headers;
- 401 without credentials and for unknown keys, 403 for missing permissions, analyst cannot ingest, audit log needs `read_audit`, 429 with `Retry-After`;
- sign-in: identical failures for wrong password, unknown, disabled and password-less users; token and password stored only as hashes; absolute and idle expiry; sign-out revocation; role boundaries through sessions; per-username and per-address throttling;
- database roles: runtime role attributes and grants, 17 privileged statements and 6 Alembic operations refused for the runtime role, DDL allowed for the migration role;
- the API reproduces RBI cut-off yields within 0.005 bp and matches the engine exactly;
- market valuations carry HISTORICAL_OBSERVED source and an old input returns `OK_STALE_INPUT`;
- batch results equal single results;
- the latest curve is MODEL_DERIVED, interpolation flags extrapolation at 50 years but not at 10;
- no provider ever reports LIVE;
- re-ingestion is idempotent;
- a CCIL-format NSS file imported as SYNTHETIC is never the default curve, and a bad file returns `invalid_file`;
- every GET endpoint the dashboard uses returns 200.

## Demo

`tests/demo/test_demo.py` runs `python -m bondcore.demo` in a subprocess and checks the report contents and that it finishes in under 180 s.

## Static checks

- `npx tsc --noEmit` and `next build` pass for the dashboard.
- `alembic check` reports no drift between the models and the migration.
- `pip-audit` reports no known vulnerabilities in the pinned Python dependencies; `npm audit --omit=dev` reports none for the dashboard.

## End-to-end checks against a running stack

Not part of pytest, because they need the API on port 8000 and the built dashboard on port 3000, with local users `admin`, `analyst` and `viewer` whose passwords are in `.secrets/dashboard-NAME.txt`:

```bash
python audit/e2e_auth_check.py               # 43 checks: redirects, cookies, CSRF, roles, sign-out, throttling
python audit/capture_screenshots.py          # desktop screenshots + overflow and console-error check
python audit/capture_screenshots.py --mobile # 390 x 844
```

Last run 2026-12-05: 43 of 43 checks passed three times in a row; 10 screens at each size with no horizontal overflow and no console errors.
