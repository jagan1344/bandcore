"""Manual file import: checks against the bond master, row classification, accounting and the staged
transaction (stages S0 to S7).

The parser (marketdata/files.py) applies every rule that needs no database. This module adds the rules
that need the bond master (matching, currency, maturity, implied yield), decides one final disposition per
data row, and stores the result:

  S0 validate   parse and check the header; no writes (a 422 and one audit event on failure)
  S1 stage file write the bytes to data/raw/manual/.staging/{uuid}.part and fsync
  S2 open       advisory lock per provider (PostgreSQL), insert the RUNNING job
  S3 savepoint  raw document, classification, inserts, data-quality rows
  S4 invariant  check the row accounting, set the job counts and status, audit event
  S5 promote    move the staging file to data/raw/manual/{sha256}{ext} (os.replace), before the commit
  S6 commit     an explicit commit; on failure everything is rolled back and a 503 is returned
  S7 respond    build the response from the committed job

A stored observation is never updated or deleted here: the importer only inserts.
"""

from __future__ import annotations

import errno
import hashlib
import os
import uuid
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from bondcore.config import get_settings
from bondcore.db import models as m
from bondcore.db.session import get_sessionmaker
from bondcore.engine.errors import EngineError
from bondcore.engine.pricing import yield_from_price
from bondcore.logging_setup import get_logger
from bondcore.marketdata import files as fi
from bondcore.marketdata import import_rules as ir
from bondcore.marketdata.base import ParsedObservation
from bondcore.marketdata.import_rules import ERROR, INFO, S, WARNING, W, Issue
from bondcore.services import curves as cs
from bondcore.services.bonds import to_engine

log = get_logger("bondcore.import")

REJECTED, CONFLICT, DUP_FILE, DUP_STORED, INS_VALID, INS_WARN = (
    "rejected", "conflict", "duplicate_in_file", "duplicate_stored", "inserted_valid", "inserted_warning")
PARTITION = (REJECTED, CONFLICT, DUP_FILE, DUP_STORED, INS_VALID, INS_WARN)
ENGINE_TYPES = ("FIXED", "TBILL", "ZERO")
_GROUP_CODES = ("duplicate_conflict_in_file", "curve_withheld_conflict")  # written once per conflict group


@dataclass
class ImportRequest:
    content: bytes
    filename: str
    layout: str
    provider_code: str
    data_category: str
    rates_in_percent: bool
    compounding: int
    source_reference: str
    actor: str
    request_id: str | None = None
    date_format: str = "auto"
    currency: str | None = None  # declared on the upload form
    content_type: str | None = None


@dataclass
class Outcome:
    status: int
    body: dict | None = None  # success body
    code: str | None = None  # error envelope fields
    message: str | None = None
    details: dict = field(default_factory=dict)


class InvariantError(RuntimeError):
    pass


# --------------------------------------------------------------------------- test hooks (no-ops in normal use)
def _fault(stage: str) -> None:
    """Fault-injection point; tests replace it to fail a given stage."""


def _classify_hook(dispositions: dict) -> dict:
    """Tests replace this to break the accounting on purpose (matrix H3 / J8)."""
    return dispositions


def _job_parameters_hook(params: dict) -> dict:
    """Tests replace this to mark a job (matrix J11: a database trigger fails the commit)."""
    return params


USE_ADVISORY_LOCK = True  # matrix J7 turns it off to prove the fallback


def _write_staging(path: Path, content: bytes) -> None:
    with open(path, "wb") as fh:
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())


def _promote(src: Path, dst: Path) -> None:
    os.replace(src, dst)  # atomic on the same volume


def _fresh_session() -> Session:
    return get_sessionmaker()()


# --------------------------------------------------------------------------- helpers
def _now() -> datetime:
    return datetime.now(timezone.utc)


def _unlink(path: Path | None) -> None:
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:  # pragma: no cover - reported, never fatal
            log.error("import.cleanup_failed", path=path.name, error=type(exc).__name__)


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def raw_manual_dir() -> Path:
    return get_settings().data_dir / "raw" / "manual"


def _ext(filename: str) -> str:
    name = filename.lower()
    for ext in (".xlsx", ".xlsm", ".csv", ".txt"):
        if name.endswith(ext):
            return ext
    return ".bin"


def _base_parameters(req: ImportRequest, sha256: str, settings) -> dict:
    return {
        "filename": req.filename, "sha256": sha256, "data_category": req.data_category,
        "source_reference": req.source_reference, "date_format": req.date_format, "currency": req.currency,
        "rates_in_percent": req.rates_in_percent, "compounding": req.compounding, "request_id": req.request_id,
        "thresholds": ir.thresholds_snapshot(settings, req.provider_code),
    }


