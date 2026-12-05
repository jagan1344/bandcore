"""Pipeline benchmarks against a *separate* database (default: bondcore_test).

Rebuilds the schema from scratch, then times: RBI archive ingestion (parse, validate,
persist), model-curve rebuild, re-ingestion (idempotency path) and typical read queries.

    BONDCORE_BENCH_DATABASE_URL=... python benchmarks/bench_pipeline.py

The database named by BONDCORE_BENCH_DATABASE_URL is DROPPED AND RECREATED (alembic
downgrade base / upgrade head). It refuses to run against a database whose name does not
end in "_test" or "_bench".
"""

from __future__ import annotations

import json
import os
import statistics
import time
from datetime import date, datetime, timezone
from pathlib import Path

OUT = Path(__file__).resolve().parent / "results"


def main():
    from bondcore.config import PROJECT_ROOT, Settings

    url = os.environ.get("BONDCORE_BENCH_DATABASE_URL")
    if not url:
        base = Settings().database_url.get_secret_value()  # type: ignore[call-arg]
        url = base.rsplit("/", 1)[0] + "/bondcore_test"
    db_name = url.rsplit("/", 1)[1].split("?")[0]
    if not (db_name.endswith("_test") or db_name.endswith("_bench")):
        raise SystemExit(f"refusing to reset database '{db_name}' (name must end in _test or _bench)")
    os.environ["BONDCORE_DATABASE_URL"] = url
    mig = os.environ.get("BONDCORE_BENCH_MIGRATION_DATABASE_URL")
    if not mig and Settings().migration_database_url:  # type: ignore[call-arg]
        mig = Settings().migration_database_url.get_secret_value().rsplit("/", 1)[0] + "/" + url.rsplit("/", 1)[1]  # type: ignore[call-arg,union-attr]
    if mig:
        os.environ["BONDCORE_MIGRATION_DATABASE_URL"] = mig
    os.environ["BONDCORE_WARM_ANALYTICS_CACHE"] = "false"

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import select

    from bondcore.config import get_settings
    from bondcore.db import models as m
    from bondcore.db.session import get_engine, session_scope
    from bondcore.marketdata.pipeline import ensure_reference_data, ingest_rbi_archive
    from bondcore.services.curves import observations_in_window, rebuild_model_curves

    get_settings.cache_clear()
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    t0 = time.perf_counter()
    import sqlalchemy as sa

    eng = sa.create_engine(os.environ.get("BONDCORE_MIGRATION_DATABASE_URL") or url)
    with eng.begin() as c:  # password-only users block the sign-in downgrade; this database is disposable
        if c.execute(sa.text("SELECT to_regclass('public.users') IS NOT NULL")).scalar():
            c.execute(sa.text("DELETE FROM users WHERE api_key_hash IS NULL"))
    eng.dispose()
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    t_migrate = time.perf_counter() - t0

    data_dir = get_settings().data_dir
    with session_scope() as db:
        ensure_reference_data(db)
    t0 = time.perf_counter()
    with session_scope() as db:
        job = ingest_rbi_archive(db, data_dir, "bench")
        ing = {"documents": job.documents_fetched, "observations_inserted": job.records_inserted, "parsed_securities": job.records_parsed}
    t_ingest = time.perf_counter() - t0
    t0 = time.perf_counter()
    with session_scope() as db:
        n_curves = len(rebuild_model_curves(db))
    t_curves = time.perf_counter() - t0
    t0 = time.perf_counter()
    with session_scope() as db:
        job2 = ingest_rbi_archive(db, data_dir, "bench-reingest")
        dup = job2.duplicates
    t_reingest = time.perf_counter() - t0

    # typical read queries (median of repeated runs, warm cache)
    def q_timer(fn, n=50):
        ts = []
        for _ in range(n):
            with session_scope() as db:
                t = time.perf_counter()
                fn(db)
                ts.append((time.perf_counter() - t) * 1000)
        return {"runs": n, "p50_ms": statistics.median(ts), "p95_ms": sorted(ts)[int(0.95 * n) - 1], "max_ms": max(ts)}

    from bondcore.api.routers.bonds import latest_by_bond

    with session_scope() as db:
        ids = [b.id for b in db.scalars(select(m.Bond).limit(50)).all()]
        last_date = max(d for (d,) in db.execute(select(m.MarketObservation.observation_date)).all())
    queries = {
        "latest_observation_per_bond_50_bonds": q_timer(lambda db: latest_by_bond(db, ids)),
        "observations_page_100": q_timer(lambda db: db.scalars(select(m.MarketObservation)
                                                                  .order_by(m.MarketObservation.observation_date.desc()).limit(100)).all()),
        "curve_fit_inputs_28d_window": q_timer(lambda db: observations_in_window(db, last_date)),
        "latest_curve_with_points": q_timer(lambda db: db.scalars(select(m.YieldCurve).order_by(m.YieldCurve.curve_date.desc()).limit(1)).first().points),
    }
    res = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "database": "PostgreSQL (local, separate benchmark database)",
        "migrate_from_empty_s": t_migrate,
        "ingestion": {**ing, "seconds": t_ingest, "documents_per_s": ing["documents"] / t_ingest,
                      "observations_per_s": ing["observations_inserted"] / t_ingest},
        "curve_rebuild": {"curves": n_curves, "seconds": t_curves, "seconds_per_curve": t_curves / max(n_curves, 1)},
        "reingest_idempotent": {"seconds": t_reingest, "duplicates_detected": dup},
        "queries": queries,
    }
    get_engine().dispose()
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"pipeline_{datetime.now().strftime('%Y%m%dT%H%M%S')}.json"
    path.write_text(json.dumps(res, indent=2))
    print(json.dumps({k: v for k, v in res.items() if k != "queries"}, indent=1))
    for k, v in queries.items():
        print(f"{k:40s} p50 {v['p50_ms']:7.2f} ms  p95 {v['p95_ms']:7.2f} ms")
    print(f"written: {path}")


if __name__ == "__main__":
    main()
