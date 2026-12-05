# BondCore

A deterministic bond pricing engine for Indian Government securities, with a market-data pipeline built on real RBI auction results, a REST API and an analytics dashboard.

Problem 1 of the Yubi Engineering Campus Challenge: High-Precision Bond Pricing Engine.

## Run it (one command)

```bash
make run
```

This builds the Docker image and runs the end-to-end demo on the bundled sample data: 200 archived RBI press releases (SHA-256 verified) are parsed, validated and stored, RBI's published cut-off yields are reproduced from the published prices, 47 yield curves are fitted, a walk-forward out-of-sample test is run and one security is priced with full risk. It needs no database server. The demo itself takes about 30 seconds; the report is written to `out/demo_report.json`.

Without `make`:

```bash
docker build -t bondcore . && docker run --rm bondcore
```

Without Docker (Python 3.13, see "Local setup" below):

```bash
python -m bondcore.demo
```

Measured on the development machine: the demo ran in 28.5 s. The Docker build could not be run on that machine because the Docker engine was not available (see `docs/KNOWN_LIMITATIONS.md`). The compose file validates with `docker compose config`.

## Full stack (database, API, dashboard)

```bash
cp .env.example .env        # fill in POSTGRES_PASSWORD, BONDCORE_MIGRATOR_PASSWORD, BONDCORE_APP_PASSWORD, BONDCORE_ADMIN_API_KEY
docker compose up --build   # or: make up
docker compose exec api bondcore set-password admin --role admin   # first dashboard user (prompts for a password)
```

- Dashboard: http://localhost:3000
- API docs (OpenAPI): http://localhost:8000/api/docs

The API container applies migrations and loads the archived RBI data on start. Loading is idempotent, so restarts insert nothing new. The database container creates two roles on first start: `bondcore_migrator` owns the schema and runs migrations, and the API runs as `bondcore_app`, which can read and write rows but not change the schema. The dashboard needs a sign-in; accounts are created with `bondcore set-password`.

The compose stack has not been run end to end: the Docker engine was not available on the development machine. Every step was run on the host instead (see `FINAL_AUDIT_REPORT.md`, sections 6 and 11).

## What it does

The engine prices fixed-coupon G-Secs, zero-coupon bonds and Treasury Bills from a yield, solves yield from a price, discounts on a zero curve and computes accrued interest, Macaulay and modified duration, convexity, DV01, effective duration and key-rate DV01. Day counts supported: 30E/360 (Indian G-Sec convention), 30/360, ACT/365F, ACT/360, ACT/ACT-ISDA and ACT/ACT-ICMA. Contractual amounts use exact rational arithmetic, and every price is reproducible bit for bit.

Market data comes from RBI primary-auction press releases (notices and full results), which RBI permits to be reproduced with acknowledgement. CCIL and FBIL publish official curves but their terms do not allow automated collection, so those are supported through a validated manual file import. No live price feed is configured, and the system never presents data as live. See `docs/MARKET_DATA_SOURCES.md`.

The model curve is a Nelson-Siegel-Svensson fit to RBI auction cut-off prices over a trailing 28-day window. It is labelled `MODEL_DERIVED` everywhere and is kept separate from observed data.

Price elasticity of demand is estimated from auction bid-to-cover ratios against the cut-off price relative to the out-of-sample model price, with robust standard errors and explicit caveats about simultaneity bias.

## Execution flow

```
RBI website ──(polite HTTP, RSS / monthly archive)──> data/raw/rbi/*.html.gz + manifest (SHA-256)
     │
     ▼
parse notices & results ──> validate (presence, ranges, engine-vs-RBI yield cross-check, jumps)
     │                          │
     ▼                          ▼
PostgreSQL: bonds, market_observations (with provenance), data_quality_results, ingestion_jobs
     │
     ├──> NSS curve fit per auction date ──> yield_curves (+ points, discount factors)
     │
     ▼
FastAPI (/api/v1, sessions and API keys, RBAC, rate limiting, audit log; runs as a row-access-only DB role)
     │
     ▼
Next.js dashboard (sign-in; session token kept in an HttpOnly cookie by the server-side proxy)
```

