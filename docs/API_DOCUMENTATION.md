# API documentation

Base URL `http://127.0.0.1:8000`. Interactive docs at `/api/docs`, schema at `/api/openapi.json`. Versioned routes live under `/api/v1`.

## Authentication and roles

Two kinds of credential:

- A session token from `POST /api/v1/auth/login`, sent as `Authorization: Bearer <token>`. This is how the dashboard works: its server keeps the token in an HttpOnly cookie and adds the header when it forwards a request. Sessions end 8 hours after sign-in, after 30 minutes without a request, or on sign-out. Accounts are created with `bondcore set-password NAME --role ROLE`; only a scrypt hash of the password is stored.
- An API key in `X-API-Key: <key>`, for scripts and integrations. `BONDCORE_ADMIN_API_KEY` in the environment has role admin; users created with `bondcore create-user NAME ROLE` get a key that is printed once and stored as SHA-256.

When both are sent, the session is used. Keys and hashes are compared in constant time.

| Role | Permissions |
|---|---|
| viewer | read |
| analyst | read, price, import, fit_curve, run_scenario |
| admin | analyst permissions plus ingest, manage_users, read_audit |

Every route except `/api/health` and `/api/health/ready` needs a session or a key. `BONDCORE_ALLOW_ANONYMOUS_READ=true` lets requests without credentials read as viewer; it is off by default.

Errors: 401 `authentication_required`, `invalid_api_key`, `invalid_session` (unknown, malformed or signed-out token) or `session_expired`; 403 `forbidden`.

### Sign-in

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/auth/login -H 'content-type: application/json' \
     -d '{"username": "analyst", "password": "..."}'
