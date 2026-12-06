"""Identifier mapping, phase 5: people verify, reject or supersede identifier claims.

The only code path that writes ``bonds.isin``. Every action needs a named reviewer and a note, runs in one
transaction with row locks, re-checks the claim against the bond and every other claim at that moment, and
writes an audit event. A batch is all-or-nothing: if any claim fails its checks, nothing changes.

Design: investigations/security-identifier-mapping/MATCHING_DESIGN.md ("Verify", "How one ISIN is kept off
two securities"). The database constraints from migration c41d7e9a2b58 back every rule here.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from bondcore.db import models as m
from bondcore.marketdata.import_rules import isin_valid

MIN_NOTE = 5
FIXED_RE = re.compile(r"^(?P<coupon>\d{1,2}\.\d{1,4})\s*%")


class ReviewError(ValueError):
    """A request the rules refuse. ``problems`` maps claim id -> reasons."""

    def __init__(self, code: str, message: str, problems: dict | None = None):
        super().__init__(message)
        self.code, self.problems = code, problems or {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _check_actor(reviewer: str, note: str) -> str:
    if not reviewer or not reviewer.strip():
        raise ReviewError("reviewer_required", "a named reviewer is required")
    note = (note or "").strip()
    if len(note) < MIN_NOTE:
        raise ReviewError("note_required", f"a note of at least {MIN_NOTE} characters is required")
    return note


def _source_date(text: str | None) -> date | None:
    try:
        return datetime.strptime(text.strip(), "%d-%b-%Y").date() if text else None
    except ValueError:
        return None


def compare(claim: m.SecurityIdentifier, bond: m.Bond) -> dict:
    """Attribute-by-attribute comparison of what the source printed and what the bond master holds."""
    sa = claim.source_attributes or {}
    out: dict[str, dict] = {}
    nom = sa.get("nomenclature")
    if nom:
        cm = FIXED_RE.match(nom)
        src_coupon = Decimal(cm.group("coupon")).normalize() if cm else None
        bond_coupon = (bond.coupon_rate * 100).normalize()
        out["coupon"] = {"source": str(src_coupon) if src_coupon is not None else None, "bond": str(bond_coupon),
                         "equal": src_coupon == bond_coupon}
        out["green"] = {"source": "SGRB" in nom.upper(), "bond": "SGRB" in bond.security_code.upper(),
                        "equal": ("SGRB" in nom.upper()) == ("SGRB" in bond.security_code.upper())}
        out["name"] = {"source": nom, "bond": bond.security_code, "equal": nom == bond.security_code}
    mat = _source_date(sa.get("date_of_maturity"))
    if sa.get("date_of_maturity") is not None:
        out["maturity_date"] = {"source": mat.isoformat() if mat else sa.get("date_of_maturity"),
                                "bond": bond.maturity_date.isoformat(), "equal": mat == bond.maturity_date}
    iss = _source_date(sa.get("date_of_issue"))
    if sa.get("date_of_issue") is not None:
        out["issue_date"] = {"source": iss.isoformat() if iss else sa.get("date_of_issue"),
                             "bond": bond.issue_date.isoformat() if bond.issue_date else None,
                             "equal": bond.issue_date is None or iss == bond.issue_date}
    return out


def _lock(db: Session, claim_ids: list[int]) -> tuple[dict[int, m.SecurityIdentifier], dict[int, m.Bond]]:
    """Lock the claims, their bonds, and every bond and claim touching the same ISIN values (stable order)."""
    claims = {c.id: c for c in db.scalars(select(m.SecurityIdentifier).where(m.SecurityIdentifier.id.in_(claim_ids))
                                           .order_by(m.SecurityIdentifier.id).with_for_update()).all()}
    missing = sorted(set(claim_ids) - set(claims))
    if missing:
        raise ReviewError("not_found", f"claim(s) not found: {missing}")
    values = sorted({c.normalized_value for c in claims.values()})
    bond_ids = sorted({c.bond_id for c in claims.values() if c.bond_id is not None})
    bonds = {b.id: b for b in db.scalars(select(m.Bond).where(or_(m.Bond.id.in_(bond_ids or [-1]), m.Bond.isin.in_(values)))
                                          .order_by(m.Bond.id).with_for_update()).all()}
    db.scalars(select(m.SecurityIdentifier).where(m.SecurityIdentifier.scheme == "ISIN",
                                                  m.SecurityIdentifier.normalized_value.in_(values))
               .order_by(m.SecurityIdentifier.id).with_for_update()).all()
    return claims, bonds


def _verify_problems(db: Session, c: m.SecurityIdentifier, bond: m.Bond | None, batch: dict[int, m.SecurityIdentifier],
                     allow_superseding: int | None = None) -> list[str]:
    p: list[str] = []
    if c.scheme != "ISIN":
        p.append("only ISIN claims are verified")
    if c.status != "CANDIDATE":
        p.append(f"status is {c.status}; only CANDIDATE claims can be verified (resolve conflicts first)")
    if bond is None:
        p.append("claim names no bond")
        return p
    if bond.identity_status == "COMPOSITE":
        p.append("bond is COMPOSITE (stands for several securities)")
    if not isin_valid(c.normalized_value) or not c.normalized_value.startswith("IN"):
        p.append("ISIN fails the check digit or is not an Indian ISIN")
    cmp = compare(c, bond)
    for k in ("coupon", "maturity_date", "green", "issue_date"):
        if k in cmp and not cmp[k]["equal"]:
            p.append(f"{k} differs: source {cmp[k]['source']}, bond {cmp[k]['bond']}")
    for k in ("coupon", "maturity_date"):
        if k not in cmp:
            p.append(f"source gives no {k}")
    others = db.scalars(select(m.SecurityIdentifier).where(
        m.SecurityIdentifier.scheme == "ISIN", m.SecurityIdentifier.status == "VERIFIED",
        or_(m.SecurityIdentifier.normalized_value == c.normalized_value, m.SecurityIdentifier.bond_id == bond.id))).all()
    for o in others:
        if o.id == allow_superseding:
            continue
        if o.normalized_value == c.normalized_value and o.bond_id != bond.id:
            p.append(f"ISIN already verified for another bond (claim {o.id})")
        elif o.bond_id == bond.id and o.normalized_value != c.normalized_value:
            p.append(f"bond already has verified ISIN {o.normalized_value} (claim {o.id}); supersede it first")
        elif o.bond_id == bond.id:
            p.append(f"bond already has this ISIN verified (claim {o.id})")
    replaced_bond = db.get(m.SecurityIdentifier, allow_superseding).bond_id if allow_superseding else None
    holder = db.scalar(select(m.Bond).where(m.Bond.isin == c.normalized_value, m.Bond.id != bond.id))
    if holder is not None and holder.id != replaced_bond:
        p.append(f"ISIN already on bond {holder.security_code}")
    if bond.isin and bond.isin != c.normalized_value and bond.id != replaced_bond:
        p.append(f"bond already carries ISIN {bond.isin}")
    rivals = [x for x in batch.values() if x.id != c.id and (x.normalized_value == c.normalized_value or x.bond_id == c.bond_id)]
    if rivals:
        p.append(f"conflicts with claim(s) {[x.id for x in rivals]} in the same request")
    return p


def _close_reviews(db: Session, claim_id: int, resolution: str, reviewer: str, note: str) -> list[int]:
    closed = []
    for r in db.scalars(select(m.IdentifierReview).where(m.IdentifierReview.state == "OPEN")).all():
        if claim_id in (r.identifier_ids or []):
            r.state, r.resolution, r.resolved_by, r.resolved_at, r.resolution_note = "RESOLVED", resolution, reviewer, _now(), note
            closed.append(r.id)
    return closed


def _apply_verify(db: Session, c: m.SecurityIdentifier, bond: m.Bond, reviewer: str, note: str, fill_issue_date: bool,
                  client_ip: str | None) -> dict:
    now = _now()
    c.status, c.verified_by, c.verified_at, c.verification_note = "VERIFIED", reviewer, now, note
    before = {"isin": bond.isin, "identity_status": bond.identity_status,
              "issue_date": bond.issue_date.isoformat() if bond.issue_date else None}
    bond.isin = c.normalized_value
    bond.identity_status = "VERIFIED"
    issue_filled = None
    src_issue = _source_date((c.source_attributes or {}).get("date_of_issue"))
    if fill_issue_date and bond.issue_date is None and src_issue is not None and src_issue < bond.maturity_date:
        bond.issue_date = issue_filled = src_issue
    closed = _close_reviews(db, c.id, "VERIFIED", reviewer, note)
    after = {"isin": bond.isin, "identity_status": bond.identity_status,
             "issue_date": bond.issue_date.isoformat() if bond.issue_date else None}
    db.add(m.AuditEvent(actor=reviewer, action="identifier.verify", entity_type="bond", entity_id=str(bond.id),
                        client_ip=client_ip,
                        details={"claim_id": c.id, "security_code": bond.security_code, "isin": c.normalized_value,
                                 "source_document_id": c.source_document_id, "source_as_of": c.source_as_of.isoformat() if c.source_as_of else None,
                                 "source_locator": c.source_locator, "note": note, "before": before, "after": after,
                                 "issue_date_from_source": issue_filled.isoformat() if issue_filled else None,
                                 "reviews_closed": closed}))
    return {"claim_id": c.id, "bond_id": bond.id, "security_code": bond.security_code, "isin": bond.isin,
            "issue_date_filled": issue_filled.isoformat() if issue_filled else None, "reviews_closed": closed}


def verify_claims(db: Session, claim_ids: list[int], reviewer: str, note: str, *, fill_issue_date: bool = True,
                  client_ip: str | None = None) -> dict:
    """Verify ISIN claims and copy each to its bond. All-or-nothing. The caller commits."""
    note = _check_actor(reviewer, note)
    ids = sorted(set(int(i) for i in claim_ids))
    if not ids:
        raise ReviewError("no_claims", "no claim ids given")
    if len(ids) > 200:
        raise ReviewError("too_many", "at most 200 claims per request")
    claims, bonds = _lock(db, ids)
    problems = {cid: _verify_problems(db, c, bonds.get(c.bond_id), claims) for cid, c in claims.items()}
    problems = {k: v for k, v in problems.items() if v}
    if problems:
        raise ReviewError("verification_refused", f"{len(problems)} of {len(ids)} claim(s) cannot be verified; nothing changed",
                          problems)
    done = [_apply_verify(db, claims[cid], bonds[claims[cid].bond_id], reviewer, note, fill_issue_date, client_ip) for cid in ids]
    db.flush()
    return {"verified": done}


def reject_claim(db: Session, claim_id: int, reviewer: str, note: str, *, client_ip: str | None = None) -> dict:
    note = _check_actor(reviewer, note)
    claims, _ = _lock(db, [claim_id])
    c = claims[claim_id]
    if c.status not in ("CANDIDATE", "CONFLICT"):
        raise ReviewError("reject_refused", f"claim is {c.status}; only CANDIDATE or CONFLICT claims can be rejected"
                          + (" (supersede a verified claim instead)" if c.status == "VERIFIED" else ""))
    before = c.status
    c.status = "REJECTED"
    c.verification_note = note
    closed = _close_reviews(db, c.id, "REJECTED", reviewer, note)
    db.add(m.AuditEvent(actor=reviewer, action="identifier.reject", entity_type="security_identifier", entity_id=str(c.id),
                        client_ip=client_ip, details={"claim_id": c.id, "bond_id": c.bond_id, "value": c.value,
                                                      "before": before, "note": note, "reviews_closed": closed}))
    db.flush()
    return {"claim_id": c.id, "status": c.status, "reviews_closed": closed}


def supersede_and_verify(db: Session, old_claim_id: int, new_claim_id: int, reviewer: str, note: str, *,
                         fill_issue_date: bool = False, client_ip: str | None = None) -> dict:
    """Replace a VERIFIED claim with a CANDIDATE one in one transaction: the old claim becomes SUPERSEDED (linked to
    the new one), its bond's ISIN is cleared, then the new claim is verified with every usual check."""
    note = _check_actor(reviewer, note)
    claims, bonds = _lock(db, [old_claim_id, new_claim_id])
    old, new = claims[old_claim_id], claims[new_claim_id]
    if old.status != "VERIFIED" or old.scheme != "ISIN":
        raise ReviewError("supersede_refused", "the claim being replaced must be a VERIFIED ISIN claim")
    problems = _verify_problems(db, new, bonds.get(new.bond_id), {new.id: new}, allow_superseding=old.id)
    if problems:
        raise ReviewError("verification_refused", "the replacement cannot be verified; nothing changed", {new.id: problems})
    old_bond = bonds[old.bond_id]
    old.status, old.superseded_by_id = "SUPERSEDED", new.id
    old_bond.isin = None
    old_bond.identity_status = "UNVERIFIED"
    db.add(m.AuditEvent(actor=reviewer, action="identifier.supersede", entity_type="bond", entity_id=str(old_bond.id),
                        client_ip=client_ip, details={"old_claim_id": old.id, "new_claim_id": new.id, "isin": old.normalized_value,
                                                      "security_code": old_bond.security_code, "note": note}))
    db.flush()  # the old verified row must leave the unique indexes before the new one enters
    res = _apply_verify(db, new, bonds[new.bond_id], reviewer, note, fill_issue_date, client_ip)
    db.flush()
    return {"superseded": old.id, "verified": res}