Details: `docs/ARCHITECTURE.md`.

## Local setup (without Docker)

Requires Python 3.13 and PostgreSQL (any recent version; developed against 18). Node 24 for the dashboard.

```bash
python -m venv .venv && . .venv/Scripts/activate        # Linux/macOS: . .venv/bin/activate
pip install -r requirements.lock && pip install --no-deps -e .
cp .env.example .env                                     # role passwords, both database URLs, admin key
# once per database, as the PostgreSQL superuser (creates bondcore_migrator and bondcore_app):
BONDCORE_DB_NAME=bondcore psql -h 127.0.0.1 -U postgres -d postgres -f docker/postgres/roles.sql
bondcore migrate                                         # runs as bondcore_migrator
bondcore seed                                            # ingest data/raw/rbi + fit curves (~45 s)
bondcore set-password admin --role admin                 # dashboard account (prompts for a password)
bondcore serve                                           # API on http://127.0.0.1:8000, as bondcore_app
```

Dashboard:

```bash
cd frontend
npm ci
cp .env.local.example .env.local                         # BONDCORE_API_URL
npm run dev                                              # http://127.0.0.1:3000
```

Other commands: `bondcore fetch-rbi --months N` (retrieve more RBI releases), `bondcore poll-rbi` (daily update from RBI's RSS feed), `bondcore create-user NAME ROLE` (API key for programmatic access, printed once), `bondcore set-password NAME [--role ROLE]` and `bondcore revoke-sessions NAME` (dashboard accounts), `bondcore report` (accuracy summary).

## Tests

```bash
python -m pytest -q
```

391 tests: 265 engine (including 80 random and 14 edge-case comparisons with QuantLib, a from-scratch reference and the pricing invariants), 21 market-data, 104 integration tests against a separate `bondcore_test` database (45 API, 28 sign-in and session, 31 database privilege; skipped if no database is reachable) and the demo test. See `docs/TESTING.md`.

## Results (measured)

| Check | Result |
|---|---|
| Engine yield vs RBI published yield (244 auctions) | MAE 0.0024 bp, max 0.0050 bp |
| Out-of-sample curve price of next auction (229 predictions) | yield RMSE 18.1 bp (G-Sec 22.1, T-Bill 14.3) |
| Single valuation, 10y G-Sec, price from yield | p50 283 µs, p99 688 µs |
| Vectorised batch, 10,000 bonds | 486k prices/s, 76k yields/s |
| API, 1 worker, 1 user | p50 12 ms, p95 59 ms |
| API, 4 workers, 50 users | 115 req/s, 0 failures |

Environment and method: `docs/PERFORMANCE_REPORT.md`. Raw output: `benchmarks/results/`.

## Repository layout

```
src/bondcore/engine/       pricing engine (pure, no I/O)
src/bondcore/marketdata/   RBI connector, parsers, validation, freshness, file import, intraday framework
src/bondcore/services/     curve building, valuation, analytics
src/bondcore/api/          FastAPI app, auth, routers
src/bondcore/db/           SQLAlchemy models; migrations/ holds Alembic revisions
frontend/                  Next.js dashboard
tests/                     engine, marketdata, integration, demo
benchmarks/                engine, pipeline and Locust API benchmarks + results
data/raw/rbi/              archived RBI press releases (gzip) + manifest
docs/                      design and operations documentation
```

## Documentation

The final audit, with what is and is not verified, is in `FINAL_AUDIT_REPORT.md`.


`docs/ARCHITECTURE.md`, `docs/PRICING_METHODOLOGY.md`, `docs/MARKET_DATA_SOURCES.md`, `docs/DATA_PROVENANCE.md`, `docs/API_DOCUMENTATION.md`, `docs/DATABASE_SCHEMA.md`, `docs/TESTING.md`, `docs/PERFORMANCE_REPORT.md`, `docs/DEPLOYMENT.md`, `docs/SECURITY.md`, `docs/KNOWN_LIMITATIONS.md`, `docs/IMPLEMENTATION_LOG.md`.

Source acknowledgement: market data in this repository is from the Reserve Bank of India's press releases (https://www.rbi.org.in).
