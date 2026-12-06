"""One-command demonstration on the bundled sample data (no PostgreSQL, no network).

    bondcore demo            (or: python -m bondcore.demo)

Runs the real ingestion pipeline on the archived RBI press releases in data/raw/rbi into a
temporary SQLite database, then:
  1. verifies each archived document's SHA-256 and parses notices/results,
  2. reproduces RBI's published cut-off yields from the published prices (engine check),
  3. fits the BondCore NSS curve per G-Sec auction date,
  4. runs the walk-forward out-of-sample test (curve from earlier auctions prices each auction),
  5. prices one security end-to-end and prints its risk,
and writes out/demo_report.json. The production deployment uses PostgreSQL; SQLite is used
here only so the demo needs no database server.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import warnings
from decimal import Decimal
from pathlib import Path


def run(out_dir: Path | None = None) -> dict:
    from bondcore.config import PROJECT_ROOT

    t_start = time.perf_counter()
    tmp = Path(tempfile.mkdtemp(prefix="bondcore_demo_"))
    os.environ["BONDCORE_DATABASE_URL"] = f"sqlite:///{(tmp / 'demo.db').as_posix()}"
    os.environ["BONDCORE_WARM_ANALYTICS_CACHE"] = "false"
    warnings.filterwarnings("ignore", message=".*Decimal objects natively.*")

    from bondcore.config import get_settings
    from bondcore.db import models as m
    from bondcore.db.session import get_engine, session_scope

    get_settings.cache_clear()
    m.Base.metadata.create_all(get_engine())

    from sqlalchemy import select

    from bondcore.engine.pricing import price_from_yield
    from bondcore.marketdata.pipeline import ensure_reference_data, ingest_rbi_archive
    from bondcore.services import analytics as an
    from bondcore.services.bonds import to_engine
    from bondcore.services.curves import rebuild_model_curves

    data_dir = get_settings().data_dir
    if not (data_dir / "raw" / "rbi" / "manifest.jsonl").exists():
        raise SystemExit(f"sample data not found under {data_dir}/raw/rbi")
    step = lambda s: print(f"  · {s}", flush=True)  # noqa: E731

    print("BondCore demo — RBI primary-auction data (archived, public), no live feed\n")
    t0 = time.perf_counter()
    with session_scope() as db:
        ensure_reference_data(db)
        job = ingest_rbi_archive(db, data_dir, "demo")
        ingest = {"documents": job.documents_fetched, "securities_parsed": job.records_parsed,
                  "observations": job.records_inserted, "rejected": job.rejected, "bonds": job.parameters.get("bonds_created")}
    step(f"ingested {ingest['documents']} RBI documents → {ingest['observations']} observations, "
         f"{ingest['bonds']} securities ({time.perf_counter() - t0:.1f}s)")

    t0 = time.perf_counter()
    with session_scope() as db:
        curves = rebuild_model_curves(db)
        rmses = sorted(c.fit_rmse_bp for c in curves)
        latest = max(curves, key=lambda c: c.curve_date)
        curve_info = {"fitted": len(curves), "median_fit_rmse_bp": rmses[len(rmses) // 2], "max_fit_rmse_bp": rmses[-1],
                      "latest_date": latest.curve_date.isoformat(),
                      "latest_params": {k: latest.params[k] for k in ("beta0", "beta1", "beta2", "beta3", "tau1", "tau2")}}
    step(f"fitted {len(curves)} NSS curves (median in-sample RMSE {curve_info['median_fit_rmse_bp']:.1f} bp, "
         f"{time.perf_counter() - t0:.1f}s)")

    with session_scope() as db:
        conv = an.convention_reproduction(db)
    co = conv["overall"]
    step(f"engine reproduces RBI published yields: n={co['n']}, MAE {co['mae']:.4f} bp, max {co['max_abs']:.4f} bp")

    t0 = time.perf_counter()
    with session_scope() as db:
        oos = an.out_of_sample_backtest(db)
    oy = oos["overall"]["yield_bp"]
    step(f"out-of-sample curve test: n={oy['n']}, yield RMSE {oy['rmse']:.1f} bp, MAE {oy['mae']:.1f} bp "
         f"({time.perf_counter() - t0:.1f}s)")

    with session_scope() as db:
        obs = db.scalars(select(m.MarketObservation).where(m.MarketObservation.observation_type == "AUCTION_CUTOFF_YIELD",
                                                            m.MarketObservation.settlement_date.is_not(None),
                                                            m.MarketObservation.bond_id.is_not(None))
                         .order_by(m.MarketObservation.observation_date.desc())).all()
        o = next(x for x in obs if x.bond.bond_type == "FIXED")
        y = Decimal(str(o.normalized_value)).quantize(Decimal("1e-6"))
        r = price_from_yield(to_engine(o.bond), o.settlement_date, y)
        px = db.scalar(select(m.MarketObservation.normalized_value).where(
            m.MarketObservation.bond_id == o.bond_id, m.MarketObservation.observation_date == o.observation_date,
            m.MarketObservation.observation_type == "AUCTION_CUTOFF_PRICE"))
        example = {"security": o.bond.security_code, "auction": o.observation_date.isoformat(), "settlement": o.settlement_date.isoformat(),
                   "rbi_cutoff_yield_pct": float(y * 100), "rbi_cutoff_price": float(px) if px is not None else None,
                   "engine_clean_price": str(r.clean_price), "engine_dirty_price": str(r.dirty_price),
                   "accrued_interest": str(r.accrued_interest), "modified_duration": str(r.risk.modified_duration),
                   "convexity": str(r.risk.convexity), "dv01": str(r.risk.dv01), "source": o.source_url}
    step(f"{example['security']}: RBI cut-off {example['rbi_cutoff_yield_pct']:.4f}% / price {example['rbi_cutoff_price']} "
         f"→ engine clean {Decimal(example['engine_clean_price']):.4f}, mod. duration {Decimal(example['modified_duration']):.4f}, "
         f"DV01 {Decimal(example['dv01']):.6f}")

    report = {
        "data": "RBI primary-auction press releases (archived HTML, SHA-256 verified); HISTORICAL_OBSERVED. No live data.",
        "ingestion": ingest, "curves": curve_info,
        "convention_reproduction_bp": {k: co[k] for k in ("n", "mae", "rmse", "max_abs")},
        "out_of_sample": {"yield_bp": {k: oy[k] for k in ("n", "mean", "mae", "rmse", "p95_abs", "max_abs")},
                          "price_per_100": {k: oos["overall"]["price"][k] for k in ("mae", "rmse")},
                          "by_type_yield_rmse_bp": {k: v["yield_bp"]["rmse"] for k, v in oos["by_type"].items()}},
        "example_valuation": example,
        "elapsed_s": round(time.perf_counter() - t_start, 1),
    }
    out_dir = out_dir or (PROJECT_ROOT / "out")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "demo_report.json").write_text(json.dumps(report, indent=2, default=str))
    get_engine().dispose()
    print(f"\nDone in {report['elapsed_s']}s. Report: {out_dir / 'demo_report.json'}")
    return report


def _utf8_output() -> None:
    """Print the demo's non-ASCII characters (·, —, →) even when Windows output goes to a file or pipe.

    Redirected output on Windows uses the ANSI code page (cp1252), which cannot encode them.
    """
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main(out_dir: str | None = None) -> int:
    from bondcore.logging_setup import configure_logging

    _utf8_output()
    configure_logging("WARNING", json=False)
    run(Path(out_dir) if out_dir else None)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else None))