def defer_review(db: Session, review_id: int, reviewer: str, note: str, *, client_ip: str | None = None) -> dict:
    note = _check_actor(reviewer, note)
    r = db.scalar(select(m.IdentifierReview).where(m.IdentifierReview.id == review_id).with_for_update())
    if r is None:
        raise ReviewError("not_found", f"review {review_id} not found")
    if r.state != "OPEN":
        raise ReviewError("review_closed", f"review is {r.state}")
    r.state, r.resolution, r.resolved_by, r.resolved_at, r.resolution_note = "DISMISSED", "DEFERRED", reviewer, _now(), note
    db.add(m.AuditEvent(actor=reviewer, action="identifier.review_defer", entity_type="identifier_review",
                        entity_id=str(r.id), client_ip=client_ip, details={"reason": r.reason, "note": note}))
    db.flush()
    return {"review_id": r.id, "state": r.state, "resolution": r.resolution}


def claim_view(db: Session, c: m.SecurityIdentifier, bond: m.Bond | None = None, doc: m.RawDocument | None = None) -> dict:
    bond = bond or (db.get(m.Bond, c.bond_id) if c.bond_id else None)
    doc = doc or (db.get(m.RawDocument, c.source_document_id) if c.source_document_id else None)
    return {
        "id": c.id, "scheme": c.scheme, "value": c.value, "normalized_value": c.normalized_value, "status": c.status,
        "match_method": c.match_method, "confidence": c.confidence,
        "bond": {"id": bond.id, "security_code": bond.security_code, "isin": bond.isin, "identity_status": bond.identity_status,
                 "issue_date": bond.issue_date.isoformat() if bond.issue_date else None,
                 "maturity_date": bond.maturity_date.isoformat()} if bond else None,
        "source": {"document_id": c.source_document_id, "url": doc.source_url if doc else None,
                   "title": doc.title if doc else None, "sha256": doc.sha256 if doc else None,
                   "as_of": c.source_as_of.isoformat() if c.source_as_of else None, "locator": c.source_locator,
                   "attributes": {k: v for k, v in (c.source_attributes or {}).items() if k != "checks"},
                   "import_checks": (c.source_attributes or {}).get("checks")},
        "comparison": compare(c, bond) if bond else {},
        "created_at": c.created_at.isoformat() if c.created_at else None, "created_by": c.created_by,
        "verified_at": c.verified_at.isoformat() if c.verified_at else None, "verified_by": c.verified_by,
        "verification_note": c.verification_note, "superseded_by_id": c.superseded_by_id,
    }


def verified_isin_source(db: Session, bond_id: int) -> dict | None:
    c = db.scalar(select(m.SecurityIdentifier).where(m.SecurityIdentifier.bond_id == bond_id, m.SecurityIdentifier.scheme == "ISIN",
                                                     m.SecurityIdentifier.status == "VERIFIED"))
    if c is None:
        return None
    doc = db.get(m.RawDocument, c.source_document_id) if c.source_document_id else None
    return {"claim_id": c.id, "isin": c.normalized_value, "source_url": doc.source_url if doc else None,
            "source_title": doc.title if doc else None, "source_as_of": c.source_as_of.isoformat() if c.source_as_of else None,
            "locator": c.source_locator, "verified_by": c.verified_by,
            "verified_at": c.verified_at.isoformat() if c.verified_at else None}
