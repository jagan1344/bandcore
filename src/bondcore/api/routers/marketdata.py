from __future__ import annotations

import threading
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from bondcore.config import get_settings
from bondcore.db import models as m
from bondcore.db.session import session_scope
from bondcore.marketdata import files as fi
from bondcore.marketdata.base import ParsedObservation
from bondcore.marketdata.freshness import classify
from bondcore.marketdata.http import ProviderUnavailable
from bondcore.marketdata.pipeline import ingest_rbi_archive, record_provider_health
from bondcore.marketdata.rbi import CAPABILITIES as RBI_CAPS, RBIClient
from bondcore.services import analytics, curves as cs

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
    file: UploadFile = File(...),
    layout: Literal["observations", "curve_points", "nss_params"] = Form(...),
    provider_code: Literal["CCIL", "FBIL", "MANUAL"] = Form(...),
    data_category: Literal["HISTORICAL_OBSERVED", "BENCHMARK", "DAILY_CURVE", "SYNTHETIC"] = Form(...),
    rates_in_percent: bool = Form(True),
    compounding: int = Form(0),
    source_reference: str = Form(..., min_length=5, max_length=500),
    db: Session = Depends(get_db, scope="function"),
    principal: Principal = Depends(require("import")),
):
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise ApiError(413, "file_too_large", "Maximum upload size is 5 MB")
    if compounding not in (0, 1, 2, 4, 12):
        raise ApiError(422, "invalid_request", "compounding must be 0 (continuous), 1, 2, 4 or 12")
    try:
        rep = fi.parse_file(content, file.filename or "upload.csv", layout, rates_in_percent)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ApiError(422, "invalid_file", str(exc))
    prov = db.scalar(select(m.Provider).where(m.Provider.code == provider_code))
    job = m.IngestionJob(provider_id=prov.id, job_type=f"manual_import:{layout}", triggered_by=principal.name,
                         parameters={"filename": file.filename, "sha256": rep.sha256, "data_category": data_category,
                                     "source_reference": source_reference})
    db.add(job)
    db.flush()
    raw_dir = get_settings().data_dir / "raw" / "manual"
    raw_dir.mkdir(parents=True, exist_ok=True)
    path = raw_dir / f"{rep.sha256[:16]}_{(file.filename or 'upload').replace('/', '_')[-80:]}"
    path.write_bytes(content)
    raw = db.scalar(select(m.RawDocument).where(m.RawDocument.provider_id == prov.id, m.RawDocument.sha256 == rep.sha256))
    if raw is None:
        raw = m.RawDocument(provider_id=prov.id, source_url=f"upload:{file.filename}", source_identifier=source_reference[:120],
                            title=file.filename, retrieved_at=datetime.now(timezone.utc), sha256=rep.sha256,
                            content_type=file.content_type, storage_path=path.relative_to(get_settings().data_dir).as_posix(),
                            ingestion_job_id=job.id)
        db.add(raw)
        db.flush()
    inserted = dup = 0
    curves = []
    now = datetime.now(timezone.utc)
    for e in rep.errors:
        db.add(m.DataQualityResult(ingestion_job_id=job.id, check_name="file_row", severity="ERROR", passed=False, message=e))
    if layout == "observations":
        for rec in rep.records:
            bond = db.scalar(select(m.Bond).where((m.Bond.security_code == rec["instrument"]) | (m.Bond.isin == rec["instrument"])))
            po = ParsedObservation(provider_code=provider_code, instrument_ref=rec["instrument"], observation_type=rec["observation_type"],
                                   data_category=data_category, observation_date=rec["date"], original_value=rec["original_value"],
                                   normalized_value=rec["value"], unit=rec["unit"], source_url=f"upload:{file.filename}",
                                   retrieved_at=now, settlement_date=rec["settlement_date"])
            key = po.dedupe_key()
            if db.scalar(select(m.MarketObservation.id).where(m.MarketObservation.dedupe_key == key)):
                dup += 1
                continue
            db.add(m.MarketObservation(
                provider_id=prov.id, bond_id=bond.id if bond else None, instrument_ref=rec["instrument"],
                observation_type=rec["observation_type"], data_category=m.DataCategory(data_category),
                observation_date=rec["date"], settlement_date=rec["settlement_date"], retrieved_at=now,
                original_value=rec["original_value"][:120], normalized_value=rec["value"], unit=rec["unit"],
                validation_status=m.ValidationStatus.VALID if bond else m.ValidationStatus.WARNING,
                validation_messages=[] if bond else ["instrument not in bond master"],
                source_url=f"upload:{file.filename}", source_identifier=rec["source_reference"] or source_reference[:120],
                raw_document_id=raw.id, ingestion_job_id=job.id,
                provenance={"uploaded_by": principal.name, "declared_source": source_reference}, dedupe_key=key))
            inserted += 1
    else:
        by_date: dict[date, list] = {}
        for rec in rep.records:
            by_date.setdefault(rec.get("curve_date") or rec.get("date"), []).append(rec)
        for d, recs in sorted(by_date.items()):
            try:
                if layout == "nss_params":
                    r = recs[-1]
                    row = cs.import_curve(db, provider_code=provider_code, curve_date=d, data_category=data_category if data_category != "HISTORICAL_OBSERVED" else "BENCHMARK",
                                          curve_type="NSS", params={k: r[k] for k in ("beta0", "beta1", "beta2", "beta3", "tau1", "tau2")},
                                          points=None, compounding=compounding, source_ref=source_reference, actor=principal.name)
                else:
                    row = cs.import_curve(db, provider_code=provider_code, curve_date=d, data_category=data_category if data_category != "HISTORICAL_OBSERVED" else "BENCHMARK",
                                          curve_type="POINTS", params=None, points=[(x["tenor_years"], x["rate"]) for x in recs],
                                          compounding=compounding, source_ref=source_reference, actor=principal.name)
                curves.append(row.id)
                inserted += 1
            except (ValueError, KeyError, Exception) as exc:  # noqa: BLE001 - report per curve
                db.add(m.DataQualityResult(ingestion_job_id=job.id, check_name="curve_import", severity="ERROR", passed=False,
                                           message=f"{d}: {exc}"))
    job.documents_fetched = 1
    job.records_parsed = rep.rows_read
    job.records_inserted = inserted
    job.duplicates = dup
    job.rejected = len(rep.errors)
    job.status = m.JobStatus.SUCCEEDED if not rep.errors else (m.JobStatus.PARTIAL if inserted else m.JobStatus.FAILED)
    job.finished_at = datetime.now(timezone.utc)
    db.add(m.AuditEvent(actor=principal.name, action="market_data.import", entity_type="ingestion_job", entity_id=str(job.id),
                        details={"layout": layout, "provider": provider_code, "category": data_category, "inserted": inserted,
                                 "rejected": len(rep.errors), "sha256": rep.sha256}))
    db.flush()
    analytics.clear_cache()
    return {"job": job_dict(job), "errors": rep.errors[:200], "curves": curves}


class SyntheticEvent(BaseModel):
    """Explicit stress-test input; stored with data_category=SYNTHETIC and never shown as market data."""
    bond_id: int
    observation_date: date
    clean_price: Decimal = Field(gt=0, lt=1000)
    note: str = Field(min_length=3, max_length=300)
