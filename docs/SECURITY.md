# Security

## Secrets

- Secrets live only in `.env` (API) and `frontend/.env.local` (dashboard). Both are in `.gitignore`; the repository ships `.env.example` and `.env.local.example` with empty values.
- Settings hold keys and the database URL as pydantic `SecretStr`, so they print as `**********` in logs and tracebacks.
- User API keys are generated with `secrets.token_urlsafe`, shown once by `bondcore create-user`, and stored as SHA-256 hashes.
- The dashboard never sends a key from the browser. Its server route `/api/bc/[...path]` adds `BONDCORE_UI_API_KEY` on the server.
- The integration-test fixture generates a fresh random admin key per run and does not expose the database URL to test output.

A secret scan of the tracked files is part of the release checklist in `IMPLEMENTATION_LOG.md`.

## Authentication and authorisation

API keys in the `X-API-Key` header, compared with `hmac.compare_digest`. Three roles (viewer, analyst, admin) with explicit permissions; every write route declares the permission it needs. The audit log needs `read_audit` (admin only). Anonymous read access is on by default for local use and should be turned off in any shared deployment (`BONDCORE_ALLOW_ANONYMOUS_READ=false`).

## Rate limiting

A token bucket per API key, or per client IP for anonymous calls, returns 429 with `Retry-After`. The bucket lives in process memory, so with N workers the effective limit is up to N times the setting. A multi-instance deployment needs a shared store such as Redis.

## Input handling

- All request bodies are pydantic models with types, ranges and enums; batch size is capped at 5000 and portfolio holdings at 2000.
- Uploaded files are limited to 5 MB, parsed as CSV or JSON only, hashed, and validated row by row; a bad file is rejected as a whole with `invalid_file`.
- Database access is through SQLAlchemy with bound parameters; no SQL is built from strings.
- Unhandled exceptions return a generic 500 envelope with a request id; only the exception type and request id are logged, so the response never leaks internals.

## HTTP

API responses carry `X-Content-Type-Options: nosniff`, `Cache-Control: no-store` and `X-Request-ID`. The dashboard adds `X-Frame-Options: DENY` and `Referrer-Policy: same-origin`. CORS allows only the configured origins. Compose publishes ports on 127.0.0.1 only.

## Audit

Ingestion, RBI fetches, file and curve imports, curve fits and rebuilds, bond creation, scenario runs, provider health checks and user creation write `audit_events` rows with actor, action, entity, outcome and client IP. Valuations are not audit events; each one is stored with its inputs in `valuation_requests` and `valuation_results`.

## External access

- RBI is the only site BondCore contacts. Requests are spaced at least 2 s apart and identify the client in the User-Agent.
- No CCIL or FBIL retrieval is automated, and no authentication or paywall is bypassed (see `MARKET_DATA_SOURCES.md`).
- Nothing in this repository has been pushed to a remote or deployed publicly.

## Dependencies

Python packages are pinned in `requirements.lock`; npm packages are pinned exactly in `package.json` with `package-lock.json`. On 2026-12-03, `pip-audit` found no known vulnerabilities and `npm audit --omit=dev` found none.

## Open findings (final audit, 2026-12-03)

- Database role: the API connects as the schema owner, which is a PostgreSQL superuser in the local cluster and in compose (`POSTGRES_USER`). Use one role to run migrations and a separate runtime role limited to SELECT, INSERT, UPDATE and DELETE on the BondCore tables and USAGE on their sequences.
- Dashboard access: the dashboard has no login of its own and every visitor acts with the server-side analyst key. Keep port 3000 on localhost or put authentication in front of it.

## Containers

The API image runs as a non-root user (uid 10001) on a pinned slim base. The PostgreSQL container is not reachable from the host network.
