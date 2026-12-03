"""Engine micro-benchmarks (no database, no network).

Measures single-call latency (p50/p95/p99) for the main engine operations and vectorised
batch throughput. Instruments are generated deterministically (seeded) term sheets with
Indian G-Sec / T-Bill conventions: they are benchmark inputs, not market data.

    python benchmarks/bench_engine.py [--quick]

Writes benchmarks/results/engine_<timestamp>.json and prints a summary.
"""

from __future__ import annotations

import argparse
import gc
import json
import platform
import random
import statistics
import time
import tracemalloc
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import numpy as np

from bondcore import __version__
from bondcore.engine.batch import batch_dirty_prices, batch_yields, pack
from bondcore.engine.cashflows import build_cashflows
from bondcore.engine.curves import FitObservation, NSSCurve, fit_nss, key_rate_dv01, price_on_curve
from bondcore.engine.instruments import indian_gsec, indian_tbill
from bondcore.engine.pricing import price_from_yield, yield_from_price

OUT = Path(__file__).resolve().parent / "results"
SETTLE = date(2026, 12, 4)


def environment() -> dict:
    import psutil
    import scipy

    return {
        "python": platform.python_version(), "implementation": platform.python_implementation(),
        "os": f"{platform.system()} {platform.release()} ({platform.version()})", "machine": platform.machine(),
        "processor": platform.processor(), "logical_cpus": psutil.cpu_count(logical=True),
        "physical_cpus": psutil.cpu_count(logical=False), "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
        "numpy": np.__version__, "scipy": scipy.__version__, "engine_version": __version__,
    }


def make_bonds(n: int, seed: int = 7):
    rng = random.Random(seed)
    out = []
    for i in range(n):
        if rng.random() < 0.2:
            out.append(indian_tbill(f"TB{i}", SETTLE + timedelta(days=rng.choice([91, 182, 364]) - rng.randint(0, 80))))
        else:
            mat = SETTLE + timedelta(days=rng.randint(200, 365 * 40))
            out.append(indian_gsec(f"GS{i}", Decimal(rng.randint(550, 780)) / 100, mat))
    return out


