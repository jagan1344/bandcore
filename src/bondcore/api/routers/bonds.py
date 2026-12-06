from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from bondcore.db import models as m
from bondcore.engine.cashflows import build_cashflows
from bondcore.engine.curves import dirty_price_on_curve
from bondcore.engine.errors import EngineError
from bondcore.engine.pricing import solve_yield
from bondcore.marketdata.import_rules import isin_valid
from bondcore.services.bonds import get_or_create_issuer, to_engine
from bondcore.services.curves import curve_from_row
from bondcore.services.identifier_review import verified_isin_source

from ..deps import ApiError, get_db, get_principal, paginate, require
from ..security import Principal

router = APIRouter(prefix="/bonds", tags=["bonds"])


def bond_dict(b: m.Bond, latest: dict | None = None) -> dict:
    return {
        "id": b.id, "security_code": b.security_code, "isin": b.isin, "name": b.name,
        "issuer": b.issuer.name if b.issuer else None, "bond_type": b.bond_type, "currency": b.currency,
        "face_value": str(b.face_value), "coupon_rate": str(b.coupon_rate), "coupon_pct": float(b.coupon_rate) * 100,
        "frequency": b.frequency, "issue_date": b.issue_date.isoformat() if b.issue_date else None,
        "first_coupon_date": b.first_coupon_date.isoformat() if b.first_coupon_date else None,
        "maturity_date": b.maturity_date.isoformat(), "day_count": b.day_count,
        "business_day_convention": b.business_day_convention, "calendar": b.calendar, "redemption": str(b.redemption),
        "yield_convention": b.yield_convention, "settlement_days": b.settlement_days, "priceable": b.priceable,
        "notes": b.notes, "source_url": b.source_url,
        "identity_status": b.identity_status, "tenor_days": b.tenor_days,
        "latest": latest,
    }


def latest_by_bond(db: Session, bond_ids: list[int]) -> dict[int, dict]:
    if not bond_ids:
        return {}
    sub = (
        select(m.MarketObservation.bond_id, m.MarketObservation.observation_type,
               func.max(m.MarketObservation.observation_date).label("d"))
        .where(m.MarketObservation.bond_id.in_(bond_ids),
               m.MarketObservation.observation_type.in_(["AUCTION_CUTOFF_PRICE", "AUCTION_CUTOFF_YIELD"]))
        .group_by(m.MarketObservation.bond_id, m.MarketObservation.observation_type).subquery()
    )
    rows = db.execute(
        select(m.MarketObservation).join(sub, (m.MarketObservation.bond_id == sub.c.bond_id)
                                         & (m.MarketObservation.observation_type == sub.c.observation_type)
                                         & (m.MarketObservation.observation_date == sub.c.d))
    ).scalars().all()
    out: dict[int, dict] = {}
    for o in rows:
        d = out.setdefault(o.bond_id, {"observation_date": o.observation_date.isoformat(),
                                       "settlement_date": o.settlement_date.isoformat() if o.settlement_date else None,
                                       "source_identifier": o.source_identifier, "source_url": o.source_url,
                                       "data_category": o.data_category.value})
        key = "price" if o.observation_type == "AUCTION_CUTOFF_PRICE" else "yield"
        d[key] = str(o.normalized_value)
        d[f"{key}_status"] = o.validation_status.value
    return out


@router.get("")
def list_bonds(
    q: str | None = None, bond_type: str | None = None, maturity_from: date | None = None, maturity_to: date | None = None,
    include_matured: bool = False, sort: Literal["maturity", "code", "coupon"] = "maturity",
    page: int = 1, size: int = 50, db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal),
):
    off, lim = paginate(page, size)
    stmt = select(m.Bond)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.join(m.Issuer).where(or_(m.Bond.security_code.ilike(like), m.Bond.isin.ilike(like),
                                             m.Bond.name.ilike(like), m.Issuer.name.ilike(like)))
    if bond_type:
        stmt = stmt.where(m.Bond.bond_type == bond_type.upper())
    if maturity_from:
        stmt = stmt.where(m.Bond.maturity_date >= maturity_from)
    if maturity_to:
        stmt = stmt.where(m.Bond.maturity_date <= maturity_to)
    if not include_matured:
        stmt = stmt.where(m.Bond.maturity_date > date.today())
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    order = {"maturity": m.Bond.maturity_date, "code": m.Bond.security_code, "coupon": m.Bond.coupon_rate}[sort]
    rows = db.scalars(stmt.order_by(order, m.Bond.id).offset(off).limit(lim)).all()
    latest = latest_by_bond(db, [b.id for b in rows])
    return {"total": total, "page": page, "size": size, "items": [bond_dict(b, latest.get(b.id)) for b in rows]}


