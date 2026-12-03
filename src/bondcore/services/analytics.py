"""Market-accuracy validation and demand-elasticity estimation.

Two separate questions are answered, and never mixed:

1. Convention reproduction (mathematical correctness on real data):
   Given RBI's published cut-off *price*, does BondCore reproduce RBI's published
   cut-off *yield*? Inputs are fully comparable (same price, same settlement date,
   same security), so any difference is a convention / implementation error.

2. Out-of-sample model accuracy (model error, not engine error):
   For each auction date D, fit the NSS curve only on observations strictly
   before D (trailing window), then predict the cut-off prices of securities
   auctioned on D. The error mixes curve-model error with genuine market moves
   and auction-specific effects; it is reported as model error statistics,
   never as a success rate.
"""

from __future__ import annotations

import math
import threading
from collections import defaultdict
from datetime import date

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from bondcore.db import models as m
from bondcore.engine.cashflows import build_cashflows
from bondcore.engine.curves import dirty_price_on_curve, fit_nss
from bondcore.engine.elasticity import DemandObservation, estimate_elasticity
from bondcore.engine.errors import EngineError
from bondcore.engine.pricing import solve_yield, yield_from_price
from bondcore.services.bonds import to_engine
from bondcore.services.curves import MIN_OBS, WINDOW_DAYS, build_fit_inputs, observations_in_window

_cache: dict = {}
_lock = threading.Lock()


def _bucket(years: float) -> str:
    if years <= 1:
        return "0-1y"
    if years <= 5:
        return "1-5y"
    if years <= 10:
        return "5-10y"
    if years <= 20:
        return "10-20y"
    return "20y+"


def _stats(errors: list[float]) -> dict:
    if not errors:
        return {"n": 0}
    a = np.array(errors, dtype=float)
    return {
        "n": int(a.size),
        "mean": float(a.mean()),
        "mae": float(np.abs(a).mean()),
        "rmse": float(math.sqrt(float((a**2).mean()))),
        "median_abs": float(np.median(np.abs(a))),
        "p95_abs": float(np.percentile(np.abs(a), 95)),
        "max_abs": float(np.abs(a).max()),
    }


def _data_version(session: Session) -> tuple:
    return (session.scalar(select(func.count(m.MarketObservation.id))), session.scalar(select(func.max(m.IngestionJob.id))))


def convention_reproduction(session: Session) -> dict:
    prices = session.execute(
        select(m.MarketObservation, m.Bond).join(m.Bond, m.MarketObservation.bond_id == m.Bond.id).where(
            m.MarketObservation.observation_type == "AUCTION_CUTOFF_PRICE",
            m.MarketObservation.settlement_date.is_not(None),
            m.Bond.priceable.is_(True),
        )
    ).all()
    yields = {
        (o.bond_id, o.observation_date): o
        for (o,) in session.execute(
            select(m.MarketObservation).where(m.MarketObservation.observation_type == "AUCTION_CUTOFF_YIELD")
        ).all()
    }
    rows = []
    for obs, bond in prices:
        y_obs = yields.get((bond.id, obs.observation_date))
        if y_obs is None:
            continue
        try:
            res = yield_from_price(to_engine(bond), obs.settlement_date, obs.normalized_value)
        except EngineError as exc:
            rows.append({"security": bond.security_code, "date": obs.observation_date.isoformat(), "error": str(exc)})
            continue
        diff_bp = float((res.ytm - y_obs.normalized_value) * 10000)
        years = (bond.maturity_date - obs.settlement_date).days / 365.0
        rows.append({
            "security": bond.security_code, "bond_type": bond.bond_type, "date": obs.observation_date.isoformat(),
            "settlement": obs.settlement_date.isoformat(), "price": float(obs.normalized_value),
            "published_yield": float(y_obs.normalized_value), "engine_yield": float(res.ytm), "diff_bp": diff_bp,
            "years_to_maturity": years, "bucket": _bucket(years), "source_url": obs.source_url,
            "source_identifier": obs.source_identifier,
        })
    ok = [r for r in rows if "diff_bp" in r]
    by_type = defaultdict(list)
    for r in ok:
        by_type[r["bond_type"]].append(r["diff_bp"])
    return {
        "description": "Yield recomputed by BondCore from RBI's published cut-off price vs RBI's published cut-off YTM. "
                       "Same security, price and settlement date: differences measure convention/implementation error only.",
        "unit": "basis points",
        "overall": _stats([r["diff_bp"] for r in ok]),
        "by_type": {k: _stats(v) for k, v in by_type.items()},
        "failures": [r for r in rows if "error" in r],
        "rows": sorted(ok, key=lambda r: (r["date"], r["security"])),
    }


