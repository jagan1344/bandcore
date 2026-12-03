# Testing

```bash
python -m pytest -q                 # everything (332 tests)
python -m pytest -q -m "not db"     # no database needed
python -m pytest -q tests/engine    # engine only
```

Last full run on the development machine (after the final audit): 332 passed.

| Suite | File | Tests |
|---|---|---|
| Pricing invariants | `tests/engine/test_pricing_invariants.py` | 117 |
| QuantLib reference | `tests/engine/test_quantlib_reference.py` | 80 |
| Day count and schedule | `tests/engine/test_daycount_schedule.py` | 21 |
| Independent audit (hand examples, from-scratch reference, QuantLib edge cases) | `tests/engine/test_independent_audit.py` | 32 |
| Curves, scenarios, batch, elasticity | `tests/engine/test_curves_scenarios.py` | 15 |
| Market-data units | `tests/marketdata/test_ingestion_units.py` | 21 |
| API and database integration | `tests/integration/test_api.py` | 45 |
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

Runs against a separate database (`BONDCORE_TEST_DATABASE_URL`, or the main URL with the database name changed to `bondcore_test`). The fixture downgrades to base, upgrades to head, ingests the archive and fits curves once per session, with a random admin key generated for the run. Skipped if the database is unreachable.

What it covers:

- health, readiness and security headers;
- 401 for unknown keys, 403 for missing permissions, analyst cannot ingest, audit log needs `read_audit`, 429 with `Retry-After`;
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
