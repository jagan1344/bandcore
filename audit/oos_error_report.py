"""Detailed breakdown of the walk-forward out-of-sample curve error.

    python audit/oos_error_report.py

Re-runs the walk-forward test with the production functions (same window, same fit), checks it
reproduces the service's headline numbers, then adds what the headline hides:

* error by bond type, maturity bucket, short/medium/long, month and quarter;
* whether the target maturity lay outside the training maturities (extrapolation);
* whether the target security itself was in the training window (re-opening) or not;
* look-ahead checks: every training observation must be dated strictly before the target date;
* a naive baseline: predict the target's yield as its own last cut-off yield in the window.

Writes audit/out/oos_rows.csv, audit/out/oos_report.json and prints a summary.
"""

from __future__ import annotations

import csv
import json
import math
import statistics
import sys
import warnings
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
OUT = ROOT / "audit" / "out"


def stats(xs):
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "mean": statistics.fmean(xs), "mae": statistics.fmean(abs(x) for x in xs),
            "rmse": math.sqrt(statistics.fmean(x * x for x in xs)), "max_abs": max(abs(x) for x in xs)}


def smb(years):
    return "short (<=3y)" if years <= 3 else ("medium (3-10y)" if years <= 10 else "long (>10y)")


def bucket(years):
    for hi, name in ((1, "0-1y"), (3, "1-3y"), (7, "3-7y"), (15, "7-15y"), (30, "15-30y")):
        if years <= hi:
            return name
    return "30y+"


