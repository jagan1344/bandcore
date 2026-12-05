from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

import numpy as np
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from bondcore.db import models as m
from bondcore.engine.batch import batch_dirty_prices, batch_yields, pack
from bondcore.engine.calendar import BusinessDayConvention
from bondcore.engine.daycount import DayCount
from bondcore.engine.errors import EngineError
from bondcore.engine.instruments import Bond as EngineBond, BondType, YieldConvention
from bondcore.engine.pricing import price_from_yield, yield_from_price
from bondcore.engine.scenario import STANDARD_SHOCKS, Shock, ShockKind, run_curve_scenarios, run_yield_scenarios
from bondcore.services.bonds import to_engine
from bondcore.services.curves import curve_from_row, latest_curve
from bondcore.services.valuation import InputError, serialize_result, value_bond

from ..deps import ApiError, get_db, get_principal, paginate, require
from ..security import Principal

router = APIRouter(tags=["pricing"])


class InlineBond(BaseModel):
    """Term sheet supplied inline (not stored)."""
    identifier: str = "INLINE"
    bond_type: Literal["FIXED", "ZERO", "TBILL"] = "FIXED"
    coupon_pct: Decimal = Field(default=Decimal(0), ge=0, lt=100)
    frequency: Literal[1, 2, 4, 12] = 2
    issue_date: date | None = None
    first_coupon_date: date | None = None
    maturity_date: date
    day_count: Literal["30E/360", "30/360", "ACT/365F", "ACT/360", "ACT/ACT-ISDA", "ACT/ACT-ICMA"] = "30E/360"
    business_day_convention: str = "UNADJUSTED"
    redemption: Decimal = Field(default=Decimal(100), gt=0)
    yield_frequency: Literal[1, 2, 4, 12] | None = None

    def to_engine(self) -> EngineBond:
        bt = BondType(self.bond_type)
        return EngineBond(
            identifier=self.identifier, bond_type=bt, coupon_rate=self.coupon_pct / 100, frequency=self.frequency,
            issue_date=self.issue_date, first_coupon_date=self.first_coupon_date, maturity_date=self.maturity_date,
            day_count=DayCount.ACT_365F if bt is BondType.TBILL else DayCount(self.day_count),
            business_day_convention=BusinessDayConvention(self.business_day_convention),
            redemption=self.redemption,
            yield_convention=YieldConvention.MONEY_MARKET if bt is BondType.TBILL else YieldConvention.COMPOUNDED,
            yield_frequency=self.yield_frequency,
        ).validate()


class ValueRequest(BaseModel):
    bond_id: int | None = None
    bond: InlineBond | None = None
    settlement_date: date
    method: Literal["yield", "price", "market", "curve"]
    value: Decimal | None = Field(default=None, description="Yield in percent for method=yield; clean price per 100 for method=price")
    curve_id: int | None = None
    synthetic: bool = Field(default=False, description="Mark the input as a hypothetical / synthetic value")

    @model_validator(mode="after")
    def check(self):
        if (self.bond_id is None) == (self.bond is None):
            raise ValueError("Provide exactly one of bond_id or bond")
        if self.method in ("yield", "price") and self.value is None:
            raise ValueError(f"method '{self.method}' requires value")
        if self.method == "yield" and self.value is not None and not (Decimal(-50) < self.value < Decimal(500)):
            raise ValueError("yield (percent) must be within (-50, 500)")
        if self.method == "price" and self.value is not None and self.value <= 0:
            raise ValueError("price must be positive")
        if self.bond is not None and self.method in ("market",):
            raise ValueError("method 'market' needs a stored bond_id")
        return self


def _engine_value(v: ValueRequest) -> Decimal | None:
    if v.method == "yield":
        return v.value / 100
    return v.value


@router.post("/pricing/value")
def value(body: ValueRequest, db: Session = Depends(get_db, scope="function"), principal: Principal = Depends(require("price"))):
    try:
        if body.bond_id is not None:
            b = db.get(m.Bond, body.bond_id)
            if b is None:
                raise ApiError(404, "not_found", f"Bond {body.bond_id} not found")
            return value_bond(db, b, body.settlement_date, body.method, _engine_value(body), body.curve_id,
                              principal.name, body.synthetic)
        eng = body.bond.to_engine()
        if body.method == "yield":
            res = price_from_yield(eng, body.settlement_date, _engine_value(body))
            out = serialize_result(res)
        elif body.method == "price":
            res = yield_from_price(eng, body.settlement_date, body.value)
            out = serialize_result(res)
        else:
            row = db.get(m.YieldCurve, body.curve_id) if body.curve_id else latest_curve(db, body.settlement_date)
            if row is None:
                raise ApiError(422, "missing_market_data", "No yield curve available")
            from bondcore.engine.curves import price_on_curve

            out = serialize_result(price_on_curve(eng, body.settlement_date, curve_from_row(row)))
            out["input"] = {"curve": {"id": row.id, "date": row.curve_date.isoformat(), "category": row.data_category.value}}
        out["synthetic_inputs"] = body.synthetic
        out["status"] = "OK"
        return out
    except InputError as exc:
        raise ApiError(422, exc.code, str(exc))
    except EngineError as exc:
        raise ApiError(422, exc.code, str(exc))