def _audit_fresh(req: ImportRequest, action: str, outcome: str, details: dict) -> None:
    """Write one audit event in its own short transaction. A failure is logged, never raised."""
    try:
        s = _fresh_session()
        try:
            s.add(m.AuditEvent(actor=req.actor, action=action, entity_type="upload", entity_id=None, outcome=outcome,
                               details={"request_id": req.request_id, "provider": req.provider_code, "layout": req.layout,
                                        "filename": ir.short_filename(req.filename), **details}))
            s.commit()
        finally:
            s.close()
    except Exception as exc:  # noqa: BLE001
        log.error("import.audit_failed", request_id=req.request_id, error=type(exc).__name__)


def _record_failure(req: ImportRequest, sha256: str, stage: str, error: str, settings) -> int | None:
    """FAILED job and audit event in a fresh session (the request's transaction was rolled back)."""
    try:
        s = _fresh_session()
        try:
            prov = s.scalar(select(m.Provider).where(m.Provider.code == req.provider_code))
            params = {**_base_parameters(req, sha256, settings), "failed_stage": stage}
            job = m.IngestionJob(provider_id=prov.id, job_type=f"manual_import:{req.layout}", triggered_by=req.actor,
                                 parameters=params, status=m.JobStatus.FAILED, finished_at=_now(), error=error)
            s.add(job)
            s.flush()
            s.add(m.AuditEvent(actor=req.actor, action="market_data.import", entity_type="ingestion_job",
                               entity_id=str(job.id), outcome="FAILED",
                               details={"stage": stage, "error": error, "request_id": req.request_id, "sha256": sha256}))
            s.commit()
            return job.id
        finally:
            s.close()
    except Exception as exc:  # noqa: BLE001
        log.error("import.failure_record_failed", request_id=req.request_id, stage=stage, error=type(exc).__name__)
        return None


def _final_referenced(storage_path: str) -> bool:
    try:
        s = _fresh_session()
        try:
            return s.scalar(select(func.count()).select_from(m.RawDocument)
                            .where(m.RawDocument.storage_path == storage_path)) > 0
        finally:
            s.close()
    except Exception:  # noqa: BLE001 - if unsure, keep the file
        return True


# --------------------------------------------------------------------------- checks against the bond master
def _bond_class(bond: m.Bond | None) -> str:
    if bond is None:
        return "UNKNOWN"
    return bond.bond_type if bond.bond_type in ENGINE_TYPES else "OTHER"