@router.get("/summary")
def universe_summary(db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    today = date.today()
    rows = db.execute(select(m.Bond.bond_type, m.Bond.priceable, func.count()).where(m.Bond.maturity_date > today)
                      .group_by(m.Bond.bond_type, m.Bond.priceable)).all()
    buckets = db.execute(select(m.Bond.maturity_date).where(m.Bond.maturity_date > today, m.Bond.bond_type == "FIXED")).all()
    hist = {"0-1y": 0, "1-5y": 0, "5-10y": 0, "10-20y": 0, "20y+": 0}
    for (d,) in buckets:
        y = (d - today).days / 365
        hist["0-1y" if y <= 1 else "1-5y" if y <= 5 else "5-10y" if y <= 10 else "10-20y" if y <= 20 else "20y+"] += 1
    return {"by_type": [{"bond_type": t, "priceable": p, "count": c} for t, p, c in rows], "gsec_maturity_buckets": hist,
            "matured": db.scalar(select(func.count()).select_from(m.Bond).where(m.Bond.maturity_date <= today))}


@router.get("/{bond_id}")
def get_bond(bond_id: int, db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    b = db.get(m.Bond, bond_id)
    if b is None:
        raise ApiError(404, "not_found", f"Bond {bond_id} not found")
    return {**bond_dict(b, latest_by_bond(db, [b.id]).get(b.id)), "isin_source": verified_isin_source(db, b.id)}


class BondCreate(BaseModel):
    security_code: str = Field(min_length=2, max_length=80)
    name: str | None = None
    isin: str | None = Field(default=None, pattern=r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
    issuer: str = Field(min_length=2, max_length=200)
    bond_type: Literal["FIXED", "ZERO", "TBILL"] = "FIXED"
    coupon_pct: Decimal = Field(ge=0, lt=100)
    frequency: Literal[1, 2, 4, 12] = 2
    issue_date: date | None = None
    first_coupon_date: date | None = None
    maturity_date: date
    day_count: Literal["30E/360", "30/360", "ACT/365F", "ACT/360", "ACT/ACT-ISDA", "ACT/ACT-ICMA"] = "30E/360"
    business_day_convention: Literal["UNADJUSTED", "FOLLOWING", "MODIFIED_FOLLOWING", "PRECEDING", "MODIFIED_PRECEDING"] = "UNADJUSTED"
    face_value: Decimal = Field(default=Decimal(100), gt=0)
    redemption: Decimal = Field(default=Decimal(100), gt=0)
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("isin")
    @classmethod
    def isin_check_digit(cls, v: str | None) -> str | None:
        if v is not None and not isin_valid(v):
            raise ValueError("ISIN check digit is wrong (ISO 6166)")
        return v

    @field_validator("security_code", "issuer")
    @classmethod
    def strip(cls, v: str) -> str:
        v = v.strip()
        if any(ch in v for ch in "<>;"):
            raise ValueError("contains forbidden characters")
        return v


@router.post("", status_code=201)
def create_bond(body: BondCreate, db: Session = Depends(get_db, scope="function"), principal: Principal = Depends(require("import"))):
    if db.scalar(select(m.Bond).where(m.Bond.security_code == body.security_code)):
        raise ApiError(409, "duplicate", f"Bond {body.security_code} already exists")
    row = m.Bond(
        security_code=body.security_code, name=body.name or body.security_code, isin=body.isin,
        issuer=get_or_create_issuer(db, body.issuer, "OTHER"), bond_type=body.bond_type,
        coupon_rate=body.coupon_pct / 100, frequency=body.frequency if body.bond_type == "FIXED" else 0,
        issue_date=body.issue_date, first_coupon_date=body.first_coupon_date, maturity_date=body.maturity_date,
        day_count=body.day_count, business_day_convention=body.business_day_convention, face_value=body.face_value,
        redemption=body.redemption, currency=body.currency,
        yield_convention="MONEY_MARKET" if body.bond_type == "TBILL" else "COMPOUNDED", notes=body.notes,
        source_url=None, priceable=True,
    )
    try:
        eng = to_engine(row)
        from bondcore.engine.schedule import generate_schedule

        generate_schedule(eng, from_date=body.issue_date or date.today())
    except (EngineError, ValueError) as exc:
        raise ApiError(422, getattr(exc, "code", "invalid_bond"), str(exc))
    db.add(row)
    db.flush()
    db.add(m.AuditEvent(actor=principal.name, action="bond.create", entity_type="bond", entity_id=str(row.id),
                        details={"security_code": row.security_code}))
    return bond_dict(row)


@router.get("/{bond_id}/schedule")
def bond_schedule(bond_id: int, settlement: date | None = None, db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    b = db.get(m.Bond, bond_id)
    if b is None:
        raise ApiError(404, "not_found", f"Bond {bond_id} not found")
    try:
        eng = to_engine(b)
        cfs = build_cashflows(eng, settlement or date.today())
    except EngineError as exc:
        raise ApiError(422, exc.code, str(exc))
    return {
        "settlement_date": cfs.settlement.isoformat(), "accrued_per_100": str(cfs.accrued),
        "issue_date_known": b.issue_date is not None,
        "assumption": None if b.issue_date else "Original issue date not in source data: schedule generated backward from maturity assuming regular periods.",
        "flows": [{"accrual_start": f.accrual_start.isoformat(), "accrual_end": f.accrual_end.isoformat(),
                   "payment_date": f.payment_date.isoformat(), "coupon": str(f.coupon), "principal": str(f.principal),
                   "regular": f.regular} for f in cfs.flows],
    }


@router.get("/{bond_id}/observations")
def bond_observations(bond_id: int, observation_type: str | None = None, page: int = 1, size: int = 100,
                      db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    off, lim = paginate(page, size)
    stmt = select(m.MarketObservation).where(m.MarketObservation.bond_id == bond_id)
    if observation_type:
        stmt = stmt.where(m.MarketObservation.observation_type == observation_type)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(m.MarketObservation.observation_date.desc(), m.MarketObservation.id).offset(off).limit(lim)).all()
    from .marketdata import obs_dict

    return {"total": total, "page": page, "size": size, "items": [obs_dict(o) for o in rows]}


@router.get("/{bond_id}/history")
def bond_history(bond_id: int, db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    """Observed auction yields/prices over time, with the BondCore curve-implied yield on each curve date
    where one exists (model values are labelled MODEL_DERIVED)."""
    b = db.get(m.Bond, bond_id)
    if b is None:
        raise ApiError(404, "not_found", f"Bond {bond_id} not found")
    obs = db.scalars(select(m.MarketObservation).where(
        m.MarketObservation.bond_id == bond_id,
        m.MarketObservation.observation_type.in_(["AUCTION_CUTOFF_PRICE", "AUCTION_CUTOFF_YIELD", "AUCTION_WAY",
                                                  "AUCTION_COMP_BIDS_RECEIVED_AMOUNT", "AUCTION_NOTIFIED_AMOUNT"]))
        .order_by(m.MarketObservation.observation_date)).all()
    observed: dict[str, dict] = {}
    for o in obs:
        row = observed.setdefault(o.observation_date.isoformat(), {"date": o.observation_date.isoformat(),
                                                                    "source_identifier": o.source_identifier})
        row[o.observation_type] = float(o.normalized_value)
    model = []
    if b.priceable:
        eng = to_engine(b)
        curves = db.scalars(select(m.YieldCurve).where(m.YieldCurve.data_category == m.DataCategory.MODEL_DERIVED)
                            .order_by(m.YieldCurve.curve_date)).all()
        for c in curves:
            settle = c.curve_date
            if b.issue_date and settle < b.issue_date:
                continue
            if settle >= b.maturity_date:
                continue
            try:
                cfs = build_cashflows(eng, settle)
                dirty = dirty_price_on_curve(cfs, curve_from_row(c))
                y, _ = solve_yield(cfs, dirty)
            except EngineError:
                continue
            model.append({"date": settle.isoformat(), "curve_id": c.id, "model_clean": dirty - float(cfs.accrued),
                          "model_yield": y, "data_category": "MODEL_DERIVED"})
    return {"bond": {**bond_dict(b), "isin_source": verified_isin_source(db, b.id)}, "observed": list(observed.values()), "model": model}