class YtmRequest(BaseModel):
    bond_id: int | None = None
    bond: InlineBond | None = None
    settlement_date: date
    clean_price: Decimal = Field(gt=0)


@router.post("/pricing/ytm")
def ytm(body: YtmRequest, db: Session = Depends(get_db, scope="function"), _: Principal = Depends(require("price"))):
    if (body.bond_id is None) == (body.bond is None):
        raise ApiError(422, "invalid_request", "Provide exactly one of bond_id or bond")
    try:
        eng = to_engine(_bond(db, body.bond_id)) if body.bond_id else body.bond.to_engine()
        res = yield_from_price(eng, body.settlement_date, body.clean_price)
    except EngineError as exc:
        raise ApiError(422, exc.code, str(exc))
    out = serialize_result(res)
    return {k: out[k] for k in ("bond_id", "settlement_date", "clean_price", "dirty_price", "accrued_interest", "ytm",
                                "ytm_pct", "yield_convention", "compounding", "solver", "risk")}


def _bond(db: Session, bond_id: int) -> m.Bond:
    b = db.get(m.Bond, bond_id)
    if b is None:
        raise ApiError(404, "not_found", f"Bond {bond_id} not found")
    return b


class BatchItem(BaseModel):
    bond_id: int
    settlement_date: date
    method: Literal["yield", "price"]
    value: Decimal


class BatchRequest(BaseModel):
    items: list[BatchItem] = Field(min_length=1, max_length=5000)


@router.post("/pricing/batch")
def batch(body: BatchRequest, db: Session = Depends(get_db, scope="function"), _: Principal = Depends(require("price"))):
    """Vectorised batch valuation (not persisted). Items failing validation are reported individually."""
    ids = {i.bond_id for i in body.items}
    rows = {b.id: b for b in db.scalars(select(m.Bond).where(m.Bond.id.in_(ids))).all()}
    results: list[dict | None] = [None] * len(body.items)
    groups: dict[str, list[int]] = {"yield": [], "price": []}
    engines, settles = {}, {}
    for idx, it in enumerate(body.items):
        b = rows.get(it.bond_id)
        if b is None:
            results[idx] = {"index": idx, "status": "ERROR", "error": {"code": "not_found", "message": f"Bond {it.bond_id} not found"}}
            continue
        try:
            eng = to_engine(b)
            from bondcore.engine.cashflows import validate_settlement

            validate_settlement(eng, it.settlement_date)
        except EngineError as exc:
            results[idx] = {"index": idx, "status": "ERROR", "error": {"code": exc.code, "message": str(exc)}}
            continue
        engines[idx], settles[idx] = eng, it.settlement_date
        groups[it.method].append(idx)
    for method, idxs in groups.items():
        if not idxs:
            continue
        pb = pack([engines[i] for i in idxs], [settles[i] for i in idxs])
        vals = np.array([float(body.items[i].value) for i in idxs])
        try:
            if method == "yield":
                ys = vals / 100.0
                dirty = batch_dirty_prices(pb, ys)
            else:
                ys = batch_yields(pb, vals)
                dirty = vals + pb.accrued
        except EngineError as exc:
            for i in idxs:
                results[i] = {"index": i, "status": "ERROR", "error": {"code": exc.code, "message": str(exc)}}
            continue
        for j, i in enumerate(idxs):
            results[i] = {"index": i, "status": "OK", "bond_id": body.items[i].bond_id, "dirty_price": round(float(dirty[j]), 10),
                          "accrued_interest": round(float(pb.accrued[j]), 10),
                          "clean_price": round(float(dirty[j] - pb.accrued[j]), 10), "ytm_pct": float(ys[j]) * 100}
    ok = sum(1 for r in results if r and r["status"] == "OK")
    return {"count": len(results), "ok": ok, "errors": len(results) - ok, "results": results}