def main():
    warnings.filterwarnings("ignore")
    from sqlalchemy import select

    from bondcore.db import models as m
    from bondcore.db.session import session_scope
    from bondcore.engine.cashflows import build_cashflows
    from bondcore.engine.curves import dirty_price_on_curve, fit_nss
    from bondcore.engine.errors import EngineError
    from bondcore.engine.pricing import solve_yield
    from bondcore.services import analytics as an
    from bondcore.services.bonds import to_engine
    from bondcore.services.curves import MIN_OBS, WINDOW_DAYS, build_fit_inputs, observations_in_window

    rows, leaks = [], []
    with session_scope() as db:
        service = an.out_of_sample_backtest(db)
        targets = db.execute(select(m.MarketObservation, m.Bond).join(m.Bond, m.MarketObservation.bond_id == m.Bond.id).where(
            m.MarketObservation.observation_type == "AUCTION_CUTOFF_PRICE",
            m.MarketObservation.validation_status != m.ValidationStatus.REJECTED,
            m.MarketObservation.settlement_date.is_not(None), m.Bond.priceable.is_(True))).all()
        yields = {(o.bond_id, o.observation_date): float(o.normalized_value) for (o,) in db.execute(
            select(m.MarketObservation).where(m.MarketObservation.observation_type == "AUCTION_CUTOFF_YIELD")).all()}
        by_date = defaultdict(list)
        for o, b in targets:
            by_date[o.observation_date].append((o, b))
        for d in sorted(by_date):
            window = observations_in_window(db, d, WINDOW_DAYS, before=True)
            for o, _ in window:
                if o.observation_date >= d:
                    leaks.append({"target_date": d.isoformat(), "train_obs": o.id, "train_date": o.observation_date.isoformat()})
            train = build_fit_inputs(window)
            if len(train) < MIN_OBS:
                continue
            try:
                fit = fit_nss(train)
            except EngineError:
                continue
            train_years = [(f.bond.maturity_date - f.settlement).days / 365.0 for f in train]
            in_train = {ob.bond_id: ob for ob, _ in window}
            n_tbill = sum(1 for _, bb in window if str(getattr(bb.bond_type, "value", bb.bond_type)) == "TBILL")
            for o, b in by_date[d]:
                try:
                    cfs = build_cashflows(to_engine(b), o.settlement_date)
                    md = dirty_price_on_curve(cfs, fit.curve)
                    y_obs, _ = solve_yield(cfs, float(o.normalized_value) + float(cfs.accrued))
                    y_mod, _ = solve_yield(cfs, md)
                except EngineError:
                    continue
                years = (b.maturity_date - o.settlement_date).days / 365.0
                prev = in_train.get(b.id)
                naive = yields.get((b.id, prev.observation_date)) if prev else None
                rows.append({
                    "date": d.isoformat(), "month": d.strftime("%Y-%m"), "quarter": f"{d.year}Q{(d.month - 1) // 3 + 1}",
                    "security": b.security_code, "bond_type": str(getattr(b.bond_type, "value", b.bond_type)),
                    "years": round(years, 3), "bucket": bucket(years), "segment": smb(years),
                    "observed_yield_pct": round(y_obs * 100, 4), "predicted_yield_pct": round(y_mod * 100, 4),
                    "error_bp": (y_mod - y_obs) * 1e4,
                    "observed_clean": float(o.normalized_value), "predicted_clean": md - float(cfs.accrued),
                    "train_n": len(train), "train_tbills": n_tbill, "train_min_years": round(min(train_years), 3),
                    "train_max_years": round(max(train_years), 3),
                    "extrapolated": years < min(train_years) or years > max(train_years),
                    "nearest_train_gap_years": round(min(abs(years - t) for t in train_years), 3),
                    "gap_bucket": (lambda g: "<0.5y" if g < 0.5 else ("0.5-2y" if g < 2 else ">2y"))(min(abs(years - t) for t in train_years)),
                    "security_in_training_window": prev is not None,
                    "naive_error_bp": (naive - y_obs) * 1e4 if naive is not None else None,
                })

    err = [r["error_bp"] for r in rows]
    report = {
        "service_headline": {k: service["overall"]["yield_bp"][k] for k in ("n", "rmse", "mae")},
        "recomputed_headline": {k: stats(err)[k] for k in ("n", "rmse", "mae")},
        "look_ahead_violations": leaks,
        "overall": stats(err),
    }
    for key in ("bond_type", "bucket", "segment", "quarter", "month", "extrapolated", "security_in_training_window", "gap_bucket"):
        g = defaultdict(list)
        for r in rows:
            g[str(r[key])].append(r["error_bp"])
        report[f"by_{key}"] = {k: stats(v) for k, v in sorted(g.items())}
    both = [r for r in rows if r["naive_error_bp"] is not None]
    report["naive_baseline_same_rows"] = {"n": len(both), "model": stats([r["error_bp"] for r in both]),
                                          "last_own_yield": stats([r["naive_error_bp"] for r in both])}
    report["worst_15"] = sorted(rows, key=lambda r: -abs(r["error_bp"]))[:15]
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "oos_rows.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    (OUT / "oos_report.json").write_text(json.dumps(report, indent=1, default=str))

    def line(name, s):
        return f"  {name:28s} n={s['n']:4d}  mean {s['mean']:+7.1f}  MAE {s['mae']:6.1f}  RMSE {s['rmse']:6.1f}  max {s['max_abs']:6.1f}" if s["n"] else f"  {name}: none"
    print("service:", report["service_headline"], " recomputed:", report["recomputed_headline"])
    print("look-ahead violations:", len(leaks))
    for key in ("bond_type", "segment", "bucket", "quarter", "extrapolated", "security_in_training_window", "gap_bucket"):
        print(f"by {key}:")
        for k, s in report[f"by_{key}"].items():
            print(line(k, s))
    nb = report["naive_baseline_same_rows"]
    print(f"naive baseline on {nb['n']} re-opened rows:")
    print(line("model", nb["model"]))
    print(line("last own cut-off yield", nb["last_own_yield"]))
    print("worst:")
    for r in report["worst_15"][:8]:
        print(f"  {r['date']} {r['security']:16s} {r['years']:6.2f}y obs {r['observed_yield_pct']:.4f}% pred {r['predicted_yield_pct']:.4f}% "
              f"err {r['error_bp']:+.1f}bp extrap={r['extrapolated']} train {r['train_min_years']}-{r['train_max_years']}y")


if __name__ == "__main__":
    main()
