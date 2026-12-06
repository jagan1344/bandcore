# Architecture

BondCore has four layers. Each depends only on the layer below it.

```
frontend/ (Next.js 16, React 19)        browser ──> /login, /api/auth/*, /api/bc/* proxy (session cookie → Bearer token)
        │
src/bondcore/api/ (FastAPI)              /api/v1/*, sessions and API keys, RBAC, rate limit, audit, error envelope
        │
src/bondcore/services/                   valuation, curve building, analytics, bond mapping
src/bondcore/marketdata/                 RBI connector, parsers, validation, freshness, file import, intraday framework
        │
src/bondcore/engine/                     pure pricing library: no I/O, no database, no clock
src/bondcore/db/ + migrations/           SQLAlchemy models, Alembic revisions, PostgreSQL (schema owner and runtime role)
```

## Engine (`src/bondcore/engine`)

Pure functions over immutable inputs. Nothing in the engine reads the clock, the environment or the database, so identical inputs always give identical outputs.

| Module | Responsibility |
|---|---|
| `instruments.py` | `Bond` term sheet (frozen dataclass); `indian_gsec`, `indian_tbill` constructors |
| `daycount.py` | 30E/360, 30/360, ACT/365F, ACT/360, ACT/ACT-ISDA, ACT/ACT-ICMA as exact `Fraction` |
| `calendar.py` | weekend-only calendar plus caller-supplied holiday lists; business-day conventions |
| `schedule.py` | coupon schedule generated backward from maturity; front and back stubs |
| `cashflows.py` | cash flows per 100 face from a settlement date; exact amounts, fractional exponents |
| `pricing.py` | price from yield, yield from price (Newton, Brent fallback), analytic risk, Decimal reference |
| `curves.py` | zero curve, NSS curve, curve pricing, key-rate DV01, Z-spread, NSS fitting, curve validation |
| `batch.py` | padded NumPy arrays for vectorised price and yield over many bonds |
| `scenario.py` | yield and curve shocks with full revaluation |
| `elasticity.py` | OLS elasticity estimate with HC1 errors and reported caveats |

## Market data (`src/bondcore/marketdata`)

| Module | Responsibility |
|---|---|
| `rbi_fetch.py` | polite HTTP retrieval of RBI press releases (RSS and monthly archive), 2 s minimum spacing |
| `rbi.py`, `htmltables.py` | parsers for auction notices and full auction results |
| `pipeline.py` | the 11-step ingestion workflow (see `DATA_PROVENANCE.md`) |
| `validation.py` | presence, range, yield cross-check, jump and settlement checks |
| `freshness.py` | LIVE / DELAYED / CURRENT / HISTORICAL / STALE / SIMULATED / UNAVAILABLE |
| `files.py` | validated CSV/JSON import (CCIL NSS parameters, curve points, observations) |
| `intraday.py` | provider interface, polling adapter, de-duplication, ordering, supervisor with backoff |
| `http.py` | retry with backoff for 5xx and connection errors, `Retry-After` handling |
| `providers.py` | provider registry and role permissions |

## Services (`src/bondcore/services`)

- `valuation.py` resolves the pricing input (explicit yield or price, latest market observation, or a curve), flags stale inputs, runs the engine and persists request, result, cash flows and risk rows.
- `curves.py` selects observations in a 28-day window, fits NSS (minimum 8 observations), validates the result and stores the curve with points on a display grid and discount factors.
- `analytics.py` computes convention reproduction, the walk-forward out-of-sample backtest and elasticity. Results are cached per data version; the API warms the cache in a background thread on start-up.

## API (`src/bondcore/api`)

FastAPI app built in `app.py:create_app`. Middleware assigns a request id, applies the token-bucket rate limit, adds security headers and writes access logs. All errors use one envelope: `{"error": {"code", "message", "details", "request_id"}}`. Routes are listed in `API_DOCUMENTATION.md`.

## Frontend (`frontend/`)

Next.js app router with a sign-in page and nine pages (A overview, B bonds, C pricing, D curves, E market data, F risk, G scenarios, H system, I identifier review), plus a bond detail page.

Sign-in goes through `/api/auth/login`, a server route that calls the API's `/api/v1/auth/login` and stores the returned session token in an HttpOnly, Secure, SameSite=Strict cookie, plus a CSRF cookie derived from it. Data requests go to `/api/bc/[...path]`, which forwards to the API with the token as a Bearer header and, for POST, first checks the Origin and the CSRF header. `src/proxy.ts` sends requests without a session cookie to `/login`. The API validates the token on every request and applies the user's role, so the dashboard can do exactly what the signed-in user may do. Browser code never sees a token or key.

## Database access

The API, seeding and ingestion connect as `bondcore_app`, which can read, insert and update rows but owns nothing and cannot change the schema; it can only append to `audit_events`. Migrations run as `bondcore_migrator`, the owner of the schema, and re-apply the runtime role's table grants after every run (`src/bondcore/db/privileges.py`). Neither is a superuser. The request database session commits before the response is sent.

## Execution flow for one valuation

1. Dashboard posts `{bond_id, settlement_date, method: "market"}` to the proxy.
2. API authenticates the key, checks `price` permission and the rate limit.
3. `valuation.resolve_input` loads the newest cut-off price for the bond on or before settlement and marks it stale if it is more than 10 days old.
4. The engine builds cash flows, solves the yield and computes risk.
5. Request, result, cash flows and risk metrics are stored in one transaction with the input's source URL.
6. The response carries values as decimal strings, the input category and freshness, and status `OK` or `OK_STALE_INPUT`.

## Deployment shapes

- `make run` / `bondcore demo`: one process, temporary SQLite database, no network. Used for the 3-minute end-to-end check.
- `docker compose up`: PostgreSQL 18, API (2 uvicorn workers), dashboard. See `DEPLOYMENT.md`.
