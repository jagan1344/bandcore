from __future__ import annotations

import threading
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from bondcore.config import get_settings
from bondcore.db import models as m
from bondcore.db.session import session_scope
from bondcore.marketdata.freshness import classify
from bondcore.marketdata.http import ProviderUnavailable
from bondcore.marketdata.pipeline import ingest_rbi_archive, record_provider_health
from bondcore.marketdata.rbi import CAPABILITIES as RBI_CAPS, RBIClient
from bondcore.services import analytics, curves as cs, manual_import as mi

from ..deps import ApiError, get_db, get_principal, paginate, require
from ..security import Principal

router = APIRouter(prefix="/market-data", tags=["market-data"])
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
_ingest_lock = threading.Lock()


def obs_dict(o: m.MarketObservation) -> dict:
    return {
        "id": o.id, "provider": o.provider.code if o.provider else None, "bond_id": o.bond_id,
        "instrument_ref": o.instrument_ref, "observation_type": o.observation_type, "data_category": o.data_category.value,
        "observation_date": o.observation_date.isoformat(), "observation_ts": o.observation_ts.isoformat() if o.observation_ts else None,
        "settlement_date": o.settlement_date.isoformat() if o.settlement_date else None,
        "retrieved_at": o.retrieved_at.isoformat(), "original_value": o.original_value, "normalized_value": str(o.normalized_value),
        "unit": o.unit, "currency": o.currency, "validation_status": o.validation_status.value,
        "validation_messages": o.validation_messages, "source_url": o.source_url, "source_identifier": o.source_identifier,
        "raw_document_id": o.raw_document_id, "ingestion_job_id": o.ingestion_job_id, "provenance": o.provenance,
    }


def job_dict(j: m.IngestionJob) -> dict:
    return {
        "id": j.id, "provider": j.provider.code, "job_type": j.job_type, "status": j.status.value,
        "started_at": j.started_at.isoformat(), "finished_at": j.finished_at.isoformat() if j.finished_at else None,
        "documents": j.documents_fetched, "parsed": j.records_parsed, "inserted": j.records_inserted,
        "duplicates": j.duplicates, "rejected": j.rejected, "error": j.error, "parameters": j.parameters,
        "triggered_by": j.triggered_by,
    }


def provider_status(db: Session, p: m.Provider) -> dict:
    settings = get_settings()
    health = db.scalar(select(m.ProviderHealth).where(m.ProviderHealth.provider_id == p.id).order_by(m.ProviderHealth.checked_at.desc()).limit(1))
    last_ok = db.scalar(select(m.IngestionJob).where(m.IngestionJob.provider_id == p.id,
                                                     m.IngestionJob.status.in_([m.JobStatus.SUCCEEDED, m.JobStatus.PARTIAL]))
                        .order_by(m.IngestionJob.finished_at.desc()).limit(1))
    last_job = db.scalar(select(m.IngestionJob).where(m.IngestionJob.provider_id == p.id).order_by(m.IngestionJob.started_at.desc()).limit(1))
    latest_obs = db.scalar(select(func.max(m.MarketObservation.observation_date)).where(m.MarketObservation.provider_id == p.id))
    latest_retrieved = db.scalar(select(func.max(m.MarketObservation.retrieved_at)).where(m.MarketObservation.provider_id == p.id))
    n_obs = db.scalar(select(func.count(m.MarketObservation.id)).where(m.MarketObservation.provider_id == p.id))
    latest_curve = db.scalar(select(func.max(m.YieldCurve.curve_date)).where(m.YieldCurve.provider_id == p.id))
    latest_any = max([d for d in (latest_obs, latest_curve) if d], default=None)
    if p.access_mode is m.AccessMode.UNCONFIGURED:
        status = "UNCONFIGURED"
        fresh = "UNAVAILABLE"
    else:
        status = health.status.value if health else ("MANUAL" if p.access_mode is m.AccessMode.MANUAL_IMPORT else "UNKNOWN")
        fresh = classify(data_category="HISTORICAL_OBSERVED", observed_at=latest_any, provider_realtime=False,
                         expected_max_age_hours=p.expected_max_age_hours).value
    if p.code == "INTRADAY" and settings.intraday_provider:
        status = "CONFIGURED_NOT_VERIFIED"
    return {
        "code": p.code, "name": p.name, "homepage": p.homepage, "access_mode": p.access_mode.value,
        "publication_frequency": p.publication_frequency, "terms_url": p.terms_url, "terms_summary": p.terms_summary,
        "data_categories": p.data_categories, "realtime": False,
        "health": {"status": status, "checked_at": health.checked_at.isoformat() if health else None,
                   "latency_ms": health.latency_ms if health else None, "message": health.message if health else None},
        "last_successful_retrieval": last_ok.finished_at.isoformat() if last_ok and last_ok.finished_at else None,
        "last_job": job_dict(last_job) if last_job else None,
        "latest_observation_date": latest_any.isoformat() if latest_any else None,
        "latest_retrieved_at": latest_retrieved.isoformat() if latest_retrieved else None,
        "observations": n_obs, "freshness": fresh,
        "expected_max_age_hours": p.expected_max_age_hours,
    }