def validate_with_master(db: Session, rep: fi.ImportReport, req: ImportRequest, settings) -> None:
    """Matching, currency, maturity / issue date, yield domain and price rules that need the bond master.
    Adds issues to the rows; never writes."""
    if rep.layout != "observations":
        return
    bonds = db.scalars(select(m.Bond)).all()
    by_isin = {b.isin: b for b in bonds if b.isin}
    by_name = {ir.normalise_name(b.security_code): b for b in bonds}
    policy = settings.import_unmatched_policy
    for row in rep.rows:
        d = row.data
        if d.get("instrument") is None or row.rejected:
            d["bond"] = None  # already rejected by the parser: it leaves the pipeline there
            continue
        b_isin = by_isin.get(d["isin"]) if d.get("isin") else None
        b_name = by_name.get(ir.normalise_name(d["name"])) if d.get("name") else None
        if b_isin is not None and b_name is not None and b_isin.id != b_name.id:
            row.add("isin", "identifier_conflict", S, ERROR,
                    f"isin {d['isin']} is bond '{b_isin.security_code}' but instrument '{d['name']}' is bond "
                    f"'{b_name.security_code}'")
            d["bond"] = None
            continue
        bond = b_isin or b_name
        d["bond"] = bond
        d["matched_by"] = "isin" if b_isin is not None else ("security_code" if b_name is not None else None)
        if bond is None:
            if policy == "reject":
                row.add("instrument", "instrument_not_in_bond_master", S, ERROR,
                        f"'{d['instrument']}' is not in the bond master (BONDCORE_IMPORT_UNMATCHED_POLICY=reject)")
            else:
                row.add("instrument", "instrument_not_in_bond_master", W, WARNING,
                        f"'{d['instrument']}' is not in the bond master; stored unmatched")
        kind = d.get("kind")
        # currency (monetary kinds only)
        if kind in ir.MONETARY_KINDS:
            explicit, source = (d["currency"], "row") if d.get("currency") else (req.currency, "upload_form") if req.currency else (None, None)
            if explicit and bond is not None and bond.currency and explicit != bond.currency:
                row.add("currency", "currency_mismatch", S, ERROR,
                        f"currency {explicit} ({source}) differs from the bond master currency {bond.currency}")
            elif explicit:
                d["currency"], d["currency_source"] = explicit, source
            elif bond is not None and bond.currency:
                d["currency"], d["currency_source"] = bond.currency, "bond_master"
            elif req.provider_code in ir.PROVIDER_CURRENCY:
                d["currency"], d["currency_source"] = ir.PROVIDER_CURRENCY[req.provider_code], f"provider_default:{req.provider_code}"
            else:
                row.add("currency", "currency_unresolved", S, ERROR,
                        "no currency: add a currency column or declare the currency on the upload "
                        f"({d['instrument']} is not in the bond master and {req.provider_code} has no documented currency)")
        else:
            d["currency"], d["currency_source"] = None, "not_applicable"
        value = d.get("value")
        if kind == ir.YIELD and value is not None:
            # y > -f: the matched bond's coupon frequency, else the unit text (s.a. = 2), else 1 (the strictest form)
            f = bond.frequency if bond is not None and bond.frequency in (1, 2, 4, 12) else (d.get("frequency_from_unit") or 1)
            d["yield_frequency"] = f
            if value <= -f:
                row.add("value", "yield_domain", S, ERROR,
                        f"yield {d['original_value']} is at or below -{f * 100}%: (1 + y/{f}) must stay above zero")
        if bond is None:
            continue
        obs_date = d.get("date")
        if obs_date is not None:
            if obs_date > bond.maturity_date:
                row.add("date", "after_maturity", S, ERROR, f"{obs_date} is after the bond's maturity date {bond.maturity_date}")
            elif bond.issue_date and obs_date < bond.issue_date:
                row.add("date", "before_issue_date", W, WARNING,
                        f"{obs_date} is before the bond's issue date {bond.issue_date} (when-issued?)")
        if value is None or kind is None:
            continue
        if kind not in ir.PRICE_KINDS or value <= 0 or row.rejected:
            continue
        cls = _bond_class(bond)
        implied = None
        if kind == ir.CLEAN_PRICE:
            if bond.priceable and cls in ENGINE_TYPES:
                settle = d.get("settlement_date") or obs_date
                try:
                    implied = yield_from_price(to_engine(bond), settle, value).ytm
                    d["implied_yield"] = str(implied)
                    msg = ir.yield_band_issue(implied, settings)
                    if msg:
                        row.add("value", "implied_yield_band", W, WARNING, f"implied yield from price {value.normalize():f}: {msg}")
                except (EngineError, ValueError, ArithmeticError) as exc:
                    row.add("value", "implied_yield_unsolved", W, WARNING,
                            f"the engine could not solve a yield from price {value.normalize():f}: {exc}")
            else:
                why = f"{bond.bond_type} not modelled" if cls == "OTHER" else "bond not priceable by BondCore"
                row.add("value", "implied_yield_skipped", W, INFO, f"implied-yield check skipped: {why}")
        if cls in ("TBILL", "ZERO") and value > bond.redemption:
            extra = f"; implied yield {ir.pct(implied)}" if implied is not None else ""
            row.add("value", "above_redemption", W, WARNING,
                    f"price {value.normalize():f} is above the redemption amount {bond.redemption.normalize():f}{extra}")
        if implied is None:
            msg = ir.price_band_issue(value, cls if cls in ENGINE_TYPES else "OTHER", settings)
            if msg:
                row.add("value", "price_band", W, WARNING, msg)
    rep.refresh()


# --------------------------------------------------------------------------- classification
def _dedupe_key(req: ImportRequest, d: dict) -> str:
    return ParsedObservation(provider_code=req.provider_code, instrument_ref=d["instrument"],
                             observation_type=d["observation_type"], data_category=req.data_category,
                             observation_date=d["date"], original_value=d["original_value"], normalized_value=d["value"],
                             unit=d["unit"], source_url="", retrieved_at=_now(),
                             settlement_date=d["settlement_date"]).dedupe_key()


def _row_ref(r: fi.Row, sheet: str | None, value) -> dict:
    return {"row": r.row, "sheet": sheet, "cells": r.cells, "normalized_value": None if value is None else str(value)}


def _stored_ref(o: m.MarketObservation) -> dict:
    return {"observation_id": o.id, "original_value": o.original_value, "normalized_value": str(o.normalized_value),
            "ingestion_job_id": o.ingestion_job_id, "raw_document_id": o.raw_document_id}