def timeit(fn, n: int, warmup: int = 20) -> dict:
    for _ in range(warmup):
        fn()
    gc.disable()
    samples = []
    try:
        for _ in range(n):
            t0 = time.perf_counter_ns()
            fn()
            samples.append((time.perf_counter_ns() - t0) / 1000.0)
    finally:
        gc.enable()
    a = np.array(samples)
    return {"n": n, "mean_us": float(a.mean()), "p50_us": float(np.percentile(a, 50)), "p95_us": float(np.percentile(a, 95)),
            "p99_us": float(np.percentile(a, 99)), "max_us": float(a.max()), "ops_per_s": float(1e6 / a.mean())}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="fewer iterations (smoke run)")
    args = ap.parse_args(argv)
    n = 300 if args.quick else 3000
    res: dict = {"timestamp": datetime.now(timezone.utc).isoformat(), "environment": environment(), "iterations": n, "single": {}}

    gs10 = indian_gsec("7.10% GS 2034 (bench)", Decimal("7.10"), date(2036, 4, 8))
    gs40 = indian_gsec("7.25% GS 2066 (bench)", Decimal("7.25"), date(2066, 6, 12))
    tb = indian_tbill("TB 182d (bench)", SETTLE + timedelta(days=182))
    curve = NSSCurve(0.0779, -0.0416, 0.0546, -0.0532, 0.25, 0.685)
    cfs10 = build_cashflows(gs10, SETTLE)

    s = res["single"]
    s["cashflows_10y"] = timeit(lambda: build_cashflows(gs10, SETTLE), n)
    s["price_from_yield_10y"] = timeit(lambda: price_from_yield(gs10, SETTLE, Decimal("0.0712")), n)
    s["price_from_yield_40y"] = timeit(lambda: price_from_yield(gs40, SETTLE, Decimal("0.0735")), n)
    s["yield_from_price_10y"] = timeit(lambda: yield_from_price(gs10, SETTLE, Decimal("99.25")), n)
    s["yield_from_price_40y"] = timeit(lambda: yield_from_price(gs40, SETTLE, Decimal("96.40")), n)
    s["tbill_yield_from_price"] = timeit(lambda: yield_from_price(tb, SETTLE, Decimal("96.85")), n)
    s["price_on_curve_10y"] = timeit(lambda: price_on_curve(gs10, SETTLE, curve), max(n // 3, 100))
    s["key_rate_dv01_10y"] = timeit(lambda: key_rate_dv01(cfs10, curve), max(n // 10, 50))

    # batch throughput (vectorised)
    batch = {}
    for size in ([1_000, 10_000] if args.quick else [1_000, 10_000, 100_000]):
        bonds = make_bonds(size)
        t0 = time.perf_counter()
        pb = pack(bonds, [SETTLE] * size)
        t_pack = time.perf_counter() - t0
        ys = np.full(size, 0.071)
        t0 = time.perf_counter()
        dirty = batch_dirty_prices(pb, ys)
        t_price = time.perf_counter() - t0
        clean = dirty - pb.accrued
        t0 = time.perf_counter()
        ys2 = batch_yields(pb, clean)
        t_yield = time.perf_counter() - t0
        batch[str(size)] = {
            "pack_s": t_pack, "price_s": t_price, "yield_s": t_yield,
            "prices_per_s": size / t_price, "yields_per_s": size / t_yield,
            "max_round_trip_yield_error": float(np.nanmax(np.abs(ys2 - ys))),
            "end_to_end_per_s": size / (t_pack + t_price + t_yield),
        }
    res["batch"] = batch

    # curve fit (30 observations, typical of the 28-day auction window)
    rng = random.Random(3)
    obs = []
    for b in make_bonds(30, seed=11):
        p = price_on_curve(b, SETTLE, curve)
        obs.append(FitObservation(b, SETTLE, float(p.clean_price) + rng.uniform(-0.05, 0.05), 1.0, b.identifier))
    fit_t = []
    for _ in range(3 if args.quick else 10):
        t0 = time.perf_counter()
        fit_nss(obs)
        fit_t.append(time.perf_counter() - t0)
    res["nss_fit_30_obs"] = {"runs": len(fit_t), "median_s": statistics.median(fit_t), "max_s": max(fit_t)}

    # memory: peak Python allocations while pricing 10k bonds in batch
    tracemalloc.start()
    pb = pack(make_bonds(10_000), [SETTLE] * 10_000)
    batch_yields(pb, batch_dirty_prices(pb, np.full(10_000, 0.07)) - pb.accrued)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    res["memory"] = {"peak_traced_mb_batch_10k": peak / 2**20}

    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"engine_{datetime.now().strftime('%Y%m%dT%H%M%S')}.json"
    path.write_text(json.dumps(res, indent=2))
    print(f"environment: {res['environment']['processor']} · {res['environment']['logical_cpus']} logical CPUs · Python {res['environment']['python']}")
    print(f"{'operation':28s} {'p50 µs':>9s} {'p95 µs':>9s} {'p99 µs':>9s} {'ops/s':>10s}")
    for k, v in s.items():
        print(f"{k:28s} {v['p50_us']:9.1f} {v['p95_us']:9.1f} {v['p99_us']:9.1f} {v['ops_per_s']:10.0f}")
    for k, v in batch.items():
        print(f"batch {k:>7s}: {v['prices_per_s']:,.0f} prices/s · {v['yields_per_s']:,.0f} yields/s · max round-trip err {v['max_round_trip_yield_error']:.1e}")
    print(f"NSS fit (30 obs): median {res['nss_fit_30_obs']['median_s']*1000:.0f} ms")
    print(f"peak traced memory (10k batch): {res['memory']['peak_traced_mb_batch_10k']:.1f} MB")
    print(f"written: {path.relative_to(Path.cwd()) if path.is_relative_to(Path.cwd()) else path}")


if __name__ == "__main__":
    main()