@router.get("/providers")
def providers(db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    return {"providers": [provider_status(db, p) for p in db.scalars(select(m.Provider).order_by(m.Provider.id)).all()],
            "intraday_note": "No authorised intraday provider is configured. BondCore shows no live prices."}


@router.post("/providers/{code}/health-check")
def health_check(code: str, db: Session = Depends(get_db, scope="function"), principal: Principal = Depends(require("ingest"))):
    p = db.scalar(select(m.Provider).where(m.Provider.code == code.upper()))
    if p is None:
        raise ApiError(404, "not_found", f"Provider {code} not found")
    if p.code == "RBI":
        s = get_settings()
        client = RBIClient(s.rbi_base_url, s.rbi_user_agent, 0.0, 20.0)
        try:
            status, latency, msg = client.health_check()
        finally:
            client.close()
    elif p.access_mode is m.AccessMode.UNCONFIGURED:
        status, latency, msg = "UNCONFIGURED", None, "No credentials configured"
    elif p.access_mode is m.AccessMode.MANUAL_IMPORT:
        status, latency, msg = "MANUAL", None, "Manual import only (automated access not permitted / not available)"
    else:
        status, latency, msg = "UP", None, "Internal model provider"
    record_provider_health(db, p.code, status, latency, msg)
    db.add(m.AuditEvent(actor=principal.name, action="provider.health_check", entity_type="provider", entity_id=p.code,
                        details={"status": status, "message": msg}))
    return {"provider": p.code, "status": status, "latency_ms": latency, "message": msg}


@router.get("/observations")
def observations(bond_id: int | None = None, observation_type: str | None = None, data_category: str | None = None,
                 validation_status: str | None = None, provider: str | None = None, date_from: date | None = None,
                 date_to: date | None = None, page: int = 1, size: int = 100, db: Session = Depends(get_db, scope="function"),
                 _: Principal = Depends(get_principal)):
    off, lim = paginate(page, size)
    stmt = select(m.MarketObservation)
    if bond_id:
        stmt = stmt.where(m.MarketObservation.bond_id == bond_id)
    if observation_type:
        stmt = stmt.where(m.MarketObservation.observation_type == observation_type)
    if data_category:
        stmt = stmt.where(m.MarketObservation.data_category == m.DataCategory(data_category))
    if validation_status:
        stmt = stmt.where(m.MarketObservation.validation_status == m.ValidationStatus(validation_status))
    if provider:
        stmt = stmt.join(m.Provider).where(m.Provider.code == provider.upper())
    if date_from:
        stmt = stmt.where(m.MarketObservation.observation_date >= date_from)
    if date_to:
        stmt = stmt.where(m.MarketObservation.observation_date <= date_to)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(m.MarketObservation.observation_date.desc(), m.MarketObservation.id.desc()).offset(off).limit(lim)).all()
    return {"total": total, "page": page, "size": size, "items": [obs_dict(o) for o in rows]}