def classify_observations(db: Session, rep: fi.ImportReport, req: ImportRequest):
    """Final disposition for every data row. Returns (dispositions {row: kind}, keys {row: dedupe_key},
    conflicts [records], group_issues [Issue], duplicate rows [(Row, stored obs or None)])."""
    disp: dict[int, str] = {}
    keys: dict[int, str] = {}
    groups: dict[str, list[fi.Row]] = {}
    for r in rep.rows:
        if r.rejected:
            disp[r.row] = REJECTED
            continue
        k = _dedupe_key(req, r.data)
        keys[r.row] = k
        groups.setdefault(k, []).append(r)
    stored: dict[str, m.MarketObservation] = {}
    klist = list(groups)
    for i in range(0, len(klist), 500):
        for o in db.scalars(select(m.MarketObservation).where(m.MarketObservation.dedupe_key.in_(klist[i:i + 500]))):
            stored[o.dedupe_key] = o
    conflicts, group_issues, dups = [], [], []
    for k, rows in groups.items():
        first = rows[0]
        subject = (f"{first.data['instrument']} | {first.data['observation_type']} | {first.data['date']} | "
                   f"{first.data['settlement_date'] or '-'}")
        st = stored.get(k)
        values = {r.data["value"] for r in rows}
        if len(values) > 1:
            for r in rows:
                disp[r.row] = CONFLICT
            listing = "; ".join(f"row {r.row}: '{r.data['original_value']}' = {r.data['value']}" for r in rows)
            stored_txt = (f"; also stored as observation {st.id}: '{st.original_value}' = {st.normalized_value} "
                          "(left unchanged)") if st is not None else ""
            msg = f"conflicting values in this file for {subject}: {listing}{stored_txt}. None of these rows were stored."
            group_issues.append(Issue(first.row, "value", "duplicate_conflict_in_file", S, ERROR, msg))
            for r in rows:
                r.add("value", "duplicate_conflict_in_file", S, ERROR, msg)
            conflicts.append({"key": subject, "kind": "in_file", "stored": _stored_ref(st) if st is not None else None,
                              "rows": [_row_ref(r, rep.sheet, r.data["value"]) for r in rows]})
            continue
        if st is not None:
            if st.normalized_value == first.data["value"]:
                disp[first.row] = DUP_STORED
                dups.append((first, st))
                for r in rows[1:]:
                    disp[r.row] = DUP_FILE
                    dups.append((r, None))
            else:
                for r in rows:
                    disp[r.row] = CONFLICT
                    r.add("value", "duplicate_conflict_stored", S, ERROR,
                          f"{subject} is already stored as observation {st.id} with '{st.original_value}' = "
                          f"{st.normalized_value} (job {st.ingestion_job_id}, {st.source_url}); row {r.row}"
                          f"{' sheet ' + rep.sheet if rep.sheet else ''} has '{r.data['original_value']}' = "
                          f"{r.data['value']}. The stored value is unchanged; this row was not stored.")
                conflicts.append({"key": subject, "kind": "stored", "stored": _stored_ref(st),
                                  "rows": [_row_ref(r, rep.sheet, r.data["value"]) for r in rows]})
            continue
        disp[first.row] = INS_WARN if first.warned else INS_VALID
        for r in rows[1:]:
            disp[r.row] = DUP_FILE
            dups.append((r, None))
    return disp, keys, conflicts, group_issues, dups


