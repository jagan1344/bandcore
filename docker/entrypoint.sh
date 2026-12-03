#!/bin/sh
# Container start: apply migrations, load the archived RBI sample data (idempotent: a second
# start inserts nothing), then serve the API. Set BONDCORE_SKIP_SEED=1 to skip seeding.
set -e
bondcore migrate
if [ "${BONDCORE_SKIP_SEED:-0}" != "1" ]; then
  bondcore seed
fi
exec uvicorn bondcore.api.app:app --host 0.0.0.0 --port 8000 --workers "${BONDCORE_WORKERS:-2}" --proxy-headers