@router.get("/jobs")
def jobs(page: int = 1, size: int = 50, db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    off, lim = paginate(page, size)
    total = db.scalar(select(func.count(m.IngestionJob.id)))
    rows = db.scalars(select(m.IngestionJob).order_by(m.IngestionJob.started_at.desc()).offset(off).limit(lim)).all()
    return {"total": total, "page": page, "size": size, "items": [job_dict(j) for j in rows]}


@router.get("/quality")
def quality(job_id: int | None = None, passed: bool | None = None, severity: str | None = None, check_name: str | None = None,
            page: int = 1, size: int = 100, db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    off, lim = paginate(page, size)
    stmt = select(m.DataQualityResult)
    if job_id:
        stmt = stmt.where(m.DataQualityResult.ingestion_job_id == job_id)
    if passed is not None:
        stmt = stmt.where(m.DataQualityResult.passed.is_(passed))
    if severity:
        stmt = stmt.where(m.DataQualityResult.severity == severity.upper())
    if check_name:
        stmt = stmt.where(m.DataQualityResult.check_name == check_name)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    summary = db.execute(select(m.DataQualityResult.check_name, m.DataQualityResult.passed, func.count())
                         .group_by(m.DataQualityResult.check_name, m.DataQualityResult.passed)).all()
    rows = db.scalars(stmt.order_by(m.DataQualityResult.passed, m.DataQualityResult.id.desc()).offset(off).limit(lim)).all()
    return {
        "total": total, "page": page, "size": size,
        "summary": [{"check_name": c, "passed": p, "count": n} for c, p, n in summary],
        "items": [{"id": r.id, "job_id": r.ingestion_job_id, "observation_id": r.observation_id, "check_name": r.check_name,
                   "severity": r.severity, "passed": r.passed, "message": r.message, "subject": r.subject,
                   "checked_at": r.checked_at.isoformat()} for r in rows],
    }


@router.get("/freshness")
def freshness(db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    rows = db.execute(select(m.Provider.code, m.MarketObservation.data_category, func.max(m.MarketObservation.observation_date),
                             func.count(m.MarketObservation.id))
                      .join(m.Provider).group_by(m.Provider.code, m.MarketObservation.data_category)).all()
    provs = {p.code: p for p in db.scalars(select(m.Provider)).all()}
    out = []
    for code, cat, latest, n in rows:
        p = provs[code]
        out.append({"provider": code, "data_category": cat.value, "latest_observation_date": latest.isoformat(), "count": n,
                    "freshness": classify(data_category=cat.value, observed_at=latest, provider_realtime=False,
                                          expected_max_age_hours=p.expected_max_age_hours).value,
                    "expected_max_age_hours": p.expected_max_age_hours})
    curve = cs.latest_curve(db)
    return {
        "as_of": datetime.now(timezone.utc).isoformat(),
        "series": out,
        "latest_curve": {"id": curve.id, "curve_date": curve.curve_date.isoformat(), "category": curve.data_category.value,
                         "freshness": classify(data_category=curve.data_category.value, observed_at=curve.curve_date,
                                               provider_realtime=False, expected_max_age_hours=8 * 24).value} if curve else None,
        "live_data": False,
        "note": "BondCore has no live feed. RBI auction data is published per auction (weekly).",
    }


class IngestRequest(BaseModel):
    mode: Literal["archive", "rss", "backfill"] = "archive"
    months: int = Field(default=1, ge=1, le=24)
    rebuild_curves: bool = True


@router.post("/ingest/rbi")
def ingest_rbi(body: IngestRequest, db: Session = Depends(get_db, scope="function"), principal: Principal = Depends(require("ingest"))):
    """archive: parse already-archived RBI files. rss/backfill: retrieve new releases from RBI first (network)."""
    if not _ingest_lock.acquire(blocking=False):
        raise ApiError(409, "ingestion_running", "Another ingestion is in progress")
    try:
        s = get_settings()
        fetch_stats = None
        if body.mode in ("rss", "backfill"):
            from bondcore.marketdata import rbi_fetch

            try:
                fetch_stats = rbi_fetch.poll_rss() if body.mode == "rss" else rbi_fetch.backfill(body.months)
                record_provider_health(db, "RBI", "UP" if not fetch_stats["errors"] else "DEGRADED", None,
                                       f"{body.mode}: fetched {fetch_stats['fetched']} documents")
            except ProviderUnavailable as exc:
                record_provider_health(db, "RBI", "DOWN", None, str(exc))
                db.add(m.AuditEvent(actor=principal.name, action="ingest.rbi_fetch", outcome="FAILED", details={"error": str(exc)}))
                db.commit()
                raise ApiError(503, "provider_unavailable", f"RBI unavailable: {exc}. Previously stored data is unchanged and keeps its original dates.")
        job = ingest_rbi_archive(db, s.data_dir, principal.name)
        curves_built = None
        if body.rebuild_curves and job.records_inserted:
            curves_built = len(cs.rebuild_model_curves(db))
        analytics.clear_cache()
        return {"job": job_dict(job), "fetch": fetch_stats, "curves_built": curves_built}
    finally:
        _ingest_lock.release()


@router.post("/import")
async def import_file(
    request: Request,
    file: UploadFile = File(...),
    layout: Literal["observations", "curve_points", "nss_params"] = Form(...),
    provider_code: Literal["CCIL", "FBIL", "MANUAL"] = Form(...),
    data_category: Literal["HISTORICAL_OBSERVED", "BENCHMARK", "DAILY_CURVE", "SYNTHETIC"] = Form(...),
    rates_in_percent: bool = Form(True),
    compounding: int = Form(0),
    source_reference: str = Form(..., min_length=5, max_length=500),
    date_format: Literal["auto", "YYYY-MM-DD", "DD-MM-YYYY", "DD/MM/YYYY", "DD-Mon-YYYY"] = Form("auto"),
    currency: str | None = Form(None, max_length=3),
    db: Session = Depends(get_db, scope="function"),
    principal: Principal = Depends(require("import")),
):
    """Import a CSV / XLSX file. Validation tiers, row accounting and the staged commit are described in
    MARKET_DATA_SOURCES.md and services/manual_import.py."""
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise ApiError(413, "file_too_large", "Maximum upload size is 5 MB")
    if compounding not in (0, 1, 2, 4, 12):
        raise ApiError(422, "invalid_request", "compounding must be 0 (continuous), 1, 2, 4 or 12")
    req = mi.ImportRequest(
        content=content, filename=file.filename or "upload.csv", layout=layout, provider_code=provider_code,
        data_category=data_category, rates_in_percent=rates_in_percent, compounding=compounding,
        source_reference=source_reference, actor=principal.name,
        request_id=getattr(request.state, "request_id", None), date_format=date_format,
        currency=(currency or "").strip() or None, content_type=file.content_type)
    out = await run_in_threadpool(mi.run_import, db, req, lambda j: job_dict(j))
    if out.body is not None:
        return out.body
    return JSONResponse(status_code=out.status, content={"error": {
        "code": out.code, "message": out.message, "details": out.details, "request_id": req.request_id}})


class SyntheticEvent(BaseModel):
    """Explicit stress-test input; stored with data_category=SYNTHETIC and never shown as market data."""
    bond_id: int
    observation_date: date
    clean_price: Decimal = Field(gt=0, lt=1000)
    note: str = Field(min_length=3, max_length=300)