def out_of_sample_backtest(session: Session, window_days: int = WINDOW_DAYS) -> dict:
    """Walk-forward test: curve fitted on data before each auction date predicts that date's cut-offs."""
    all_obs = session.execute(
        select(m.MarketObservation, m.Bond).join(m.Bond, m.MarketObservation.bond_id == m.Bond.id).where(
            m.MarketObservation.observation_type == "AUCTION_CUTOFF_PRICE",
            m.MarketObservation.validation_status != m.ValidationStatus.REJECTED,
            m.MarketObservation.settlement_date.is_not(None),
            m.Bond.priceable.is_(True),
        )
    ).all()
    demand = {
        (o.bond_id, o.observation_date, o.observation_type): float(o.normalized_value)
        for (o,) in session.execute(select(m.MarketObservation).where(m.MarketObservation.observation_type.in_(
            ["AUCTION_NOTIFIED_AMOUNT", "AUCTION_COMP_BIDS_RECEIVED_AMOUNT"]))).all()
    }
    by_date = defaultdict(list)
    for obs, bond in all_obs:
        by_date[obs.observation_date].append((obs, bond))
    rows, skipped = [], []
    for d in sorted(by_date):
        train = build_fit_inputs(observations_in_window(session, d, window_days, before=True))
        if len(train) < MIN_OBS:
            skipped.append({"date": d.isoformat(), "reason": f"only {len(train)} training observations"})
            continue
        try:
            fit = fit_nss(train)
        except EngineError as exc:
            skipped.append({"date": d.isoformat(), "reason": str(exc)})
            continue
        for obs, bond in by_date[d]:
            try:
                eng = to_engine(bond)
                cfs = build_cashflows(eng, obs.settlement_date)
                model_dirty = dirty_price_on_curve(cfs, fit.curve)
                model_clean = model_dirty - float(cfs.accrued)
                obs_clean = float(obs.normalized_value)
                y_obs, _ = solve_yield(cfs, obs_clean + float(cfs.accrued))
                y_mod, _ = solve_yield(cfs, model_dirty)
            except EngineError as exc:
                skipped.append({"date": d.isoformat(), "security": bond.security_code, "reason": str(exc)})
                continue
            years = (bond.maturity_date - obs.settlement_date).days / 365.0
            notified = demand.get((bond.id, d, "AUCTION_NOTIFIED_AMOUNT"))
            bids = demand.get((bond.id, d, "AUCTION_COMP_BIDS_RECEIVED_AMOUNT"))
            rows.append({
                "date": d.isoformat(), "security": bond.security_code, "bond_type": bond.bond_type,
                "years_to_maturity": years, "bucket": _bucket(years),
                "observed_clean": obs_clean, "model_clean": model_clean, "price_error": model_clean - obs_clean,
                "pct_error": (model_clean - obs_clean) / obs_clean, "observed_yield": y_obs, "model_yield": y_mod,
                "yield_error_bp": (y_mod - y_obs) * 1e4, "train_n": fit.n_obs, "train_rmse_bp": fit.rmse_yield_bp,
                "bid_to_cover": (bids / notified) if bids and notified else None,
            })
    def group(key):
        g = defaultdict(list)
        for r in rows:
            g[r[key]].append(r)
        return {k: {"price": _stats([x["price_error"] for x in v]), "yield_bp": _stats([x["yield_error_bp"] for x in v])}
                for k, v in sorted(g.items())}
    yerr = [r["yield_error_bp"] for r in rows]
    hist_edges = [-100, -50, -25, -10, -5, 0, 5, 10, 25, 50, 100]
    clipped = np.clip(yerr, hist_edges[0], hist_edges[-1]) if yerr else []
    counts = np.histogram(clipped, bins=hist_edges)[0].tolist() if yerr else []
    return {
        "description": f"Walk-forward: NSS curve fitted on RBI cut-off prices in the {window_days} days strictly before each "
                       "auction date, then used to price that date's auctioned securities. Errors = model - observed.",
        "overall": {"price": _stats([r["price_error"] for r in rows]),
                    "pct": _stats([r["pct_error"] * 100 for r in rows]),
                    "yield_bp": _stats(yerr)},
        "by_type": group("bond_type"),
        "by_bucket": group("bucket"),
        "histogram_bp": {"edges": hist_edges, "counts": counts},
        "rows": rows,
        "skipped": skipped,
    }


def elasticity_from_backtest(bt: dict) -> dict:
    out = {}
    for label, pred in (("GSEC", lambda r: r["bond_type"] == "FIXED"), ("TBILL", lambda r: r["bond_type"] == "TBILL"),
                        ("ALL", lambda r: True)):
        obs = [DemandObservation(f'{r["security"]}@{r["date"]}', r["bid_to_cover"], r["observed_clean"] / r["model_clean"], True)
               for r in bt["rows"] if pred(r) and r.get("bid_to_cover")]
        est = estimate_elasticity(obs)
        out[label] = {
            **{k: getattr(est, k) for k in ("elasticity", "std_error", "ci95", "intercept", "r_squared", "n", "reliable",
                                             "data_category", "method", "warnings")},
            "points": [{"label": o.label, "ln_price_rel": math.log(o.price), "ln_bid_to_cover": math.log(o.quantity)} for o in obs],
        }
    return {
        "definition": "Price elasticity of demand E = d ln(Q) / d ln(P). Q = competitive bids received / notified amount "
                      "(bid-to-cover) from RBI auction results; P = cut-off price relative to the out-of-sample curve price.",
        "not_duration": "This is a behavioural estimate from auction demand, distinct from duration (price sensitivity to yield).",
        "estimates": out,
    }


def cached(session: Session, name: str, fn):
    ver = _data_version(session)
    with _lock:
        hit = _cache.get(name)
        if hit and hit[0] == ver:
            return hit[1]
    val = fn(session)
    with _lock:
        _cache[name] = (ver, val)
    return val


def clear_cache():
    with _lock:
        _cache.clear()


def warm_cache() -> None:
    """Pre-compute the slow validation analytics (walk-forward backtest) so the first
    dashboard request does not pay for it. Run in a background thread at API start-up."""
    from bondcore.db.session import session_scope

    try:
        with session_scope() as db:
            cached(db, "convention", convention_reproduction)
            cached(db, "oos", out_of_sample_backtest)
    except Exception:  # noqa: BLE001 - warm-up is best effort; requests compute on demand
        import logging

        logging.getLogger("bondcore.analytics").warning("analytics cache warm-up failed", exc_info=True)