# ------------------------------------------------------------------ valuation history
@router.get("/valuations")
def list_valuations(page: int = 1, size: int = 50, bond_id: int | None = None, db: Session = Depends(get_db, scope="function"),
                    _: Principal = Depends(get_principal)):
    off, lim = paginate(page, size)
    stmt = select(m.ValuationRequest).join(m.ValuationResult, isouter=True)
    if bond_id:
        stmt = stmt.where(m.ValuationRequest.bond_id == bond_id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(m.ValuationRequest.requested_at.desc(), m.ValuationRequest.id.desc()).offset(off).limit(lim)).all()
    items = []
    for r in rows:
        res = r.result
        items.append({
            "request_id": r.id, "valuation_id": res.id if res else None, "bond_id": r.bond_id,
            "security_code": r.bond.security_code if r.bond else None, "settlement_date": r.settlement_date.isoformat(),
            "method": r.method, "input_category": r.input_category.value, "inputs": r.inputs, "requested_by": r.requested_by,
            "requested_at": r.requested_at.isoformat(), "status": res.status if res else "PENDING",
            "clean_price": str(res.clean_price) if res and res.clean_price is not None else None,
            "dirty_price": str(res.dirty_price) if res and res.dirty_price is not None else None,
            "model_yield": str(res.model_yield) if res and res.model_yield is not None else None,
            "error": res.error_message if res else None, "calc_ms": res.calc_ms if res else None,
        })
    return {"total": total, "page": page, "size": size, "items": items}


