"""Ingestion pipeline for archived RBI auction press releases.

Workflow (each step is visible in ingestion_jobs / data_quality_results):
 1. read the archive manifest and verify each file's SHA-256
 2. register the raw document (provenance)
 3. parse notices (settlement dates, maturities) and full results
 4. schema / missing-value / range validation
 5. identifier normalisation (security code, maturity) and bond-master upsert
 6. timestamp normalisation (publication date, settlement date)
 7. engine cross-check of published yield vs yield recomputed from price
 8. outlier check vs the previous observation of the same security
 9. duplicate detection (deterministic dedupe key)
10. persistence of observations with full provenance
11. audit event
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from bondcore.db import models as m
from bondcore.engine.instruments import BondType
from bondcore.logging_setup import get_logger
from bondcore.services.bonds import get_or_create_issuer, to_engine

from . import rbi, validation as v
from .base import ParsedObservation
from .providers import PERMISSIONS, PROVIDERS
from .rbi_fetch import load_manifest

log = get_logger("bondcore.pipeline")

YIELD_CROSS_CHECK_TOL_BP = 0.5  # RBI publishes YTM to 4 dp of a percent (0.01 bp); 0.5 bp allows for rounding


def ensure_reference_data(session: Session) -> dict[str, m.Provider]:
    out = {}
    for p in PROVIDERS:
        row = session.scalar(select(m.Provider).where(m.Provider.code == p["code"]))
        if row is None:
            row = m.Provider(code=p["code"])
            session.add(row)
        for k, val in p.items():
            if k == "access_mode":
                val = m.AccessMode(val)
            setattr(row, k, val)
        out[p["code"]] = row
    for role, perms in PERMISSIONS.items():
        for perm in perms:
            exists = session.scalar(
                select(m.RolePermission).where(m.RolePermission.role == m.Role(role), m.RolePermission.permission == perm)
            )
            if not exists:
                session.add(m.RolePermission(role=m.Role(role), permission=perm))
    session.flush()
    return out


@dataclass
class JobStats:
    documents: int = 0
    parsed: int = 0
    inserted: int = 0
    duplicates: int = 0
    rejected: int = 0
    warnings: int = 0
    bonds_created: int = 0
    errors: list[str] = field(default_factory=list)


def normalize_security_name(raw: str) -> tuple[str, bool]:
    """Strip footnote markers (e.g. '6.20% GS 2029*'). Returns (name, had_footnote)."""
    name = re.sub(r"\s+", " ", raw).strip()
    stripped = name.rstrip("*#@$^ ").strip()
    return stripped, stripped != name


def canonical_new_issue(name: str, cutoff_ytm_pct: Decimal | None) -> str | None:
    """'New GS 2056' auctioned at a cut-off yield of 7.6300% becomes '7.63% GS 2056': for a new
    issue RBI sets the coupon equal to the cut-off yield and issues at par."""
    if not name.lower().startswith("new ") or cutoff_ytm_pct is None:
        return None
    return f"{cutoff_ytm_pct.quantize(Decimal('0.01'))}% {name[4:].strip()}"


def _security_code_tbill(maturity: date) -> str:
    return f"T-Bill {maturity.isoformat()}"


def _upsert_gsec(session, provider, name: str, maturity: date | None, source_url: str,
                 is_new_issue: bool, settlement: date | None, stats: JobStats) -> m.Bond | None:
    sn = rbi.parse_security_name(name)
    code = sn.raw
    row = session.scalar(select(m.Bond).where(m.Bond.security_code == code))
    if row is not None:
        if is_new_issue and row.issue_date is None and settlement:
            row.issue_date = settlement
        return row
    if maturity is None:
        return None
    issuer = get_or_create_issuer(session, "Government of India")
    priceable = sn.kind == "FIXED"
    if sn.maturity_year and maturity.year != sn.maturity_year:
        stats.errors.append(f"{name}: maturity {maturity} inconsistent with name")
        return None
    row = m.Bond(
        security_code=code,
        name=f"{code} (Government of India dated security{' - Sovereign Green Bond' if sn.green else ''})",
        issuer=issuer,
        bond_type="FIXED" if sn.kind == "FIXED" else sn.kind,
        coupon_rate=(sn.coupon_pct or Decimal(0)) / Decimal(100),
        frequency=2,
        issue_date=settlement if is_new_issue else None,
        maturity_date=maturity,
        day_count="30E/360",
        business_day_convention="UNADJUSTED",
        calendar="WEEKENDS_ONLY",
        yield_convention="COMPOUNDED",
        settlement_days=1,
        priceable=priceable,
        notes=None if priceable else f"{sn.kind} securities are not supported by the pricing engine",
        source_provider_id=provider.id,
        source_url=source_url,
    )
    session.add(row)
    session.flush()
    stats.bonds_created += 1
    return row


def _upsert_tbill(session, provider, maturity: date, settlement: date, source_url: str, stats: JobStats) -> m.Bond:
    code = _security_code_tbill(maturity)
    row = session.scalar(select(m.Bond).where(m.Bond.security_code == code))
    if row is not None:
        if row.issue_date is None or settlement < row.issue_date:
            row.issue_date = settlement
        return row
    issuer = get_or_create_issuer(session, "Government of India")
    row = m.Bond(
        security_code=code,
        name=f"Government of India Treasury Bill maturing {maturity:%d %b %Y}",
        issuer=issuer,
        bond_type="TBILL",
        coupon_rate=Decimal(0),
        frequency=0,
        issue_date=settlement,
        maturity_date=maturity,
        day_count="ACT/365F",
        yield_convention="MONEY_MARKET",
        settlement_days=1,
        priceable=True,
        source_provider_id=provider.id,
        source_url=source_url,
    )
    session.add(row)
    session.flush()
    stats.bonds_created += 1
    return row


OBS_SPECS = [
    # (observation_type, attribute / values key, unit, kind) kind: price|yield|amount|count
    ("AUCTION_CUTOFF_PRICE", "cutoff_price", "INR per 100 face, clean", "price"),
    ("AUCTION_CUTOFF_YIELD", "cutoff_ytm_pct", "decimal yield (RBI convention)", "yield"),
    ("AUCTION_WAP", "wap", "INR per 100 face, clean", "price"),
    ("AUCTION_WAY", "way_pct", "decimal yield (RBI convention)", "yield"),
    ("AUCTION_NOTIFIED_AMOUNT", "notified_amount_cr", "INR crore", "amount"),
    ("AUCTION_COMP_BIDS_RECEIVED_AMOUNT", "comp_bids_received_amount_cr", "INR crore", "amount"),
    ("AUCTION_COMP_BIDS_RECEIVED_NUMBER", "comp_bids_received_number", "count", "count"),
    ("AUCTION_COMP_BIDS_ACCEPTED_AMOUNT", "comp_bids_accepted_amount_cr", "INR crore", "amount"),
    ("AUCTION_NONCOMP_ACCEPTED_AMOUNT", "noncomp_bids_accepted_amount_cr", "INR crore", "amount"),
]


def _value(sec: rbi.ResultSecurity, key: str):
    if hasattr(sec, key) and key not in ("values", "raw_cells", "name"):
        return getattr(sec, key)
    return sec.values.get(key)


def ingest_rbi_archive(session: Session, data_dir: Path, triggered_by: str = "system") -> m.IngestionJob:
    providers = ensure_reference_data(session)
    provider = providers["RBI"]
    job = m.IngestionJob(provider_id=provider.id, job_type="rbi_auction_archive", parameters={"data_dir": "data/raw/rbi"},
                         triggered_by=triggered_by, status=m.JobStatus.RUNNING)
    session.add(job)
    session.flush()
    stats = JobStats()
    manifest = load_manifest(data_dir)
    notices: dict[tuple[str, date], rbi.AuctionNotice] = {}
    results: list[tuple[rbi.AuctionResult, dict, m.RawDocument]] = []
    dq_rows: list[m.DataQualityResult] = []

    def dq(res: v.CheckResult, obs_id=None):
        dq_rows.append(m.DataQualityResult(ingestion_job_id=job.id, observation_id=obs_id, check_name=res.check_name,
                                           severity=res.severity, passed=res.passed, message=res.message, subject=res.subject))
        if not res.passed and res.severity == v.WARNING:
            stats.warnings += 1

    # ---- 1-3: documents, provenance, parse
    for prid in sorted(manifest):
        rec = manifest[prid]
        path = data_dir / rec["path"]
        if not path.exists():
            dq(v.CheckResult("raw_document", v.ERROR, False, f"archived file missing: {rec['path']}", f"prid {prid}"))
            continue
        content = rbi.read_raw(path)
        sha = hashlib.sha256(content).hexdigest()
        if sha != rec["sha256"]:
            dq(v.CheckResult("raw_document", v.ERROR, False, "SHA-256 mismatch (file altered after retrieval)", f"prid {prid}"))
            continue
        stats.documents += 1
        raw = session.scalar(select(m.RawDocument).where(m.RawDocument.provider_id == provider.id, m.RawDocument.sha256 == sha))
        if raw is None:
            raw = m.RawDocument(provider_id=provider.id, source_url=rec["url"], source_identifier=rec.get("source_identifier"),
                                title=rec["title"], published_date=date.fromisoformat(rec["published_date"]) if rec.get("published_date") else None,
                                retrieved_at=datetime.fromisoformat(rec["retrieved_at"]), sha256=sha, content_type="text/html",
                                storage_path=rec["path"], ingestion_job_id=job.id)
            session.add(raw)
            session.flush()
        markup = content.decode("utf8", errors="replace")
        meta = rbi.release_meta(markup, prid, rec["url"])
        cat = rec["category"]
        if cat == "GSEC_NOTICE":
            n = rbi.parse_gsec_notice(markup, meta)
            if n.auction_date:
                notices[("GSEC", n.auction_date)] = n
            else:
                dq(v.CheckResult("parse_notice", v.WARNING, False, "auction date not found", f"prid {prid}"))
        elif cat == "TBILL_NOTICE":
            n = rbi.parse_tbill_notice(markup, meta)
            if n.auction_date:
                notices[("TBILL", n.auction_date)] = n
            else:
                dq(v.CheckResult("parse_notice", v.WARNING, False, "auction date not found", f"prid {prid}"))
        elif cat in ("GSEC_RESULT", "TBILL_RESULT"):
            kind = "GSEC" if cat == "GSEC_RESULT" else "TBILL"
            r = rbi.parse_full_result(markup, meta, kind)
            if not r.securities:
                dq(v.CheckResult("parse_result", v.ERROR, False, "no securities parsed from result table", f"prid {prid}"))
                continue
            results.append((r, rec, raw))

    # ---- 4-10: observations
    seen_names: set[str] = {b for (b,) in session.execute(select(m.Bond.security_code)).all()}
    last_yield: dict[str, tuple[Decimal, date]] = {}
    for r, rec, raw in sorted(results, key=lambda x: (x[0].meta.pr_date or date.min, x[0].meta.prid)):
        auction_date = r.meta.pr_date
        notice = notices.get((r.kind, auction_date)) if auction_date else None
        settlement = notice.settlement_date if notice else None
        for sec in r.securities:
            subject = f"{sec.name} @ {auction_date}"
            stats.parsed += 1
            sres = v.check_settlement_known(settlement, subject)
            dq(sres)
            bond_row = None
            eng = None
            if r.kind == "GSEC":
                clean_name, footnote = normalize_security_name(sec.name)
                if footnote:
                    dq(v.CheckResult("footnote", v.INFO, True, "security name carries a footnote marker in the source; see press release", subject))
                maturity = None
                if notice:
                    for ns in notice.securities:
                        if normalize_security_name(ns.name)[0] == clean_name:
                            maturity = ns.maturity_date
                    if maturity is None:
                        sn = rbi.parse_security_name(clean_name)
                        cands = [ns for ns in notice.securities if ns.maturity_date and sn.maturity_year == ns.maturity_date.year]
                        if len(cands) == 1:
                            maturity = cands[0].maturity_date
                canonical = canonical_new_issue(clean_name, sec.cutoff_ytm_pct)
                is_new = canonical is not None
                if is_new:
                    exact = sec.cutoff_ytm_pct == sec.cutoff_ytm_pct.quantize(Decimal("0.01"))
                    dq(v.CheckResult("new_issue_coupon", v.INFO if exact else v.WARNING, exact,
                                     f"new issue: coupon set to cut-off yield {sec.cutoff_ytm_pct}% -> {canonical}"
                                     + ("" if exact else " (cut-off yield has more than 2 decimals; coupon rounded)"), subject))
                    if sec.cutoff_price != Decimal("100.00"):
                        dq(v.CheckResult("new_issue_price", v.WARNING, False, f"new issue cut-off price {sec.cutoff_price} is not par", subject))
                bond_row = _upsert_gsec(session, provider, canonical or clean_name, maturity, rec["url"], is_new, settlement, stats)
                if bond_row is None:
                    dq(v.CheckResult("bond_master", v.WARNING, False, "maturity date unavailable; observation stored without bond link", subject))
            else:
                tenor = int(sec.name.split("-")[0]) if sec.name.split("-")[0].isdigit() else None
                if settlement and tenor and sec.cutoff_price is not None:
                    bond_row = _upsert_tbill(session, provider, rbi.tbill_maturity(settlement, tenor), settlement, rec["url"], stats)
            if bond_row is not None:
                seen_names.add(bond_row.security_code)
                if bond_row.priceable:
                    eng = to_engine(bond_row)

            # engine cross-check (price -> yield) against the published YTM
            cross_diff = None
            if eng is not None and settlement and sec.cutoff_price is not None and sec.cutoff_ytm_pct is not None:
                res, cross_diff = v.cross_check_yield(eng, settlement, sec.cutoff_price, sec.cutoff_ytm_pct / 100,
                                                      YIELD_CROSS_CHECK_TOL_BP, subject)
                dq(res)

            for obs_type, key, unit, kind in OBS_SPECS:
                val = _value(sec, key)
                raw_txt = sec.raw.get(key) or (str(val) if val is not None else "")
                pres = v.check_present(obs_type, val, subject)
                if not pres.passed and sec.raw.get(key, "").strip() in ("-", "NIL", ""):
                    pres.message += f" (source shows '{sec.raw.get(key, '').strip() or 'blank'}': no competitive bids accepted / not applicable)"
                if not pres.passed:
                    if obs_type in ("AUCTION_CUTOFF_PRICE", "AUCTION_CUTOFF_YIELD"):
                        dq(pres)
                        stats.rejected += 1
                    continue
                norm = val / 100 if kind == "yield" else val
                status = m.ValidationStatus.VALID
                msgs = []
                rng = v.check_range(obs_type, norm, subject)
                if not rng.passed:
                    dq(rng)
                    status = m.ValidationStatus.REJECTED
                    msgs.append(rng.message)
                if obs_type == "AUCTION_CUTOFF_PRICE" and r.kind == "TBILL":
                    tb = v.check_tbill_price(norm, subject)
                    if not tb.passed:
                        dq(tb)
                        status = m.ValidationStatus.REJECTED
                        msgs.append(tb.message)
                if obs_type == "AUCTION_CUTOFF_YIELD":
                    prev = last_yield.get(bond_row.security_code) if bond_row else None
                    jr = v.check_jump(prev[0] if prev else None, prev[1] if prev else None, norm, auction_date, 60, subject)
                    dq(jr)
                    if not jr.passed and status is m.ValidationStatus.VALID:
                        status = m.ValidationStatus.WARNING
                        msgs.append(jr.message)
                    if cross_diff is not None and abs(cross_diff) > YIELD_CROSS_CHECK_TOL_BP and status is m.ValidationStatus.VALID:
                        status = m.ValidationStatus.WARNING
                        msgs.append(f"engine/RBI yield difference {cross_diff:+.3f}bp")
                    if bond_row is not None:
                        last_yield[bond_row.security_code] = (norm, auction_date)
                if settlement is None and status is m.ValidationStatus.VALID:
                    status = m.ValidationStatus.WARNING
                    msgs.append("settlement date unknown")

                po = ParsedObservation(
                    provider_code="RBI", instrument_ref=sec.name, observation_type=obs_type,
                    data_category="HISTORICAL_OBSERVED", observation_date=auction_date, original_value=raw_txt,
                    normalized_value=norm, unit=unit, source_url=rec["url"],
                    retrieved_at=datetime.fromisoformat(rec["retrieved_at"]), settlement_date=settlement,
                    source_identifier=rec.get("source_identifier"), raw_sha256=raw.sha256,
                )
                key_ = po.dedupe_key()
                if session.scalar(select(m.MarketObservation.id).where(m.MarketObservation.dedupe_key == key_)):
                    stats.duplicates += 1
                    continue
                session.add(m.MarketObservation(
                    provider_id=provider.id, bond_id=bond_row.id if bond_row else None, instrument_ref=sec.name,
                    observation_type=obs_type, data_category=m.DataCategory.HISTORICAL_OBSERVED,
                    observation_date=auction_date, observation_ts=None, settlement_date=settlement,
                    retrieved_at=po.retrieved_at, original_value=raw_txt[:120], normalized_value=norm, unit=unit,
                    currency="INR" if kind in ("price", "amount") else None, validation_status=status,
                    validation_messages=msgs, source_url=rec["url"], source_identifier=rec.get("source_identifier"),
                    raw_document_id=raw.id, ingestion_job_id=job.id,
                    provenance={"press_release": rec.get("source_identifier"), "prid": rec["prid"], "title": rec["title"],
                                "auction_type": r.kind, "notice_prid": notice.meta.prid if notice else None,
                                "acknowledgement": "Source: Reserve Bank of India"},
                    dedupe_key=key_,
                ))
                stats.inserted += 1
    session.flush()
    session.add_all(dq_rows)
    job.documents_fetched = stats.documents
    job.records_parsed = stats.parsed
    job.records_inserted = stats.inserted
    job.duplicates = stats.duplicates
    job.rejected = stats.rejected
    job.finished_at = datetime.now(timezone.utc)
    job.status = m.JobStatus.SUCCEEDED if not stats.errors else m.JobStatus.PARTIAL
    job.error = "; ".join(stats.errors)[:4000] or None
    job.parameters = {**job.parameters, "bonds_created": stats.bonds_created, "warnings": stats.warnings}
    session.add(m.AuditEvent(actor=triggered_by, action="ingest.rbi_archive", entity_type="ingestion_job",
                             entity_id=str(job.id), details=json.loads(json.dumps(job.parameters | {
                                 "inserted": stats.inserted, "duplicates": stats.duplicates, "rejected": stats.rejected}))))
    session.flush()
    log.info("ingest.done", job=job.id, **{k: v_ for k, v_ in stats.__dict__.items() if k != "errors"})
    return job


def record_provider_health(session: Session, code: str, status: str, latency_ms: float | None, message: str) -> None:
    prov = session.scalar(select(m.Provider).where(m.Provider.code == code))
    if prov:
        session.add(m.ProviderHealth(provider_id=prov.id, status=m.HealthStatus(status), latency_ms=latency_ms, message=message))