def classify_curves(rep: fi.ImportReport):
    """Group curve rows by date. Returns (dispositions so far, {date: [rows to build]}, conflicts, group issues,
    duplicate rows). Rows of a buildable date get their final disposition after import_curve."""
    disp: dict[int, str] = {}
    by_date: dict = {}
    for r in rep.rows:
        if r.rejected:
            disp[r.row] = REJECTED
            continue
        d = r.data.get("curve_date") or r.data.get("date")
        by_date.setdefault(d, []).append(r)
    build, conflicts, group_issues, dups = {}, [], [], []
    for d, rows in sorted(by_date.items()):
        if rep.layout == "nss_params":
            sig = lambda r: tuple(r.data[k + "_decimal"] for k in fi.ALIASES)  # noqa: E731
            sub = {(): rows}
        else:
            sig = lambda r: r.data["rate_decimal"]  # noqa: E731
            sub = {}
            for r in rows:
                sub.setdefault(Decimal(repr(r.data["tenor_years"])), []).append(r)
        bad = [g for g in sub.values() if len({sig(r) for r in g}) > 1]
        if bad:
            listing = "; ".join(f"row {r.row}: {', '.join(f'{k}={v}' for k, v in r.cells.items())}" for g in bad for r in g)
            what = "tenor" if rep.layout == "curve_points" else "date"
            msg = f"conflicting rows for the same {what} on {d}: {listing}. No curve was built for {d}."
            group_issues.append(Issue(bad[0][0].row, None, "duplicate_conflict_in_file", S, ERROR, msg))
            bad_rows = {r.row for g in bad for r in g}
            for r in rows:
                disp[r.row] = CONFLICT
                if r.row in bad_rows:
                    r.add(None, "duplicate_conflict_in_file", S, ERROR, msg)
                else:
                    r.add(None, "curve_withheld_conflict", S, ERROR,
                          f"no curve was built for {d} because other rows for that date conflict")
            conflicts.append({"key": f"{rep.layout} {d}", "kind": "in_file", "stored": None,
                              "rows": [_row_ref(r, rep.sheet, None) for r in rows]})
            continue
        keep = []
        for g in sub.values():
            keep.append(g[0])
            for r in g[1:]:
                disp[r.row] = DUP_FILE
                dups.append((r, None))
        build[d] = keep
    return disp, build, conflicts, group_issues, dups


