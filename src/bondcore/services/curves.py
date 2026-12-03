"""Curve construction service.

BondCore's own curve (provider BONDCORE_MODEL, category MODEL_DERIVED) is a
Nelson-Siegel-Svensson curve fitted to *observed* RBI primary-auction cut-off
prices (G-Secs and T-Bills) in a trailing window. It is a model output, not an
official benchmark, and is labelled as such everywhere.

Official curves (CCIL ZCYC parameters, FBIL ZCYC) can be imported manually
through the file importer and are stored with category BENCHMARK / DAILY_CURVE.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from bondcore.db import models as m
from bondcore.engine.curves import CONTINUOUS, FitObservation, NSSCurve, ZeroCurve, fit_nss, validate_curve
from bondcore.engine.errors import EngineError
from bondcore.services.bonds import to_engine

GRID = [0.25, 0.5, 1, 2, 3, 4, 5, 7, 10, 12, 15, 20, 25, 30, 40]
DF_GRID = [0.25, 0.5, 1, 2, 3, 5, 7, 10, 15, 20, 30, 40]
WINDOW_DAYS = 28
MIN_OBS = 8


def observations_in_window(session: Session, end: date, window_days: int = WINDOW_DAYS, before: bool = False):
    """Latest valid cut-off price per bond with observation_date in (end-window, end] (or < end if before)."""
    start = end - timedelta(days=window_days)
    q = (
        select(m.MarketObservation, m.Bond)
        .join(m.Bond, m.MarketObservation.bond_id == m.Bond.id)
        .where(
            m.MarketObservation.observation_type == "AUCTION_CUTOFF_PRICE",
            m.MarketObservation.validation_status != m.ValidationStatus.REJECTED,
            m.MarketObservation.settlement_date.is_not(None),
            m.MarketObservation.observation_date > start,
            (m.MarketObservation.observation_date < end) if before else (m.MarketObservation.observation_date <= end),
            m.Bond.priceable.is_(True),
        )
        .order_by(m.MarketObservation.observation_date)
    )
    latest = {}
    for obs, bond in session.execute(q).all():
        latest[bond.id] = (obs, bond)
    return list(latest.values())


def build_fit_inputs(rows) -> list[FitObservation]:
    out = []
    for obs, bond in rows:
        try:
            eng = to_engine(bond)
        except EngineError:
            continue
        if obs.settlement_date >= bond.maturity_date:
            continue
        out.append(FitObservation(eng, obs.settlement_date, float(obs.normalized_value), 1.0, bond.security_code))
    return out


def fit_curve_for_date(session: Session, curve_date: date, provider_code: str = "BONDCORE_MODEL",
                       window_days: int = WINDOW_DAYS, persist: bool = True) -> m.YieldCurve | None:
    rows = observations_in_window(session, curve_date, window_days)
    inputs = build_fit_inputs(rows)
    if len(inputs) < MIN_OBS:
        return None
    fit = fit_nss(inputs)
    problems = validate_curve(fit.curve)
    if fit.rmse_yield_bp > 25:
        problems.append(f"Fit RMSE {fit.rmse_yield_bp:.1f}bp exceeds 25bp")
    if not persist:
        return fit  # type: ignore[return-value]
    prov = session.scalar(select(m.Provider).where(m.Provider.code == provider_code))
    # curves are never deleted (valuations may reference them); a re-fit is stored as a new version
    obs_dates = [o.observation_date for o, _ in rows]
    curve_row = m.YieldCurve(
        provider_id=prov.id,
        curve_date=curve_date,
        as_of_ts=datetime.now(timezone.utc),
        curve_type="NSS",
        method=f"Nelson-Siegel-Svensson fit to RBI auction cut-off prices, trailing {window_days}d window, duration-weighted least squares",
        data_category=m.DataCategory.MODEL_DERIVED,
        compounding=CONTINUOUS,
        params={**fit.curve.params, "residuals": fit.residuals, "converged": fit.converged},
        fit_rmse_bp=fit.rmse_yield_bp,
        n_inputs=fit.n_obs,
        inputs_window_start=min(obs_dates),
        inputs_window_end=max(obs_dates),
        validation_status=m.ValidationStatus.VALID if not problems else m.ValidationStatus.WARNING,
        validation_messages=problems,
        source_ref="RBI press releases (primary auction results); see residuals for each input",
    )
    _attach_points(curve_row, fit.curve)
    session.add(curve_row)
    session.flush()
    return curve_row


def _attach_points(curve_row: m.YieldCurve, curve) -> None:
    for t in GRID:
        curve_row.points.append(
            m.YieldCurvePoint(tenor_years=t, zero_rate=curve.zero_rate(t, CONTINUOUS),
                              par_yield=curve.par_yield(t, 2) if t >= 0.5 else None, point_kind="GRID")
        )
    for t in DF_GRID:
        curve_row_dfs = m.DiscountFactor(tenor_years=t, discount_factor=curve.discount_factor(t))
        curve_row._pending_dfs = getattr(curve_row, "_pending_dfs", []) + [curve_row_dfs]  # type: ignore[attr-defined]


def persist_dfs(session: Session, curve_row: m.YieldCurve) -> None:
    for df in getattr(curve_row, "_pending_dfs", []):
        df.curve_id = curve_row.id
        session.add(df)


def rebuild_model_curves(session: Session, force: bool = False) -> list[m.YieldCurve]:
    """Fit one curve per G-Sec auction date present in the data. Dates that already have a
    model curve are skipped unless ``force`` (which stores a new version)."""
    dates = sorted({d for (d,) in session.execute(
        select(m.MarketObservation.observation_date).where(
            m.MarketObservation.observation_type == "AUCTION_CUTOFF_PRICE",
            m.MarketObservation.provenance["auction_type"].as_string() == "GSEC",
        )).all()})
    prov = session.scalar(select(m.Provider).where(m.Provider.code == "BONDCORE_MODEL"))
    have = {d for (d,) in session.execute(select(m.YieldCurve.curve_date).where(m.YieldCurve.provider_id == prov.id)).all()}
    out = []
    for d in dates:
        if d in have and not force:
            continue
        row = fit_curve_for_date(session, d)
        if row is not None:
            persist_dfs(session, row)
            out.append(row)
    session.add(m.AuditEvent(actor="system", action="curves.rebuild", entity_type="yield_curve",
                             details={"curves": len(out), "dates": [d.isoformat() for d in dates]}))
    session.flush()
    return out


def curve_from_row(row: m.YieldCurve):
    p = row.params or {}
    if row.curve_type == "NSS":
        return NSSCurve(p["beta0"], p["beta1"], p["beta2"], p["beta3"], p["tau1"], p["tau2"], p.get("compounding", CONTINUOUS))
    if p.get("input_points"):
        ip = sorted((x["tenor"], x["rate"]) for x in p["input_points"])
        return ZeroCurve(tuple(a for a, _ in ip), tuple(b for _, b in ip), int(p.get("input_compounding", CONTINUOUS)),
                         p.get("interpolation", "linear_zero"))
    pts = sorted(row.points, key=lambda x: x.tenor_years)
    return ZeroCurve(tuple(x.tenor_years for x in pts), tuple(x.zero_rate for x in pts), CONTINUOUS,
                     p.get("interpolation", "linear_zero"))


def latest_curve(session: Session, on_or_before: date | None = None, category: str | None = None) -> m.YieldCurve | None:
    """Most recent curve. SYNTHETIC curves are never picked as a default: they are only
    used when requested explicitly (by id or ``category="SYNTHETIC"``)."""
    q = select(m.YieldCurve)
    if category is None:
        q = q.where(m.YieldCurve.data_category != m.DataCategory.SYNTHETIC)
    if on_or_before:
        q = q.where(m.YieldCurve.curve_date <= on_or_before)
    if category:
        q = q.where(m.YieldCurve.data_category == m.DataCategory(category))
    return session.scalar(q.order_by(m.YieldCurve.curve_date.desc(), m.YieldCurve.id.desc()).limit(1))


def import_curve(session: Session, *, provider_code: str, curve_date: date, data_category: str, curve_type: str,
                 params: dict | None, points: list[tuple[float, float]] | None, compounding: int, source_ref: str,
                 actor: str) -> m.YieldCurve:
    """Store an externally published curve (manual import). Validates before persisting."""
    if data_category not in ("BENCHMARK", "DAILY_CURVE", "SYNTHETIC", "HISTORICAL_OBSERVED"):
        raise ValueError("Imported curves must be BENCHMARK, DAILY_CURVE, HISTORICAL_OBSERVED or SYNTHETIC")
    if curve_type == "NSS":
        if not params:
            raise ValueError("NSS import requires beta0..beta3, tau1, tau2")
        curve = NSSCurve(float(params["beta0"]), float(params["beta1"]), float(params["beta2"]), float(params["beta3"]),
                         float(params["tau1"]), float(params["tau2"]), compounding)
        stored = curve.params
    else:
        if not points or len(points) < 2:
            raise ValueError("Point curve import requires at least 2 (tenor, rate) points")
        pts = sorted(points)
        curve = ZeroCurve(tuple(p[0] for p in pts), tuple(p[1] for p in pts), compounding)
        stored = {"interpolation": "linear_zero", "input_compounding": compounding,
                  "input_points": [{"tenor": a, "rate": b} for a, b in pts]}
    problems = validate_curve(curve)
    prov = session.scalar(select(m.Provider).where(m.Provider.code == provider_code))
    if prov is None:
        raise ValueError(f"Unknown provider {provider_code}")
    row = m.YieldCurve(provider_id=prov.id, curve_date=curve_date, as_of_ts=datetime.now(timezone.utc),
                       curve_type="NSS" if curve_type == "NSS" else "ZERO_POINTS",
                       method=f"Imported {curve_type} curve", data_category=m.DataCategory(data_category),
                       compounding=CONTINUOUS if curve_type != "NSS" else compounding, params=stored,
                       validation_status=m.ValidationStatus.VALID if not problems else m.ValidationStatus.WARNING,
                       validation_messages=problems, source_ref=source_ref)
    if curve_type != "NSS":
        # store points converted to continuous compounding for uniform evaluation
        row.points = []
    _attach_points(row, curve)
    session.add(row)
    session.flush()
    persist_dfs(session, row)
    session.add(m.AuditEvent(actor=actor, action="curve.import", entity_type="yield_curve", entity_id=str(row.id),
                             details={"provider": provider_code, "category": data_category, "problems": problems}))
    return row


# denser grid for charts (display only; stored curve points use GRID). Starts at the shortest
# input maturity (91-day bills) so the chart does not show extrapolation below the data.
DISPLAY_GRID = [0.25, 0.375, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 12.0, 14.0,
                16.0, 18.0, 20.0, 22.5, 25.0, 27.5, 30.0, 35.0, 40.0]


def grid_values(curve, tenors: list[float] | None = None) -> dict:
    tenors = tenors or DISPLAY_GRID
    ts = np.array(tenors, dtype=float)
    return {
        "tenors": tenors,
        "zero": [curve.zero_rate(float(t)) for t in ts],
        "par": [curve.par_yield(float(t), 2) if t >= 0.5 else None for t in ts],
        "df": [curve.discount_factor(float(t)) for t in ts],
    }
