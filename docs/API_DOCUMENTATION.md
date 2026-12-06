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
| admin | analyst permissions plus ingest, manage_users, read_audit, verify_identifier |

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
| GET | /api/v1/bonds/{bond_id} | read | term sheet and latest observations; `identity_status`, `tenor_days`, and `isin_source` (claim, source page and date, reviewer) when the ISIN is verified |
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
| POST | /api/v1/market-data/import | import | multipart upload; layout `observations`, `curve_points` or `nss_params` (see "File import") |
| GET | /api/v1/analytics/validation/convention | read | engine vs RBI published yields |
| GET | /api/v1/analytics/validation/out-of-sample | read | walk-forward curve backtest |
| GET | /api/v1/analytics/elasticity | read | elasticity estimates with caveats |
| POST | /api/v1/analytics/elasticity/scenario | read | demand curve under a chosen elasticity (labelled synthetic) |
| GET | /api/v1/analytics/overview | read | dashboard overview figures |
| GET | /api/v1/system/status | read | versions, migration, table counts, cache state |
| GET | /api/v1/audit | read_audit | audit events; `action`, `page`, `size` |
| GET | /api/v1/identifiers/summary | read | the `identifiers check` report |
| GET | /api/v1/identifiers/claims | read | ISIN claims with the source-versus-bond comparison; `status`, `scheme` |
| GET | /api/v1/identifiers/claims/{claim_id} | read | one claim |
| POST | /api/v1/identifiers/claims/verify | verify_identifier | `{claim_ids, note, fill_issue_date=true}`: verify up to 200 CANDIDATE claims, all or none |
| POST | /api/v1/identifiers/claims/{claim_id}/reject | verify_identifier | `{note}`: reject a CANDIDATE or CONFLICT claim |
| POST | /api/v1/identifiers/claims/{claim_id}/supersede | verify_identifier | `{replacement_claim_id, note, fill_issue_date=false}`: replace a VERIFIED claim |
| GET | /api/v1/identifiers/reviews | read | review queue; `state` (default OPEN) |
| POST | /api/v1/identifiers/reviews/{review_id}/defer | verify_identifier | `{note}`: set a review aside |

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

## File import

`POST /api/v1/market-data/import`, multipart form:

| Field | Values |
|---|---|
| `file` | `.csv` (UTF-8) or `.xlsx`, at most 5 MB (413 above) |
| `layout` | `observations`, `curve_points`, `nss_params` |
| `provider_code` | `CCIL`, `FBIL`, `MANUAL` |
| `data_category` | `HISTORICAL_OBSERVED`, `BENCHMARK`, `DAILY_CURVE`, `SYNTHETIC` (FBIL and CCIL: not `HISTORICAL_OBSERVED`) |
| `rates_in_percent` | `true` (default) or `false` |
| `compounding` | 0 (continuous), 1, 2, 4, 12; curve layouts |
| `source_reference` | 5 to 500 characters: where the file came from |
| `date_format` | `auto` (default), `YYYY-MM-DD`, `DD-MM-YYYY`, `DD/MM/YYYY`, `DD-Mon-YYYY` |
| `currency` | optional ISO code for price rows, for example `INR` |

The validation rules, row accounting and storage stages are described in `MARKET_DATA_SOURCES.md` under "Manual file import".

Response 200 (also when rows were rejected; the job status says so). Shortened; the counts are those of the 20-row accounting test file in `tests/integration/test_import_route.py`, ids vary:

```json
{
  "job": {"id": 12, "status": "PARTIAL", "parsed": 20, "inserted": 11, "duplicates": 2, "rejected": 4,
          "parameters": {"sha256": "...", "date_format": "auto", "thresholds": {"...": "..."},
                         "summary": {"data_rows": 20, "blank_lines": 2, "rejected": 4, "conflict": 3,
                                     "duplicate_in_file": 1, "duplicate_stored": 1, "inserted_valid": 7,
                                     "inserted_warning": 4, "inserted_unmatched": 3, "inserted_other_warning": 1,
                                     "issues": {"error": "...", "warning": "...", "info": "..."}},
                         "conflicts": [{"key": "...", "kind": "stored", "stored": {"observation_id": "...", "original_value": "99.6"},
                                        "rows": [{"row": 18, "sheet": null, "cells": {"value": "99.75"}, "normalized_value": "99.750000000000"}]}]}},
  "errors": ["row 19: value: not a finite number: 'NaN'"],
  "issues": [{"row": 19, "column": "value", "code": "not_finite", "tier": "R", "severity": "ERROR", "message": "value: not a finite number: 'NaN'", "original_text": "NaN"}],
  "curves": []
}
```

Job status: FAILED when nothing was stored and at least one row was rejected or conflicting, PARTIAL when some rows were stored and others not, SUCCEEDED otherwise (including an upload where every row was already stored).

Errors use the usual envelope:

| Status | Code | When |
|---|---|---|
| 422 | `invalid_file`, `empty_file`, `missing_columns`, `duplicate_columns`, `blank_header`, `category_not_allowed_for_provider`, `invalid_currency` | the whole file is refused; nothing is written except one `market_data.import_rejected` audit event |
| 422 | `import_failed` | a database error or an accounting error inside the import; `details.job_id` is the FAILED job, no rows were stored |
| 500 | `import_failed`, `storage_error` | the job could not be started or the file could not be kept; nothing was stored |
| 507 | `storage_error` | no disk space for the uploaded file |
| 503 | `import_failed_retry` | the commit failed; nothing was stored; retry |

