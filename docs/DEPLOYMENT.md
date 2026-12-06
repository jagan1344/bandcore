# Deployment

Three ways to run BondCore, from smallest to largest.

## 1. One-command demo (no database server)

```bash
make run
# same as: docker build -t bondcore . && docker run --rm bondcore
```

The image is `python:3.13.5-slim-bookworm`, runs as non-root user `bondcore` (uid 10001), installs `requirements.lock` and runs `bondcore demo`. The demo ingests the bundled RBI archive into a temporary SQLite file, reproduces RBI's yields, fits curves, runs the out-of-sample test, prices one security and writes `out/demo_report.json`. To keep the report on the host:

```bash
docker run --rm -v "$PWD/out:/app/out" bondcore
```

Without Docker: `python -m bondcore.demo` (43 to 64 s on the development machine).

## 2. Full stack with Docker Compose

```bash
cp .env.example .env
# set POSTGRES_PASSWORD, BONDCORE_MIGRATOR_PASSWORD, BONDCORE_APP_PASSWORD and BONDCORE_ADMIN_API_KEY
# generate each with: python -c "import secrets; print(secrets.token_urlsafe(32))"
docker compose up --build        # or: make up
docker compose exec api bondcore set-password admin --role admin    # first dashboard account
```

On its first start with an empty volume, the db container runs `docker/postgres/initdb/10-bondcore-roles.sh`, which applies `docker/postgres/roles.sql` as the container superuser and creates `bondcore_migrator` (owner of the database and schema) and `bondcore_app` (runtime role). The api container receives only these two roles' connection URLs, never the superuser password: its entrypoint runs `bondcore migrate` as the migrator, which also grants the runtime role its table privileges, and then seeds and serves as `bondcore_app`. The init script does not run again on an existing volume; to add the roles to an existing database, run `roles.sql` by hand as described under local processes.

| Service | Image | Port (host) | Notes |
|---|---|---|---|
| db | postgres:18.1-alpine | not published | volume `pgdata`, `pg_isready` health check |
| api | built from `Dockerfile` | 127.0.0.1:8000 | waits for db health; entrypoint migrates, seeds, starts 2 uvicorn workers |
| web | built from `frontend/Dockerfile` | 127.0.0.1:3000 | Next.js standalone server; talks to `http://api:8000` |

Ports are bound to localhost only. Set `BONDCORE_SKIP_SEED=1` on the api service to skip loading the archive on start; seeding is idempotent either way. `BONDCORE_WORKERS` sets the uvicorn worker count. Stop with `docker compose down` (add `-v` to delete the database volume).

## 3. Local processes

```bash
python -m venv .venv && . .venv/Scripts/activate      # Linux/macOS: . .venv/bin/activate
pip install -r requirements.lock && pip install --no-deps -e .
cp .env.example .env                                   # role passwords, both database URLs, admin key
# once per database (bondcore, and bondcore_test for the integration tests), as the PostgreSQL superuser.
# roles.sql reads BONDCORE_MIGRATOR_PASSWORD and BONDCORE_APP_PASSWORD from the environment:
set -a; . ./.env; set +a
BONDCORE_DB_NAME=bondcore psql -h 127.0.0.1 -U postgres -d postgres -f docker/postgres/roles.sql
bondcore migrate                                       # as bondcore_migrator; applies the runtime grants
bondcore seed                                          # as bondcore_app
bondcore set-password admin --role admin               # or --generate-to .secrets/dashboard-admin.txt
bondcore serve                                         # http://127.0.0.1:8000

cd frontend && npm ci
cp .env.local.example .env.local                       # BONDCORE_API_URL
npm run build && npm start                             # or npm run dev
```

## Configuration

All settings are environment variables with the `BONDCORE_` prefix, read by `src/bondcore/config.py`.

| Variable | Default | Purpose |
|---|---|---|
| DATABASE_URL | required | SQLAlchemy URL for the runtime role (`bondcore_app`) |
| MIGRATION_DATABASE_URL | unset (falls back to DATABASE_URL) | SQLAlchemy URL for the schema owner (`bondcore_migrator`), used only by migrations |
| ADMIN_API_KEY | unset | admin key for programmatic access |
| ALLOW_ANONYMOUS_READ | false | allow read-only requests without a session or key |
| SESSION_TTL_S / SESSION_IDLE_S | 28800 / 1800 | dashboard session lifetime and idle timeout |
| LOGIN_FAILURE_WINDOW_S | 900 | window for counting failed sign-ins |
| LOGIN_MAX_FAILURES_PER_USER / LOGIN_MAX_FAILURES_PER_IP | 5 / 20 | failed sign-ins allowed per username and per client address in the window |
| CORS_ORIGINS | http://localhost:3000 | comma-separated |
| RATE_LIMIT_PER_MINUTE / RATE_LIMIT_BURST | 240 / 60 | token bucket per key or IP |
| WARM_ANALYTICS_CACHE | true | compute validation analytics in the background at start |
| LOG_LEVEL / LOG_JSON | INFO / true | structured logs to stdout |
| DATA_DIR | ./data | raw archive location |
| DAILY_POLL_ENABLED | false | poll RBI's RSS feed from the API process |
| INTRADAY_PROVIDER, INTRADAY_ENDPOINT, INTRADAY_API_KEY | unset | licensed intraday feed, if one is ever configured |

Dashboard (`frontend/.env.local`, server side only): `BONDCORE_API_URL`, and `BONDCORE_COOKIE_SECURE` (default `true`; browsers accept Secure cookies on http://localhost, so set `false` only to test over plain HTTP on another host name).

## Production notes

- Put a TLS-terminating reverse proxy in front of both services; uvicorn runs with `--proxy-headers`. The proxy should overwrite `X-Forwarded-For` with the real client address: the dashboard passes that header on to the API for the per-address sign-in limit, and a client could otherwise set it. Compose sets `FORWARDED_ALLOW_IPS="*"` on the api service because the web container's address is not fixed; the API port is published on 127.0.0.1 only.
- Keep `BONDCORE_ALLOW_ANONYMOUS_READ=false` (the default).
- Use a shared rate limiter if running more than one API instance (see `SECURITY.md`).
- Back up the PostgreSQL volume; raw documents are stored in the database as well as in `data/raw`.
- Daily updates: run `bondcore poll-rbi` from a scheduler, or set `BONDCORE_DAILY_POLL_ENABLED=true` on one instance only.

## Verification status

`docker compose config --quiet` validates the compose file (last checked 2026-12-05, with the role variables). The role script, migrations as `bondcore_migrator`, the API as `bondcore_app` and sign-in through the production standalone dashboard were verified on the host against PostgreSQL 18, not in containers. The images themselves were not built on the development machine because its Docker engine was not running (the CLI timed out). The same steps the Dockerfiles run (install from `requirements.lock`, `npm ci`, `next build`, `bondcore demo`) were run directly on the host and succeeded.