# {"token": "...", "token_type": "bearer", "expires_at": "2026-12-05T19:02:05+00:00",
#  "idle_timeout_s": 1800, "user": {"name": "analyst", "role": "analyst", "permissions": [...]}}
```

A wrong password, an unknown user, a disabled account and a user without a password all get the same 401 `invalid_credentials`. After 5 failures for one username, or 20 from one client address, within 15 minutes, sign-in returns 429 `login_rate_limited` with `Retry-After`. A successful sign-in resets the username count. Failures are recorded in the audit log as `auth.login_failed` with the attempted name and address, never the password.

## Rate limiting

Token bucket per session token or key (or per client IP when neither is sent): `BONDCORE_RATE_LIMIT_PER_MINUTE` (default 240) with burst `BONDCORE_RATE_LIMIT_BURST` (default 60). Exceeding it returns 429 with a `Retry-After` header. `/api/health*` is exempt. The bucket is per process; see `SECURITY.md`.

## Error format

```json
{"error": {"code": "invalid_request", "message": "Provide exactly one of bond_id or bond", "details": {}, "request_id": "3f9c0a1b2d4e5f60"}}
```

Every response has an `X-Request-ID` header (taken from the request if supplied). Validation errors return 422 with field details.

## Values

Prices, yields and risk numbers are returned as decimal strings so no precision is lost in JSON. Yields in responses are decimals (`"0.065000000000"` = 6.5%); `ytm_pct` is also given. Request yields are in percent.

## Routes

| Method | Path | Permission | Purpose |
|---|---|---|---|
| GET | /api/health | none | liveness |
| GET | /api/health/ready | none | database reachable, migration revision, `least_privilege_role` |
| POST | /api/v1/auth/login | none | username and password → session token (throttled) |
| POST | /api/v1/auth/logout | session | revoke the calling session |
| GET | /api/v1/auth/me | any credential | caller's name, role, permissions, session expiry |
| GET | /api/v1/bonds | read | list; `q`, `bond_type`, `maturity_from`, `maturity_to`, `include_matured`, `sort`, `page`, `size` |
| POST | /api/v1/bonds | import | create a bond master record |
| GET | /api/v1/bonds/summary | read | universe counts by type and maturity bucket |
| GET | /api/v1/bonds/{bond_id} | read | term sheet and latest observations |
| GET | /api/v1/bonds/{bond_id}/schedule | read | coupon schedule; optional `settlement` |
| GET | /api/v1/bonds/{bond_id}/observations | read | observations; `observation_type`, `page`, `size` |
| GET | /api/v1/bonds/{bond_id}/history | read | cut-off yield and price history |
| POST | /api/v1/pricing/value | price | value one bond (persisted) |
| POST | /api/v1/pricing/ytm | price | yield from clean price |
| POST | /api/v1/pricing/batch | price | up to 5000 items, vectorised, not persisted |
| GET | /api/v1/valuations | read | stored valuations; `bond_id`, `page`, `size` |
| GET | /api/v1/valuations/{valuation_id} | read | one stored valuation with cash flows and risk |
| POST | /api/v1/risk/scenarios | run_scenario | yield or curve shocks with full revaluation |
| POST | /api/v1/risk/portfolio | read | portfolio value and risk for holdings on a curve |
| GET | /api/v1/curves | read | list; `category`, `page`, `size` |
| GET | /api/v1/curves/latest | read | newest non-synthetic curve; `on_or_before` |
| GET | /api/v1/curves/compare | read | several curves on one grid; `ids` |
| GET | /api/v1/curves/{curve_id} | read | parameters, points, fit inputs and residuals |
| GET | /api/v1/curves/{curve_id}/interpolate | read | zero rate, discount factor and `extrapolated` flag at `tenor` |
| POST | /api/v1/curves/fit | fit_curve | fit NSS for `curve_date` (optional `window_days`) |
| POST | /api/v1/curves/import | import | store a curve from NSS parameters or points (JSON) |
| GET | /api/v1/market-data/providers | read | provider registry with access mode and health |
| POST | /api/v1/market-data/providers/{code}/health-check | ingest | probe a provider |
| GET | /api/v1/market-data/observations | read | filter by bond, type, category, status, provider, dates |
| GET | /api/v1/market-data/jobs | read | ingestion jobs |
| GET | /api/v1/market-data/quality | read | validation results; `job_id`, `passed`, `severity`, `check_name` |
| GET | /api/v1/market-data/freshness | read | freshness per provider and series |
| POST | /api/v1/market-data/ingest/rbi | ingest | `mode`: archive, rss or backfill; `months`; `rebuild_curves` |
| POST | /api/v1/market-data/import | import | multipart upload; layout `observations`, `curve_points` or `nss_params` |
| GET | /api/v1/analytics/validation/convention | read | engine vs RBI published yields |
| GET | /api/v1/analytics/validation/out-of-sample | read | walk-forward curve backtest |
| GET | /api/v1/analytics/elasticity | read | elasticity estimates with caveats |
| POST | /api/v1/analytics/elasticity/scenario | read | demand curve under a chosen elasticity (labelled synthetic) |
| GET | /api/v1/analytics/overview | read | dashboard overview figures |
| GET | /api/v1/system/status | read | versions, migration, table counts, cache state |
| GET | /api/v1/audit | read_audit | audit events; `action`, `page`, `size` |

## Valuation request

```json
POST /api/v1/pricing/value
{"bond_id": 1, "settlement_date": "2026-12-05", "method": "yield", "value": 6.5}
```

`method`:

- `yield`: `value` is the yield in percent.
- `price`: `value` is the clean price per 100.
- `market`: uses the newest observed cut-off price for the bond on or before settlement.
- `curve`: discounts on `curve_id`, or on the latest model curve.

Instead of `bond_id`, an inline term sheet can be sent as `bond`: `maturity_date` (required), `bond_type` (FIXED, ZERO, TBILL), `coupon_pct`, `frequency` (1, 2, 4, 12), `issue_date`, `first_coupon_date`, `day_count`, `business_day_convention`, `redemption`, `yield_frequency`. `synthetic: true` marks the input as hypothetical.

Response for the request above against the seeded database (6.48% GS 2035), cash-flow list shortened:

```json
{
  "bond_id": "6.48% GS 2035",
  "settlement_date": "2026-12-05",
  "method": "yield",
  "clean_price": "99.8557555821",
  "dirty_price": "100.9177555821",
  "accrued_interest": "1.0620000000",
  "ytm": "0.065000000000",
  "ytm_pct": 6.5,
  "yield_convention": "COMPOUNDED",
  "compounding": 2,
  "previous_coupon": "2026-10-06",
  "next_coupon": "2027-04-06",
  "accrual_days": 59,
  "days_to_maturity": 3227,
  "risk": {
    "macaulay_duration": "6.7921319168",
    "modified_duration": "6.5783359969",
    "convexity": "54.2232882254",
    "dv01": "0.0663870904"
  },
  "cashflows": [
    {"payment_date": "2027-04-06", "coupon": "3.2400000000", "principal": "0", "amount": "3.2400000000",
     "kind": "COUPON", "yield_time": 0.33611111111111114, "discount_factor": 0.9787297572323798,
     "present_value": 3.1710844134329106}
  ]
}
```

With `method` `market` or `curve`, the response also has an `input` object (`source` category, `freshness`, `stale`, source URL) and `status` is `OK` or `OK_STALE_INPUT` (input more than 10 days older than settlement). With `curve`, `risk` adds effective duration, effective convexity, curve DV01 and key-rate DV01.

## Scenario request

```json
POST /api/v1/risk/scenarios
{"bond_id": 1, "settlement_date": "2026-12-05", "basis": "curve",
 "shocks": [{"kind": "PARALLEL", "size_bp": 100}, {"kind": "STEEPENER", "size_bp": 50, "pivot_years": 5}]}
```

Shock kinds: PARALLEL, STEEPENER, FLATTENER, BUTTERFLY. With no `shocks`, the standard set is used: ±25, ±100 and ±200 bp parallel, a 50 bp bear steepener and a 50 bp flattener. Results are marked as synthetic inputs.

## Command line

`bondcore migrate | seed | serve | demo [--out DIR] | fetch-rbi --months N | poll-rbi | create-user NAME ROLE | set-password NAME [--role ROLE] [--password-stdin | --generate-to FILE] | revoke-sessions NAME | report`.
