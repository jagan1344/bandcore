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

Without Docker: `python -m bondcore.demo` (28.5 s on the development machine).

## 2. Full stack with Docker Compose

```bash
cp .env.example .env
# set POSTGRES_PASSWORD, BONDCORE_ADMIN_API_KEY and BONDCORE_UI_API_KEY
# generate each with: python -c "import secrets; print(secrets.token_urlsafe(32))"
docker compose up --build        # or: make up
```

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
cp .env.example .env                                   # BONDCORE_DATABASE_URL and keys
bondcore migrate
bondcore seed
bondcore serve                                         # http://127.0.0.1:8000

cd frontend && npm ci
cp .env.local.example .env.local                       # BONDCORE_API_URL, BONDCORE_UI_API_KEY
npm run build && npm start                             # or npm run dev
```

## Configuration

All settings are environment variables with the `BONDCORE_` prefix, read by `src/bondcore/config.py`.

| Variable | Default | Purpose |
|---|---|---|
| DATABASE_URL | required | SQLAlchemy URL |
| ADMIN_API_KEY | unset | admin key |
| UI_API_KEY | unset | dashboard proxy key (analyst) |
| ALLOW_ANONYMOUS_READ | true | allow read-only requests without a key |
| CORS_ORIGINS | http://localhost:3000 | comma-separated |
| RATE_LIMIT_PER_MINUTE / RATE_LIMIT_BURST | 240 / 60 | token bucket per key or IP |
| WARM_ANALYTICS_CACHE | true | compute validation analytics in the background at start |
| LOG_LEVEL / LOG_JSON | INFO / true | structured logs to stdout |
| DATA_DIR | ./data | raw archive location |
| DAILY_POLL_ENABLED | false | poll RBI's RSS feed from the API process |
| INTRADAY_PROVIDER, INTRADAY_ENDPOINT, INTRADAY_API_KEY | unset | licensed intraday feed, if one is ever configured |

## Production notes

- Put a TLS-terminating reverse proxy in front of both services; uvicorn runs with `--proxy-headers`.
- Set `BONDCORE_ALLOW_ANONYMOUS_READ=false`.
- Use a shared rate limiter if running more than one API instance (see `SECURITY.md`).
- Back up the PostgreSQL volume; raw documents are stored in the database as well as in `data/raw`.
- Daily updates: run `bondcore poll-rbi` from a scheduler, or set `BONDCORE_DAILY_POLL_ENABLED=true` on one instance only.

## Verification status

`docker compose config --quiet` validates the compose file. The images themselves were not built on the development machine because its Docker engine was not running (the CLI timed out). The same steps the Dockerfiles run (install from `requirements.lock`, `npm ci`, `next build`, `bondcore demo`) were run directly on the host and succeeded.
