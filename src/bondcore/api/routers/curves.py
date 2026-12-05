from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from bondcore.db import models as m
from bondcore.engine.errors import EngineError
from bondcore.services import curves as cs

from ..deps import ApiError, get_db, get_principal, paginate, require
from ..security import Principal

router = APIRouter(prefix="/curves", tags=["curves"])


def curve_summary(c: m.YieldCurve) -> dict:
    return {
        "id": c.id, "curve_date": c.curve_date.isoformat(), "as_of_ts": c.as_of_ts.isoformat(), "curve_type": c.curve_type,
        "method": c.method, "data_category": c.data_category.value, "provider": c.provider.code,
        "fit_rmse_bp": c.fit_rmse_bp, "n_inputs": c.n_inputs,
        "inputs_window": [c.inputs_window_start.isoformat() if c.inputs_window_start else None,
                          c.inputs_window_end.isoformat() if c.inputs_window_end else None],
        "validation_status": c.validation_status.value, "validation_messages": c.validation_messages, "source_ref": c.source_ref,
    }


def curve_detail(c: m.YieldCurve) -> dict:
    curve = cs.curve_from_row(c)
    params = {k: v for k, v in (c.params or {}).items() if k not in ("residuals",)}
    return {**curve_summary(c), "params": params, "grid": cs.grid_values(curve),
            "inputs": (c.params or {}).get("residuals", []),
            "compounding_note": "Zero rates are continuously compounded; par yields are semi-annual bond-equivalent."}


@router.get("")
def list_curves(category: str | None = None, page: int = 1, size: int = 100, db: Session = Depends(get_db, scope="function"),
                _: Principal = Depends(get_principal)):
    off, lim = paginate(page, size)
    stmt = select(m.YieldCurve)
    if category:
        stmt = stmt.where(m.YieldCurve.data_category == m.DataCategory(category))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(m.YieldCurve.curve_date.desc(), m.YieldCurve.id.desc()).offset(off).limit(lim)).all()
    return {"total": total, "page": page, "size": size, "items": [curve_summary(c) for c in rows]}


@router.get("/latest")
def latest(on_or_before: date | None = None, db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    c = cs.latest_curve(db, on_or_before)
    if c is None:
        raise ApiError(404, "not_found", "No yield curve stored")
    return curve_detail(c)


@router.get("/compare")
def compare(ids: str = Query(..., description="comma-separated curve ids (max 6)"), db: Session = Depends(get_db, scope="function"),
            _: Principal = Depends(get_principal)):
    try:
        id_list = [int(x) for x in ids.split(",") if x.strip()][:6]
    except ValueError:
        raise ApiError(422, "invalid_request", "ids must be integers")
    out = []
    for i in id_list:
        c = db.get(m.YieldCurve, i)
        if c is None:
            raise ApiError(404, "not_found", f"Curve {i} not found")
        out.append({**curve_summary(c), "grid": cs.grid_values(cs.curve_from_row(c))})
    return {"curves": out}


@router.get("/{curve_id}")
def get_curve(curve_id: int, db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    c = db.get(m.YieldCurve, curve_id)
    if c is None:
        raise ApiError(404, "not_found", f"Curve {curve_id} not found")
    return curve_detail(c)


@router.get("/{curve_id}/interpolate")
def interpolate(curve_id: int, tenor: float = Query(gt=0, le=50), db: Session = Depends(get_db, scope="function"),
                _: Principal = Depends(get_principal)):
    c = db.get(m.YieldCurve, curve_id)
    if c is None:
        raise ApiError(404, "not_found", f"Curve {curve_id} not found")
    curve = cs.curve_from_row(c)
    return {"curve_id": c.id, "tenor_years": tenor, "zero_rate_cc": curve.zero_rate(tenor),
            "zero_rate_sa": curve.zero_rate(tenor, 2), "discount_factor": curve.discount_factor(tenor),
            "par_yield_sa": curve.par_yield(tenor, 2) if tenor >= 0.5 else None,
            "extrapolated": _extrapolated(c, tenor)}


def _extrapolated(c: m.YieldCurve, tenor: float) -> bool:
    """True when the tenor lies outside the maturities that informed the curve
    (input points for point curves; the residual maturities of the fit inputs for NSS)."""
    p = c.params or {}
    if p.get("input_points"):
        ts = [x["tenor"] for x in p["input_points"]]
    elif p.get("residuals"):
        ts = [(date.fromisoformat(r["maturity"]) - date.fromisoformat(r["settlement"])).days / 365
              for r in p["residuals"] if isinstance(r, dict) and "maturity" in r]
    else:
        ts = [pt.tenor_years for pt in c.points]
    return bool(ts) and not (min(ts) <= tenor <= max(ts))


class FitRequest(BaseModel):
    curve_date: date
    window_days: int = Field(default=cs.WINDOW_DAYS, ge=7, le=120)


@router.post("/fit", status_code=201)
def fit(body: FitRequest, db: Session = Depends(get_db, scope="function"), principal: Principal = Depends(require("fit_curve"))):
    try:
        row = cs.fit_curve_for_date(db, body.curve_date, window_days=body.window_days)
    except EngineError as exc:
        raise ApiError(422, exc.code, str(exc))
    if row is None:
        raise ApiError(422, "insufficient_data", f"Fewer than {cs.MIN_OBS} usable observations in the window")
    cs.persist_dfs(db, row)
    db.add(m.AuditEvent(actor=principal.name, action="curve.fit", entity_type="yield_curve", entity_id=str(row.id),
                        details={"curve_date": body.curve_date.isoformat(), "window_days": body.window_days}))
    db.flush()
    return curve_detail(row)


class ImportCurve(BaseModel):
    provider_code: Literal["CCIL", "FBIL", "MANUAL"]
    curve_date: date
    data_category: Literal["BENCHMARK", "DAILY_CURVE", "SYNTHETIC"]
    curve_type: Literal["NSS", "POINTS"]
    params: dict[str, float] | None = None
    points: list[tuple[float, float]] | None = Field(default=None, max_length=200)
    rates_in_percent: bool = True
    compounding: Literal[0, 1, 2, 4, 12] = 0
    source_ref: str = Field(min_length=5, max_length=500, description="Where the values were obtained (document / URL / date)")


@router.post("/import", status_code=201)
def import_curve(body: ImportCurve, db: Session = Depends(get_db, scope="function"), principal: Principal = Depends(require("import"))):
    scale = 100.0 if body.rates_in_percent else 1.0
    params = None
    if body.params:
        params = {k: (v / scale if k.startswith("beta") else v) for k, v in body.params.items()}
    pts = [(t, r / scale) for t, r in body.points] if body.points else None
    try:
        row = cs.import_curve(db, provider_code=body.provider_code, curve_date=body.curve_date, data_category=body.data_category,
                              curve_type=body.curve_type, params=params, points=pts, compounding=body.compounding,
                              source_ref=body.source_ref, actor=principal.name)
    except (ValueError, KeyError, EngineError) as exc:
        raise ApiError(422, "invalid_curve", str(exc))
    db.flush()
    return curve_detail(row)
