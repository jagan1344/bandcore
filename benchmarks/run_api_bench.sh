#!/usr/bin/env bash
# Reproducible API load test. Requires a seeded database (bondcore seed) and .env.
# Starts a dedicated API instance on port 8001 (rate limit raised), creates a temporary
# analyst key for the run (never printed), runs Locust at several concurrency levels,
# writes CSV results to benchmarks/results/ and stops the instance.
#
#   bash benchmarks/run_api_bench.sh [workers] [duration]
set -euo pipefail
cd "$(dirname "$0")/.."
WORKERS="${1:-1}"
DURATION="${2:-30s}"
PY=".venv/Scripts/python"; [ -x "$PY" ] || PY=".venv/bin/python"
set -a; . ./.env; set +a
# valuations are persisted: point the run at a separate (seeded) database if given
export BONDCORE_DATABASE_URL="${BONDCORE_BENCH_DATABASE_URL:-$BONDCORE_DATABASE_URL}"
export PYTHONIOENCODING=utf-8 BONDCORE_RATE_LIMIT_PER_MINUTE=1000000 BONDCORE_RATE_LIMIT_BURST=1000000 BONDCORE_LOG_LEVEL=WARNING BONDCORE_WARM_ANALYTICS_CACHE=false
mkdir -p benchmarks/results logs
BONDCORE_BENCH_API_KEY="$("$PY" -m bondcore.cli create-user "bench-$(date +%s)" analyst | tail -1)"
export BONDCORE_BENCH_API_KEY
"$PY" -m uvicorn bondcore.api.app:app --host 127.0.0.1 --port 8001 --workers "$WORKERS" --log-level warning > logs/bench_api.log 2>&1 &
API_PID=$!
trap 'kill $API_PID 2>/dev/null || true' EXIT
for _ in $(seq 1 60); do curl -sf http://127.0.0.1:8001/api/health >/dev/null && break; sleep 1; done
STAMP="$(date +%Y%m%dT%H%M%S)"
for USERS in 1 10 50; do
  "$PY" -m locust -f benchmarks/locustfile.py --headless -u "$USERS" -r "$USERS" -t "$DURATION" \
    --host http://127.0.0.1:8001 --csv "benchmarks/results/api_${STAMP}_w${WORKERS}_u${USERS}" --only-summary 2>&1 \
    | grep -E "Aggregated|Name|POST|GET" | grep -v setup || true
done
echo "results: benchmarks/results/api_${STAMP}_w${WORKERS}_u*_stats.csv"
