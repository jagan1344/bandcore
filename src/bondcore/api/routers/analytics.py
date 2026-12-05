from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from bondcore import __version__
from bondcore.config import get_settings
from bondcore.db import models as m
from bondcore.engine.elasticity import constant_elasticity_demand
from bondcore.services import analytics as an
from bondcore.services import curves as cs

from ..deps import get_db, get_principal, paginate, require
from ..security import Principal
from .marketdata import provider_status

router = APIRouter(tags=["analytics"])


@router.get("/analytics/validation/convention")
def convention(db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    return an.cached(db, "convention", an.convention_reproduction)


@router.get("/analytics/validation/out-of-sample")
def out_of_sample(db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    return an.cached(db, "oos", an.out_of_sample_backtest)


@router.get("/analytics/elasticity")
def elasticity(db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    bt = an.cached(db, "oos", an.out_of_sample_backtest)
    return an.elasticity_from_backtest(bt)


class ElasticityScenario(BaseModel):
    reference_price: float = Field(gt=0)
    reference_quantity: float = Field(gt=0)
    elasticity: float = Field(ge=-200, le=200)
    price_min: float = Field(gt=0)
    price_max: float = Field(gt=0)
    steps: int = Field(default=21, ge=2, le=201)


@router.post("/analytics/elasticity/scenario")
def elasticity_scenario(body: ElasticityScenario, _: Principal = Depends(get_principal)):
    step = (body.price_max - body.price_min) / (body.steps - 1)
    prices = [body.price_min + i * step for i in range(body.steps)]
    return {"data_category": "SYNTHETIC", "model": "Q = Q0 * (P/P0)^E (constant elasticity)",
            "label": "Scenario demonstration with user-chosen parameters; not an estimate from market data.",
            "rows": constant_elasticity_demand(body.reference_price, body.reference_quantity, body.elasticity, prices)}


@router.get("/analytics/overview")
def overview(db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    today = date.today()
    curve = cs.latest_curve(db)
    prev_curve = None
    if curve:
        prev_curve = db.scalar(select(m.YieldCurve).where(m.YieldCurve.curve_date < curve.curve_date - timedelta(days=25),
                                                          m.YieldCurve.data_category == curve.data_category)
                               .order_by(m.YieldCurve.curve_date.desc()).limit(1))
    curve_block = None
    if curve:
        c = cs.curve_from_row(curve)
        tenors = [0.25, 1, 2, 5, 10, 30]
        curve_block = {
            "id": curve.id, "curve_date": curve.curve_date.isoformat(), "category": curve.data_category.value,
            "method": curve.method, "rmse_bp": curve.fit_rmse_bp, "n_inputs": curve.n_inputs,
            "validation_status": curve.validation_status.value,
            "grid": cs.grid_values(c),
            "key": [{"tenor": t, "zero": c.zero_rate(t), "par": c.par_yield(t, 2) if t >= 0.5 else None,
                     "change_bp": ((c.zero_rate(t) - cs.curve_from_row(prev_curve).zero_rate(t)) * 1e4) if prev_curve else None}
                    for t in tenors],
            "compare_to": {"id": prev_curve.id, "curve_date": prev_curve.curve_date.isoformat(),
                           "grid": cs.grid_values(cs.curve_from_row(prev_curve))} if prev_curve else None,
        }
    # latest auctions
    last_dates = [d for (d,) in db.execute(select(m.MarketObservation.observation_date)
                                            .where(m.MarketObservation.observation_type == "AUCTION_CUTOFF_YIELD")
                                            .distinct().order_by(m.MarketObservation.observation_date.desc()).limit(4)).all()]
    auctions = []
    if last_dates:
        rows = db.execute(select(m.MarketObservation, m.Bond).join(m.Bond, isouter=True)
                          .where(m.MarketObservation.observation_type.in_(["AUCTION_CUTOFF_YIELD", "AUCTION_CUTOFF_PRICE",
                                                                           "AUCTION_COMP_BIDS_RECEIVED_AMOUNT", "AUCTION_NOTIFIED_AMOUNT"]),
                                 m.MarketObservation.observation_date.in_(last_dates))).all()
        agg: dict = {}
        for o, b in rows:
            k = (o.observation_date, o.instrument_ref)
            d = agg.setdefault(k, {"date": o.observation_date.isoformat(), "instrument": o.instrument_ref,
                                   "bond_id": b.id if b else None, "settlement_date": o.settlement_date.isoformat() if o.settlement_date else None,
                                   "source_identifier": o.source_identifier, "source_url": o.source_url,
                                   "auction_type": (o.provenance or {}).get("auction_type")})
            d[o.observation_type] = float(o.normalized_value)
        for d in agg.values():
            if d.get("AUCTION_NOTIFIED_AMOUNT") and d.get("AUCTION_COMP_BIDS_RECEIVED_AMOUNT"):
                d["bid_to_cover"] = d["AUCTION_COMP_BIDS_RECEIVED_AMOUNT"] / d["AUCTION_NOTIFIED_AMOUNT"]
        auctions = sorted(agg.values(), key=lambda x: (x["date"], x["instrument"]), reverse=True)
    # alerts
    alerts = []
    provs = [provider_status(db, p) for p in db.scalars(select(m.Provider)).all()]
    for p in provs:
        if p["freshness"] == "STALE":
            alerts.append({"severity": "WARNING", "source": p["code"],
                           "message": f"Latest {p['code']} data ({p['latest_observation_date']}) is older than the expected publication cadence"})
        if p["health"]["status"] == "DOWN":
            alerts.append({"severity": "ERROR", "source": p["code"], "message": f"{p['code']} connector DOWN: {p['health']['message']}"})
    if curve and curve.validation_status is not m.ValidationStatus.VALID:
        alerts.append({"severity": "WARNING", "source": "CURVE", "message": "; ".join(curve.validation_messages)})
    # re-ingesting the same archive records its checks again; count each distinct failure once
    dq_fail = db.scalar(select(func.count()).select_from(
        select(m.DataQualityResult.check_name, m.DataQualityResult.subject, m.DataQualityResult.message)
        .where(m.DataQualityResult.passed.is_(False)).distinct().subquery()))
    if dq_fail:
        alerts.append({"severity": "INFO", "source": "DATA_QUALITY",
                       "message": f"{dq_fail} distinct data-quality checks did not pass (see Market Data Centre)"})
    alerts.append({"severity": "INFO", "source": "INTRADAY", "message": "No authorised intraday provider configured; no live prices are displayed."})
    recent_vals = db.execute(select(m.ValuationRequest, m.ValuationResult, m.Bond)
                             .join(m.ValuationResult).join(m.Bond, isouter=True)
                             .order_by(m.ValuationRequest.requested_at.desc()).limit(8)).all()
    bonds_live = db.scalar(select(func.count(m.Bond.id)).where(m.Bond.maturity_date > today))
    return {
        "as_of": datetime.now(timezone.utc).isoformat(),
        "engine_version": __version__,
        "curve": curve_block,
        "latest_auctions": auctions,
        "providers": provs,
        "alerts": alerts,
        "universe": {
            "live_securities": bonds_live,
            "gsec": db.scalar(select(func.count(m.Bond.id)).where(m.Bond.maturity_date > today, m.Bond.bond_type == "FIXED")),
            "tbill": db.scalar(select(func.count(m.Bond.id)).where(m.Bond.maturity_date > today, m.Bond.bond_type == "TBILL")),
            "unsupported": db.scalar(select(func.count(m.Bond.id)).where(m.Bond.maturity_date > today, m.Bond.priceable.is_(False))),
            "observations": db.scalar(select(func.count(m.MarketObservation.id))),
            "observation_range": [str(x) if x else None for x in db.execute(select(func.min(m.MarketObservation.observation_date),
                                                                                    func.max(m.MarketObservation.observation_date))).one()],
            "curves": db.scalar(select(func.count(m.YieldCurve.id))),
        },
        "recent_valuations": [{"valuation_id": res.id, "security_code": b.security_code if b else None, "method": req.method,
                               "settlement_date": req.settlement_date.isoformat(), "clean_price": str(res.clean_price) if res.clean_price is not None else None,
                               "model_yield": str(res.model_yield) if res.model_yield is not None else None,
                               "input_category": req.input_category.value, "status": res.status,
                               "requested_at": req.requested_at.isoformat(), "requested_by": req.requested_by}
                              for req, res, b in recent_vals],
    }


@router.get("/system/status")
def system_status(db: Session = Depends(get_db, scope="function"), principal: Principal = Depends(get_principal)):
    s = get_settings()
    counts = {name: db.scalar(select(func.count()).select_from(t)) for name, t in (
        ("bonds", m.Bond), ("observations", m.MarketObservation), ("raw_documents", m.RawDocument), ("curves", m.YieldCurve),
        ("valuations", m.ValuationResult), ("ingestion_jobs", m.IngestionJob), ("dq_results", m.DataQualityResult),
        ("audit_events", m.AuditEvent))}
    val_stats = db.execute(select(m.ValuationResult.status, func.count(), func.avg(m.ValuationResult.calc_ms))
                           .group_by(m.ValuationResult.status)).all()
    dq = db.execute(select(m.DataQualityResult.severity, m.DataQualityResult.passed, func.count())
                    .group_by(m.DataQualityResult.severity, m.DataQualityResult.passed)).all()
    from alembic.runtime.migration import MigrationContext

    from bondcore.db.privileges import describe_current_role

    # do not use the connection as a context manager: that would close the session's connection
    rev = MigrationContext.configure(db.connection()).get_current_revision()
    return {
        "engine_version": __version__, "environment": s.env, "database": {"revision": rev, "reachable": True,
                                                                   "role": describe_current_role(db.connection())},
        "counts": counts,
        "calculations": [{"status": st, "count": n, "avg_calc_ms": float(a) if a is not None else None} for st, n, a in val_stats],
        "data_quality": [{"severity": sv, "passed": p, "count": n} for sv, p, n in dq],
        "providers": [provider_status(db, p) for p in db.scalars(select(m.Provider)).all()],
        "intraday": {"configured": bool(s.intraday_provider), "status": "UNCONFIGURED" if not s.intraday_provider else "CONFIGURED_NOT_VERIFIED"},
        "auth": {"anonymous_read": s.allow_anonymous_read, "rate_limit_per_minute": s.rate_limit_per_minute,
                 "caller": {"name": principal.name, "role": principal.role, "can_read_audit": principal.can("read_audit")}},
    }


@router.get("/audit")
def audit(page: int = 1, size: int = 100, action: str | None = None, db: Session = Depends(get_db, scope="function"),
          _: Principal = Depends(require("read_audit"))):
    off, lim = paginate(page, size)
    stmt = select(m.AuditEvent)
    if action:
        stmt = stmt.where(m.AuditEvent.action == action)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(m.AuditEvent.ts.desc(), m.AuditEvent.id.desc()).offset(off).limit(lim)).all()
    return {"total": total, "page": page, "size": size,
            "items": [{"id": a.id, "ts": a.ts.isoformat(), "actor": a.actor, "action": a.action, "entity_type": a.entity_type,
                       "entity_id": a.entity_id, "outcome": a.outcome, "details": a.details, "client_ip": a.client_ip} for a in rows]}