## Command line

`bondcore migrate | seed | serve | demo [--out DIR] | fetch-rbi --months N | poll-rbi | create-user NAME ROLE | set-password NAME [--role ROLE] [--password-stdin | --generate-to FILE] | revoke-sessions NAME | report | raw-files check [--remove-unreferenced] | identifiers check | identifiers refresh-status | identifiers build-history | identifiers import-rbi-outstanding FILE [--dry-run] | identifiers claims [--status S] | identifiers verify --reviewer ADMIN --note TEXT (--claim ID ... | --all-high-candidates) [--no-issue-date] | identifiers reject --reviewer ADMIN --note TEXT --claim ID`.

`bondcore raw-files check` lists stale upload staging files (older than one hour), stored uploads under `data/raw/manual/` that no `raw_documents` row references, and `raw_documents` rows whose file is missing. It changes nothing and exits 1 when it finds something. `--remove-unreferenced` deletes the stale staging files and the unreferenced uploads; a file referenced by any row is never deleted.

`bondcore identifiers refresh-status` marks T-Bill rows that hold auctions of more than one tenor `COMPOSITE` (they stand for several real securities, each with its own ISIN, and can never be given one) and records the tenor of the other bills in `bonds.tenor_days`. It only moves rows between `UNVERIFIED` and `COMPOSITE`, never writes an ISIN, and is safe to repeat. Run it after `migrate` and after each RBI ingestion.

`bondcore identifiers build-history` records one row in `security_issuance_events` per security and auction, from the RBI observations and stored notices: auction and settlement dates, notified amount, the GoI notification reference, and `issue_kind` as RBI worded it (NEW when RBI printed "New ...", REISSUE when the security was printed with its coupon and the notice announces a sale "(re-issue)" or "(issue / re-issue)", UNKNOWN for T-Bills or without a notice). It also stores every name RBI printed for each dated security as an `RBI_NAME` claim. It never changes a bond or an existing event; a stored event that disagrees with the data is reported and the command exits 1. Safe to repeat; run it after each RBI ingestion.

`bondcore identifiers import-rbi-outstanding FILE` takes a copy of RBI's "List of Government of India Securities outstanding" page (https://www.rbi.org.in/scripts/bs_viewcontent.aspx?Id=1956) that the operator saved. BondCore does not fetch it. The file is stored under `data/raw/reference/rbi/{sha256}.html.gz` and registered in `raw_documents`. The parser checks the heading, the six column names and every row, and stops on anything unexpected. Each dated fixed-coupon bond is matched on coupon, maturity date and green-bond flag, then checked against its issue date, its auction history (no auction before the source's issue date; the source's issue date equals the settlement of RBI's "New ..." auction), the ISIN check digit, and existing assignments. A clean match is written to `security_identifiers` as CANDIDATE, HIGH; anything else becomes CONFLICT or REJECTED with an `identifier_reviews` row. A bond missing from the list is only reported. T-Bills are never matched from this source. It never writes `bonds.isin`; that happens only when a person verifies a claim. `--dry-run` prints every decision and stores nothing. Re-importing the same file writes nothing new. Exit code 1 unless every dated bond matched cleanly.

Verifying a claim is the only way an ISIN reaches a bond. A reviewer with `verify_identifier` (admin) uses the Identifier Review page of the dashboard, the routes above, or `bondcore identifiers verify`, and must give a note of at least 5 characters. In one transaction, with the claims, their bonds and every claim for the same ISIN locked, BondCore checks that the claim is still CANDIDATE, the bond is not COMPOSITE, the ISIN passes its check digit, coupon, maturity, green flag and issue date equal the bond's, and no other bond or verified claim holds the ISIN or the bond. Then it sets the claim VERIFIED with reviewer, time and note, copies the ISIN to `bonds.isin`, sets `identity_status` to VERIFIED, fills `issue_date` from the source if the bond has none (unless `fill_issue_date` is false; an existing issue date is never changed), closes the claim's open reviews, and writes an `identifier.verify` audit event with the before and after values. A batch is all or nothing: if any claim fails a check, nothing changes and the response (HTTP 409, CLI exit 1) lists the problems per claim. A verified ISIN is never rejected; it is superseded by another claim, which clears the old bond's ISIN and verifies the new claim in the same transaction (`identifier.supersede`). `--reviewer` on the CLI must name an active admin account and is recorded as the reviewer; `--all-high-candidates` takes one claim per bond and ISIN, the newest source. When several documents give the same ISIN for a bond, the other claims stay CANDIDATE as further evidence and the page marks them as already verified.

`bondcore identifiers check` is read-only and exits 1 when `bonds.isin` holds a value without a matching verified claim in `security_identifiers`, a verified claim is not copied to its bond, one ISIN is claimed for several bonds, a verified ISIN fails its check digit, a synthetic test ISIN (prefix `IN999`) is present, or a T-Bill row's classification disagrees with its observations. The identifier mapping design is in `investigations/security-identifier-mapping/`.