# --------------------------------------------------------------------------- the import
def run_import(db: Session, req: ImportRequest, serialise) -> Outcome:
    settings = get_settings()
    # ---- S0 validate (no writes)
    try:
        allowed = ir.CATEGORIES_BY_PROVIDER.get(req.provider_code, ())
        if req.data_category not in allowed:
            raise fi.FileRejected("category_not_allowed_for_provider",
                                  f"{req.provider_code} uploads may be {', '.join(allowed)}, not {req.data_category}",
                                  {"allowed": list(allowed)})
        if req.currency:
            try:
                ir.check_currency(req.currency)
            except ir.RuleError as exc:
                raise fi.FileRejected("invalid_currency", exc.message) from exc
        rep = fi.parse_file(req.content, req.filename, req.layout, req.rates_in_percent,
                            fi.ParseOptions(provider_code=req.provider_code, date_format=req.date_format,
                                            compounding=req.compounding, settings=settings))
    except fi.FileRejected as exc:
        _audit_fresh(req, "market_data.import_rejected", "REJECTED",
                     {"code": exc.code, "message": exc.message[:500], "sha256": hashlib.sha256(req.content).hexdigest()})
        return Outcome(422, code=exc.code, message=exc.message, details=exc.details)
    sha = rep.sha256
    final_dir = raw_manual_dir()
    final_path = final_dir / f"{sha}{_ext(req.filename)}"
    storage_path = final_path.relative_to(settings.data_dir).as_posix()

    # ---- S1 stage the file
    staging = final_dir / ".staging" / f"{uuid.uuid4().hex}.part"
    try:
        staging.parent.mkdir(parents=True, exist_ok=True)
        _write_staging(staging, req.content)
        _fault("S1")
    except Exception as exc:  # noqa: BLE001
        _unlink(staging)
        _audit_fresh(req, "market_data.import_failed", "FAILED", {"stage": "S1", "error": type(exc).__name__, "sha256": sha})
        log.error("import.staging_failed", request_id=req.request_id, error=type(exc).__name__)
        if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
            return Outcome(507, code="storage_error", message="Not enough disk space to keep the uploaded file")
        return Outcome(500, code="storage_error", message="The uploaded file could not be saved (see server logs with the request id)")

    # ---- S2 open: lock, job
    try:
        prov = db.scalar(select(m.Provider).where(m.Provider.code == req.provider_code))
        if USE_ADVISORY_LOCK and db.get_bind().dialect.name == "postgresql":
            db.execute(select(func.pg_advisory_xact_lock(zlib.crc32(f"bondcore.manual_import:{req.provider_code}".encode()))))
        params = _job_parameters_hook({**_base_parameters(req, sha, settings), "sheet": rep.sheet})
        job = m.IngestionJob(provider_id=prov.id, job_type=f"manual_import:{req.layout}", triggered_by=req.actor,
                             parameters=params, documents_fetched=1)
        db.add(job)
        db.flush()
        _fault("S2")
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        _unlink(staging)
        log.error("import.open_failed", request_id=req.request_id, error=type(exc).__name__)
        jid = _record_failure(req, sha, "S2", f"{type(exc).__name__} (request {req.request_id})", settings)
        return Outcome(500, code="import_failed", message="The import could not be started; nothing was stored",
                       details={"job_id": jid})

    # ---- S3 savepoint + S4 invariant
    curves: list[int] = []
    nested = db.begin_nested()
    try:
        summary, conflicts, curves = _store(db, rep, req, job, prov, storage_path, settings)
        nested.commit()
    except Exception as exc:  # noqa: BLE001
        nested.rollback()
        stage = "S4" if isinstance(exc, InvariantError) else "S3"
        log.error("import.store_failed", request_id=req.request_id, stage=stage, error=type(exc).__name__)
        try:
            job.status = m.JobStatus.FAILED
            job.finished_at = _now()
            job.error = f"{type(exc).__name__} at {stage} (request {req.request_id})"
            job.records_parsed, job.records_inserted, job.duplicates, job.rejected = rep.rows_read, 0, 0, 0
            check = "accounting_invariant" if stage == "S4" else "database_error"
            db.add(m.DataQualityResult(ingestion_job_id=job.id, check_name=check, severity=ERROR, passed=False,
                                       message=f"import aborted at {stage}: {type(exc).__name__}; no rows were stored"))
            db.add(m.AuditEvent(actor=req.actor, action="market_data.import", entity_type="ingestion_job",
                                entity_id=str(job.id), outcome="FAILED",
                                details={"stage": stage, "error": type(exc).__name__, "request_id": req.request_id, "sha256": sha}))
            db.commit()
            jid = job.id
        except Exception as exc2:  # noqa: BLE001
            db.rollback()
            log.error("import.failed_job_write_failed", request_id=req.request_id, error=type(exc2).__name__)
            jid = _record_failure(req, sha, stage, f"{type(exc).__name__} at {stage} (request {req.request_id})", settings)
        _unlink(staging)
        return Outcome(422, code="import_failed", message=f"The import failed at stage {stage}; no rows were stored",
                       details={"job_id": jid, "stage": stage})

    # ---- S5 promote
    created_final = False
    try:
        if final_path.exists():
            _unlink(staging)
        else:
            try:
                _promote(staging, final_path)
                created_final = True
            except OSError:
                # another upload of the same bytes (another provider, so not serialised by the lock) may have
                # placed the identical file first; anything else is a real failure
                if not (final_path.is_file() and _file_sha256(final_path) == sha):
                    raise
                _unlink(staging)
        _fault("S5")
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        _unlink(staging)
        if created_final and not _final_referenced(storage_path):
            _unlink(final_path)
        log.error("import.promote_failed", request_id=req.request_id, error=type(exc).__name__)
        jid = _record_failure(req, sha, "S5", "raw file promotion failed", settings)
        return Outcome(500, code="import_failed", message="The uploaded file could not be stored; nothing was imported",
                       details={"job_id": jid})

    # ---- S6 commit
    try:
        _fault("S6")
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        if created_final and not _final_referenced(storage_path):
            _unlink(final_path)
        log.error("import.commit_failed", request_id=req.request_id, error=type(exc).__name__)
        jid = _record_failure(req, sha, "S6", "commit failed", settings)
        return Outcome(503, code="import_failed_retry",
                       message="The database did not accept the import; nothing was stored. Try again.",
                       details={"job_id": jid})

    # ---- S7 respond
    from bondcore.services import analytics

    analytics.clear_cache()
    try:
        issues = rep.all_issues()
        body = {"job": serialise(job), "errors": rep.errors[:200], "issues": [i.as_dict() for i in issues[:200]],
                "curves": curves}
    except Exception as exc:  # noqa: BLE001
        log.error("import.response_failed", request_id=req.request_id, job_id=job.id, error=type(exc).__name__)
        return Outcome(500, code="internal_error",
                       message=f"The import was stored (job {job.id}) but the response could not be built",
                       details={"job_id": job.id})
    return Outcome(200, body=body)


