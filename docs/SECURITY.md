# Security

## Secrets

- Secrets live only in `.env` (API) and `frontend/.env.local` (dashboard). Both are in `.gitignore`; the repository ships `.env.example` and `.env.local.example` with empty values.
- Settings hold keys and the database URL as pydantic `SecretStr`, so they print as `**********` in logs and tracebacks.
- User API keys are generated with `secrets.token_urlsafe`, shown once by `bondcore create-user`, and stored as SHA-256 hashes.
- Dashboard passwords are stored as scrypt hashes. `bondcore set-password --generate-to FILE` writes a generated password to a file instead of the terminal; locally these files live in `.secrets/`, which is gitignored.
- Session tokens are stored as SHA-256 hashes. The browser holds the token only in an HttpOnly cookie; page scripts never see it.
- There is no shared dashboard key any more (`BONDCORE_UI_API_KEY` was removed on 2026-12-05).
- The API's environment holds only the two role connection URLs. The PostgreSQL superuser password is used only to create the roles; compose passes it to the database container alone.
- The integration-test fixture generates fresh random keys and passwords per run and does not expose the database URL or passwords to test output.

A secret scan of the tracked files is part of the release checklist in `IMPLEMENTATION_LOG.md`.

## Authentication and authorisation

Dashboard users sign in with a username and password. `POST /api/v1/auth/login` verifies the scrypt hash (N=2^17, r=8, p=1; an unknown user costs the same work) and returns a random 256-bit session token. Sessions end 8 hours after sign-in, after 30 minutes without a request, on sign-out, when the password changes, when the account is disabled, or with `bondcore revoke-sessions`. Every sign-in failure gets the same 401 message.

The dashboard's Next.js server keeps the token in `__Host-bc_session` (HttpOnly, Secure, SameSite=Strict, Path=/). State-changing requests through the dashboard need an `Origin` equal to the dashboard's host and an `X-CSRF-Token` header equal to a SHA-256 value derived from the session token, which the page reads from the `__Host-bc_csrf` cookie. `src/proxy.ts` redirects requests without a session cookie to `/login`; the API checks the token itself on every request, so the guard is a convenience and not the security boundary. Browsers accept Secure cookies on http://localhost; another host name needs HTTPS (or `BONDCORE_COOKIE_SECURE=false` for testing only).

Programmatic clients use `X-API-Key`, compared with `hmac.compare_digest`. Three roles (viewer, analyst, admin) with explicit permissions; every write route declares the permission it needs and sessions get the same checks. The audit log needs `read_audit` (admin only). Anonymous access is off by default; `BONDCORE_ALLOW_ANONYMOUS_READ=true` re-enables read-only access.

## Sign-in throttling

Failed sign-ins are recorded in `audit_events` and counted from there, so the limits hold across workers and restarts. Five failures for one username in 15 minutes (counted since its last successful sign-in) block that username; 20 failures from one client address block that address. Both return 429 with `Retry-After`. The per-username limit means a third party can lock an account for up to 15 minutes by guessing wrong five times.

The client address comes from uvicorn, which applies `X-Forwarded-For` only from trusted proxies (127.0.0.1 by default; `FORWARDED_ALLOW_IPS="*"` in compose). The dashboard passes the browser's `X-Forwarded-For` on, and Next.js keeps a value the client supplied, so a client talking to the dashboard directly can change the address the per-address limit sees. A shared deployment should put a reverse proxy in front that overwrites the header.

## Rate limiting

A token bucket per session token or API key, or per client IP otherwise, returns 429 with `Retry-After`. The bucket lives in process memory, so with N workers the effective limit is up to N times the setting. A multi-instance deployment needs a shared store such as Redis.

## Database privileges

The application connects to PostgreSQL as `bondcore_app`: not a superuser, no CREATEROLE or CREATEDB, member of no role, owner of nothing. It has SELECT, INSERT and UPDATE on the data tables, SELECT and INSERT only on `audit_events` (it cannot rewrite or delete the audit trail), SELECT on `alembic_version`, and DELETE only on `user_sessions`. It cannot create objects or temporary tables, truncate, read server files or run programs. Migrations run as `bondcore_migrator`, which owns the schema and is also not a superuser. `docker/postgres/roles.sql` creates both roles; `src/bondcore/db/privileges.py` resets the runtime grants after every migration. `/api/health/ready` reports whether the connected role is least-privilege, and the API logs a warning at start-up if it is not. `tests/integration/test_db_privileges.py` checks all of this against a real database.

## Input handling

- All request bodies are pydantic models with types, ranges and enums; batch size is capped at 5000 and portfolio holdings at 2000.
- Uploaded files are limited to 5 MB, parsed as CSV or JSON only, hashed, and validated row by row; a bad file is rejected as a whole with `invalid_file`.
- Database access is through SQLAlchemy with bound parameters; no SQL is built from strings.
- Unhandled exceptions return a generic 500 envelope with a request id; only the exception type and request id are logged, so the response never leaks internals.

## HTTP

API responses carry `X-Content-Type-Options: nosniff`, `Cache-Control: no-store` and `X-Request-ID`. The dashboard adds `X-Frame-Options: DENY` and `Referrer-Policy: same-origin`. CORS allows only the configured origins. Compose publishes ports on 127.0.0.1 only.

## Audit

Ingestion, RBI fetches, file and curve imports, curve fits and rebuilds, bond creation, scenario runs, provider health checks, user creation, password changes, session revocation, sign-ins (`auth.login`), failed sign-ins (`auth.login_failed`, with the attempted name and reason but never the password) and sign-outs write `audit_events` rows with actor, action, entity, outcome and client IP. Valuations are not audit events; each one is stored with its inputs in `valuation_requests` and `valuation_results`.

## External access

- RBI is the only site BondCore contacts. Requests are spaced at least 2 s apart and identify the client in the User-Agent.
- No CCIL or FBIL retrieval is automated, and no authentication or paywall is bypassed (see `MARKET_DATA_SOURCES.md`).
- Nothing in this repository has been pushed to a remote or deployed publicly.

## Dependencies

Python packages are pinned in `requirements.lock`; npm packages are pinned exactly in `package.json` with `package-lock.json`. On 2026-12-03, `pip-audit` found no known vulnerabilities and `npm audit --omit=dev` found none.

## Open findings (2026-12-05)

The two findings open after the 2026-12-03 audit (superuser database role, dashboard without login) are fixed; see `FINAL_AUDIT_REPORT.md`, section 11. Remaining:

- The per-address sign-in limit can be evaded by setting `X-Forwarded-For` unless a reverse proxy overwrites it.
- Five wrong passwords lock a username for up to 15 minutes, including for its owner.
- No password change, reset or multi-factor authentication in the dashboard; accounts are managed with the CLI.
- The general request rate limiter is per process.
- None of this has been run inside Docker.

## Containers

The API image runs as a non-root user (uid 10001) on a pinned slim base. The PostgreSQL container is not reachable from the host network.