@router.get("/valuations/{valuation_id}")
def get_valuation(valuation_id: int, db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    res = db.get(m.ValuationResult, valuation_id)
    if res is None:
        raise ApiError(404, "not_found", "Valuation not found")
    req = res.request
    return {
        "valuation_id": res.id, "request": {"bond_id": req.bond_id, "settlement_date": req.settlement_date.isoformat(),
                                            "method": req.method, "inputs": req.inputs, "input_category": req.input_category.value,
                                            "requested_by": req.requested_by, "requested_at": req.requested_at.isoformat()},
        "status": res.status, "clean_price": str(res.clean_price) if res.clean_price is not None else None,
        "dirty_price": str(res.dirty_price) if res.dirty_price is not None else None,
        "accrued_interest": str(res.accrued_interest) if res.accrued_interest is not None else None,
        "model_yield": str(res.model_yield) if res.model_yield is not None else None,
        "engine_version": res.engine_version, "calc_ms": res.calc_ms, "diagnostics": res.diagnostics,
        "cash_flows": [{"payment_date": c.payment_date.isoformat(), "coupon": str(c.coupon), "principal": str(c.principal),
                        "time_years": c.time_years, "discount_factor": c.discount_factor, "present_value": c.present_value}
                       for c in res.cash_flows],
        "risk": {"macaulay_duration": str(res.risk.macaulay_duration), "modified_duration": str(res.risk.modified_duration),
                 "convexity": str(res.risk.convexity), "dv01": str(res.risk.dv01),
                 "effective_duration": res.risk.effective_duration, "key_rate_dv01": res.risk.key_rate_dv01} if res.risk else None,
    }


# ------------------------------------------------------------------ scenarios & risk
class ShockIn(BaseModel):
    kind: Literal["PARALLEL", "STEEPENER", "FLATTENER", "BUTTERFLY"]
    size_bp: float = Field(ge=-1000, le=1000)
    pivot_years: float = Field(default=5.0, gt=0, le=50)
    name: str | None = None


class ScenarioRequest(BaseModel):
    bond_id: int
    settlement_date: date
    basis: Literal["yield", "curve"] = "curve"
    base_yield_pct: Decimal | None = None
    curve_id: int | None = None
    shocks: list[ShockIn] | None = None
    save_as: str | None = Field(default=None, max_length=120)


@router.post("/risk/scenarios")
def scenarios(body: ScenarioRequest, db: Session = Depends(get_db, scope="function"), principal: Principal = Depends(require("run_scenario"))):
    b = _bond(db, body.bond_id)
    shocks = [Shock(ShockKind(s.kind), s.size_bp, s.pivot_years, s.name or "") for s in body.shocks] if body.shocks else list(STANDARD_SHOCKS)
    try:
        eng = to_engine(b)
        if body.basis == "yield":
            if body.base_yield_pct is None:
                raise ApiError(422, "invalid_request", "base_yield_pct required for basis=yield")
            outs = run_yield_scenarios(eng, body.settlement_date, float(body.base_yield_pct) / 100, shocks)
            base_ref = {"basis": "yield", "base_yield_pct": float(body.base_yield_pct)}
        else:
            row = db.get(m.YieldCurve, body.curve_id) if body.curve_id else latest_curve(db, body.settlement_date)
            if row is None:
                raise ApiError(422, "missing_market_data", "No yield curve available for scenario base")
            outs = run_curve_scenarios(eng, body.settlement_date, curve_from_row(row), shocks)
            base_ref = {"basis": "curve", "curve_id": row.id, "curve_date": row.curve_date.isoformat(),
                        "curve_category": row.data_category.value}
    except EngineError as exc:
        raise ApiError(422, exc.code, str(exc))
    if body.save_as:
        db.add(m.Scenario(name=body.save_as, kind="CUSTOM" if body.shocks else "STANDARD",
                          params={"shocks": [s.__dict__ | {"kind": s.kind.value} for s in shocks], **base_ref},
                          is_synthetic=True, created_by=principal.name))
    db.add(m.AuditEvent(actor=principal.name, action="scenario.run", entity_type="bond", entity_id=str(b.id),
                        details={"basis": body.basis, "shocks": len(shocks)}))
    return {
        "bond_id": b.id, "security_code": b.security_code, "settlement_date": body.settlement_date.isoformat(),
        "base": base_ref, "synthetic_inputs": True,
        "label": "Hypothetical scenarios: shocked inputs are synthetic, not market observations.",
        "outcomes": [o.__dict__ for o in outs],
    }


class Holding(BaseModel):
    bond_id: int
    face_amount: Decimal = Field(gt=0)


class PortfolioRequest(BaseModel):
    settlement_date: date | None = None
    holdings: list[Holding] | None = Field(default=None, max_length=2000)
    curve_id: int | None = None


@router.post("/risk/portfolio")
def portfolio(body: PortfolioRequest, db: Session = Depends(get_db, scope="function"), _: Principal = Depends(require("read"))):
    """Revalue holdings on a yield curve. Without holdings, a hypothetical equal-face (₹1 crore each)
    portfolio of all live, priceable securities is used and labelled as such."""
    settle = body.settlement_date or date.today()
    row = db.get(m.YieldCurve, body.curve_id) if body.curve_id else latest_curve(db, settle)
    if row is None:
        raise ApiError(422, "missing_market_data", "No yield curve available")
    curve = curve_from_row(row)
    if body.holdings:
        hold = [(_bond(db, h.bond_id), h.face_amount) for h in body.holdings]
        hypothetical = False
    else:
        bonds = db.scalars(select(m.Bond).where(m.Bond.priceable.is_(True), m.Bond.maturity_date > settle + timedelta(days=3))
                           .order_by(m.Bond.maturity_date)).all()
        hold = [(b, Decimal(10_000_000)) for b in bonds]
        hypothetical = True
    from bondcore.engine.curves import price_on_curve

    lines, errors = [], []
    tot_mv = tot_dv01 = 0.0
    wdur = wcx = 0.0
    for b, face in hold:
        try:
            r = price_on_curve(to_engine(b), settle, curve)
        except EngineError as exc:
            errors.append({"bond_id": b.id, "security_code": b.security_code, "error": str(exc)})
            continue
        f = float(face) / 100.0
        mv = float(r.dirty_price) * f
        dv01 = r.diagnostics["curve_dv01"] * f
        tot_mv += mv
        tot_dv01 += dv01
        wdur += float(r.risk.modified_duration) * mv
        wcx += float(r.risk.convexity) * mv
        lines.append({"bond_id": b.id, "security_code": b.security_code, "bond_type": b.bond_type,
                      "maturity_date": b.maturity_date.isoformat(), "face_amount": float(face),
                      "clean_price": float(r.clean_price), "dirty_price": float(r.dirty_price), "model_yield_pct": float(r.ytm) * 100,
                      "modified_duration": float(r.risk.modified_duration), "macaulay_duration": float(r.risk.macaulay_duration),
                      "convexity": float(r.risk.convexity), "dv01_per_100": float(r.risk.dv01),
                      "effective_duration": r.diagnostics["effective_duration"], "market_value": mv, "position_dv01": dv01})
    return {
        "settlement_date": settle.isoformat(), "hypothetical_portfolio": hypothetical,
        "label": "Hypothetical equal-face portfolio of all live priceable securities (₹1 crore face each)" if hypothetical else "User holdings",
        "curve": {"id": row.id, "date": row.curve_date.isoformat(), "category": row.data_category.value, "rmse_bp": row.fit_rmse_bp},
        "totals": {"market_value": tot_mv, "dv01": tot_dv01, "modified_duration": wdur / tot_mv if tot_mv else None,
                   "convexity": wcx / tot_mv if tot_mv else None, "positions": len(lines)},
        "lines": lines, "errors": errors,
    }