def _store(db: Session, rep: fi.ImportReport, req: ImportRequest, job: m.IngestionJob, prov: m.Provider,
           storage_path: str, settings) -> tuple[dict, list, list[int]]:
    """Stages S3 and S4, inside the savepoint."""
    raw = db.scalar(select(m.RawDocument).where(m.RawDocument.provider_id == prov.id, m.RawDocument.sha256 == rep.sha256))
    short = ir.short_filename(req.filename)
    if raw is None:
        title = req.filename if len(req.filename) <= ir.COLUMN_LIMITS["raw_title"] else ir.short_filename(req.filename, ir.COLUMN_LIMITS["raw_title"])
        raw = m.RawDocument(provider_id=prov.id, source_url=f"upload:{short}", source_identifier=req.source_reference[:120],
                            title=title, retrieved_at=_now(), sha256=rep.sha256,
                            content_type=(req.content_type or "")[:100] or None, storage_path=storage_path,
                            ingestion_job_id=job.id)
        db.add(raw)
        db.flush()
    validate_with_master(db, rep, req, settings)
    now = _now()
    curves: list[int] = []
    obs_by_row: dict[int, m.MarketObservation] = {}
    if rep.layout == "observations":
        disp, keys, conflicts, group_issues, dups = classify_observations(db, rep, req)
        for r in rep.rows:
            if disp.get(r.row) not in (INS_VALID, INS_WARN):
                continue
            d = r.data
            msgs = [i.message for i in r.issues if i.severity in (WARNING, INFO)]
            prov_json = {"uploaded_by": req.actor, "declared_source": req.source_reference, "row": r.row,
                         "sheet": rep.sheet, "raw_sha256": rep.sha256, "date_format": req.date_format,
                         "currency_source": d.get("currency_source"), "matched_by": d.get("matched_by")}
            if d.get("isin"):
                prov_json["supplied_isin"] = d["isin"]
            if d.get("implied_yield"):
                prov_json["implied_yield"] = d["implied_yield"]
            o = m.MarketObservation(
                provider_id=prov.id, bond_id=d["bond"].id if d.get("bond") is not None else None,
                instrument_ref=d["instrument"], observation_type=d["observation_type"],
                data_category=m.DataCategory(req.data_category), observation_date=d["date"],
                settlement_date=d["settlement_date"], retrieved_at=now, original_value=d["original_value"],
                normalized_value=d["value"], unit=d["unit"], currency=d.get("currency"),
                validation_status=m.ValidationStatus.WARNING if r.warned else m.ValidationStatus.VALID,
                validation_messages=msgs, source_url=f"upload:{short}",
                source_identifier=d.get("source_reference") or req.source_reference[:120],
                raw_document_id=raw.id, ingestion_job_id=job.id, provenance=prov_json, dedupe_key=keys[r.row])
            db.add(o)
            obs_by_row[r.row] = o
        db.flush()
    else:
        disp, build, conflicts, group_issues, dups = classify_curves(rep)
        category = req.data_category if req.data_category != "HISTORICAL_OBSERVED" else "BENCHMARK"
        for d, rows in build.items():
            try:
                with db.begin_nested():
                    if rep.layout == "nss_params":
                        r0 = rows[0].data
                        row = cs.import_curve(db, provider_code=req.provider_code, curve_date=d, data_category=category,
                                              curve_type="NSS", params={k: r0[k] for k in fi.ALIASES}, points=None,
                                              compounding=req.compounding, source_ref=req.source_reference, actor=req.actor)
                    else:
                        row = cs.import_curve(db, provider_code=req.provider_code, curve_date=d, data_category=category,
                                              curve_type="POINTS", params=None,
                                              points=[(x.data["tenor_years"], x.data["rate"]) for x in rows],
                                              compounding=req.compounding, source_ref=req.source_reference, actor=req.actor)
                curves.append(row.id)
                for x in rows:
                    disp[x.row] = INS_WARN if x.warned else INS_VALID
            except Exception as exc:  # noqa: BLE001 - reported per curve, as before
                for x in rows:
                    disp[x.row] = REJECTED
                    x.add(None, "curve_rejected", S, ERROR, f"curve for {d} was not stored: {exc}")
    disp = _classify_hook(disp)
    # ---- S4 accounting invariant
    counts = {k: 0 for k in PARTITION}
    for v in disp.values():
        counts[v] += 1
    if len(disp) != rep.rows_read or sum(counts.values()) != rep.rows_read or set(disp) != {r.row for r in rep.rows}:
        raise InvariantError(f"accounting: {sum(counts.values())} dispositions for {rep.rows_read} data rows")
    unmatched = sum(1 for r in rep.rows if disp[r.row] == INS_WARN and rep.layout == "observations"
                    and r.data.get("bond") is None)
    # data-quality rows: every issue of every row, conflict groups once, duplicates in one INFO row
    rep.refresh()
    issues = rep.all_issues()
    for i in rep.file_issues:
        db.add(m.DataQualityResult(ingestion_job_id=job.id, check_name=i.code, severity=i.severity,
                                   passed=i.severity != ERROR, message=i.message))
    for r in rep.rows:
        o = obs_by_row.get(r.row)
        subject = str(r.data.get("instrument") or r.data.get("curve_date") or r.data.get("date") or "")[:200] or None
        for i in r.issues:
            if i.code in _GROUP_CODES:
                continue
            db.add(m.DataQualityResult(ingestion_job_id=job.id, observation_id=o.id if o is not None else None,
                                       check_name=i.code, severity=i.severity, passed=i.severity != ERROR,
                                       message=f"row {r.row}: {i.message}", subject=subject))
    for g in group_issues:
        db.add(m.DataQualityResult(ingestion_job_id=job.id, check_name=g.code, severity=ERROR, passed=False,
                                   message=g.message, subject=None))
    if dups:
        in_file = [r.row for r, st in dups if disp.get(r.row) == DUP_FILE]
        stored_rows = [(r, st) for r, st in dups if disp.get(r.row) == DUP_STORED]
        differing = [f"row {r.row} '{r.data.get('original_value')}' vs stored '{st.original_value}' (observation {st.id})"
                     for r, st in stored_rows if st is not None and r.data.get("original_value") != st.original_value]
        msg = (f"{len(in_file)} duplicate(s) within the file (rows {', '.join(map(str, in_file)) or '-'}); "
               f"{len(stored_rows)} already stored with the same value (rows {', '.join(str(r.row) for r, _ in stored_rows) or '-'})")
        if differing:
            msg += ". Same value written differently: " + "; ".join(differing)
        db.add(m.DataQualityResult(ingestion_job_id=job.id, check_name="duplicates", severity=INFO, passed=True, message=msg))
    n_err = sum(1 for i in issues if i.severity == ERROR)
    n_warn = sum(1 for i in issues if i.severity == WARNING)
    n_info = sum(1 for i in issues if i.severity == INFO)
    inserted = counts[INS_VALID] + counts[INS_WARN]
    summary = {"data_rows": rep.rows_read, "blank_lines": rep.blank_lines, **counts,
               "inserted_unmatched": unmatched, "inserted_other_warning": counts[INS_WARN] - unmatched,
               "issues": {"error": n_err, "warning": n_warn, "info": n_info},
               "date_format": req.date_format, "sheet": rep.sheet, "thresholds": job.parameters.get("thresholds")}
    bad = counts[REJECTED] + counts[CONFLICT]
    job.status = m.JobStatus.SUCCEEDED if not bad else (m.JobStatus.PARTIAL if inserted else m.JobStatus.FAILED)
    job.records_parsed = rep.rows_read
    job.records_inserted = inserted
    job.duplicates = counts[DUP_FILE] + counts[DUP_STORED]
    job.rejected = counts[REJECTED]
    job.finished_at = _now()
    job.parameters = {**job.parameters, "summary": summary, "conflicts": conflicts}
    db.add(m.AuditEvent(actor=req.actor, action="market_data.import", entity_type="ingestion_job", entity_id=str(job.id),
                        details={"layout": req.layout, "provider": req.provider_code, "category": req.data_category,
                                 "inserted": inserted, "rejected": counts[REJECTED], "conflict": counts[CONFLICT],
                                 "sha256": rep.sha256, "request_id": req.request_id}))
    db.flush()
    _fault("S3")
    return summary, conflicts, curves


