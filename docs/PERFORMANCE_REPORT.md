# Performance report

Every number here comes from a file in `benchmarks/results/` or from a run logged in `IMPLEMENTATION_LOG.md`. Nothing is estimated.

## Environment

| Item | Value |
|---|---|
| CPU | AMD64 Family 25 Model 80 (AMD Ryzen), 6 physical / 12 logical cores |
| RAM | 7.3 GB visible to the OS |
| OS | Windows 11, build 10.0.26340 |
| Python | CPython 3.13.5 |
| Libraries | NumPy 2.5.5, SciPy 1.18.1, FastAPI 0.165.0, SQLAlchemy 2.1.9, Locust 2.48.0 |
| Database | PostgreSQL 18, local, same machine |
| Date | 2026-12-03 |

This is a laptop with other processes running. Repeated API runs differed by about 20%, so treat single-run figures as indicative.

## Engine (`benchmarks/bench_engine.py`)

3000 iterations per case after warm-up, `time.perf_counter_ns`, one thread. File: `engine_20261203T162632.json`.

| Operation | p50 µs | p95 µs | p99 µs |
|---|---|---|---|
| build cash flows, 10y G-Sec | 224.5 | 462 | 629 |
| price from yield, 10y | 283 | 526 | 688 |
| price from yield, 40y | 1021 | 1652 | 2041 |
| yield from price, 10y | 349 | 588 | 827 |
| yield from price, 40y | 1283 | 2083 | 2522 |
| T-Bill yield from price | 24.8 | 47.6 | 72.8 |
| price on curve, 10y | 399 | 723 | 917 |
| key-rate DV01 (7 tenors) | 332 | 602 | 709 |

Batch path (`batch.py`), after cash flows are packed into arrays:

| Bonds | Prices/s | Yields/s | Pack time s |
|---|---|---|---|
| 1,000 | 447k | 126k | 0.47 |
| 10,000 | 486k | 76k | 5.9 |
| 100,000 | 328k | 71k | 76.7 |

These are the faster of the two engine runs in `benchmarks/results/`. The other run on the same machine measured p50 640 µs (p99 1305 µs) for a 10-year price from yield, and a rerun on an idle machine on 2026-12-06 measured 363 µs (p99 974 µs) and 408k prices/s for a batch of 10,000. Expect single-bond figures anywhere in that range on this laptop.

Largest round-trip yield error across the batch: 1.9e-15. Peak traced memory for 10,000 bonds: 289 MB. NSS fit to 30 observations: median 178 ms over 10 runs, maximum 1.41 s.

Where the time goes: scalar pricing is dominated by exact `Fraction` and `Decimal` arithmetic in schedule and cash-flow construction, which is also why packing dominates the batch path. That cost is deliberate: it is what makes accrued interest and clean price exact. Pricing itself, once flows exist, is cheap.

## API (`benchmarks/run_api_bench.sh`, Locust)

The script starts a separate uvicorn instance on port 8001 with the rate limit raised and cache warm-up off, creates a temporary analyst key, and runs Locust headless for 30 s at 1, 10 and 50 users. Each user waits 0 to 50 ms between requests. Task weights: value from yield 5 (persisted), YTM 3, list bonds 2, latest curve 1, batch of 100 bonds 1.

| Workers | Users | Req/s | p50 ms | p95 ms | p99 ms | Failures |
|---|---|---|---|---|---|---|
| 1 | 1 | 19.6 | 12 | 59 | 110 | 0 |
| 1 | 10 | 67.0 | 110 | 250 | 320 | 0 |
| 1 | 50 | 55.3 | 830 | 1300 | 1400 | 0 |
| 4 | 1 | 20.2 | 13 | 60 | 120 | 0 |
| 4 | 10 | 103.9 | 36 | 210 | 370 | 0 |
| 4 | 50 | 115.1 | 330 | 890 | 2200 | 0 |

Files: `api_20261203T163057_w1_u*_stats.csv` and `api_20261203T163237_w4_u*_stats.csv`.

Per endpoint at 1 worker, 1 user, p50: `GET /bonds` 17 ms, `GET /curves/latest` 7 ms, batch of 100 63 ms, `POST /pricing/value` 13 ms, `POST /pricing/ytm` 7 ms.

One worker saturates around 60 to 70 req/s; past that, more users only add queueing. Four workers give 1.7 times the throughput at 50 users, not 4 times, because they share six physical cores with Locust and PostgreSQL on the same machine. Each `/pricing/value` call writes about 20 rows (request, result, cash flows, risk), which is the main per-request cost.

## Pipeline (`benchmarks/bench_pipeline.py`)

Against a separate `bondcore_test` database rebuilt from empty. File: `pipeline_20261203T163505.json`.

| Step | Time | Rate |
|---|---|---|
| migrate from empty | 0.78 s | |
| ingest 200 documents (2250 observations) | 7.69 s | 26 docs/s, 293 obs/s |
| fit 47 curves | 9.86 s | 0.21 s/curve |
| re-ingest same archive (2250 duplicates, 0 inserted) | 5.85 s | |

Read queries, p50 over 50 runs: latest observation for 50 bonds 4.79 ms; newest 100 observations 3.47 ms; 28-day fit inputs 1.70 ms; latest curve with points 1.38 ms.

## Analytics

The walk-forward out-of-sample backtest (47 refits) took 85 s before the NSS residuals were vectorised and about 20 s after; results moved by about 0.01 bp. The API computes it once in a background thread at start-up and caches it until the data changes.

## End-to-end demo

`python -m bondcore.demo` on the same machine: 28.5 s on 2026-12-03; 43 s on 2026-12-06 after the identifier work, 48 s from a clean copy with a fresh virtual environment, and 64 s with output redirected to a file while other work was running. The limit is 3 minutes. The demo test asserts it finishes in under 180 s.

## Reproducing

```bash
python benchmarks/bench_engine.py
BONDCORE_BENCH_DATABASE_URL=postgresql+psycopg://USER:PASSWORD@HOST/bondcore_bench python benchmarks/bench_pipeline.py
bash benchmarks/run_api_bench.sh 1 30s
bash benchmarks/run_api_bench.sh 4 30s
```