# --------------------------------------------------------------------------- raw file check (bondcore raw-files check)
def check_raw_files(db: Session, data_dir: Path, remove: bool = False, stale_after_s: int = 3600) -> dict:
    """Read-only consistency check of the stored upload files. With remove=True, stale staging files and
    final files that no raw_documents row references are deleted; a referenced file is never deleted."""
    manual = data_dir / "raw" / "manual"
    referenced = set(db.scalars(select(m.RawDocument.storage_path)).all())
    now = datetime.now().timestamp()
    stale = sorted(p for p in (manual / ".staging").glob("*.part") if now - p.stat().st_mtime > stale_after_s) \
        if (manual / ".staging").is_dir() else []
    finals = sorted(p for p in manual.iterdir() if p.is_file()) if manual.is_dir() else []
    unreferenced = [p for p in finals if p.relative_to(data_dir).as_posix() not in referenced]
    missing = sorted(sp for sp in referenced if not (data_dir / sp).is_file())
    removed = []
    if remove:
        for p in stale:
            _unlink(p)
            removed.append(p.relative_to(data_dir).as_posix())
        for p in unreferenced:
            rel = p.relative_to(data_dir).as_posix()
            still = db.scalar(select(func.count()).select_from(m.RawDocument).where(m.RawDocument.storage_path == rel))
            if not still:
                _unlink(p)
                removed.append(rel)
    return {"stale_staging": [p.relative_to(data_dir).as_posix() for p in stale],
            "unreferenced": [p.relative_to(data_dir).as_posix() for p in unreferenced],
            "missing_files": missing, "removed": removed}
