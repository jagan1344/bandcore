"""Identifier claims and the review queue (phase 5). Reading needs ``read``; every change needs
``verify_identifier`` (admin), a note, and is audited. ``bonds.isin`` changes only through these routes or the
equivalent CLI commands."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from bondcore.db import models as m
from bondcore.services import identifier_review as ir
from bondcore.services.identifiers import check_identifiers

from ..deps import ApiError, client_ip, get_db, get_principal, require
from ..security import Principal

router = APIRouter(prefix="/identifiers", tags=["identifiers"])


class NoteBody(BaseModel):
    note: str = Field(min_length=ir.MIN_NOTE, max_length=2000)


class VerifyBody(NoteBody):
    claim_ids: list[int] = Field(min_length=1, max_length=200)
    fill_issue_date: bool = True


class SupersedeBody(NoteBody):
    replacement_claim_id: int
    fill_issue_date: bool = False


def _refuse(exc: ir.ReviewError) -> ApiError:
    status = 404 if exc.code == "not_found" else 409 if exc.code in ("verification_refused", "reject_refused",
                                                                      "supersede_refused", "review_closed") else 422
    return ApiError(status, exc.code, str(exc), {"problems": {str(k): v for k, v in exc.problems.items()}})


@router.get("/summary")
def summary(db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    return check_identifiers(db)


@router.get("/claims")
def list_claims(status: Literal["CANDIDATE", "VERIFIED", "REJECTED", "SUPERSEDED", "CONFLICT"] | None = None,
                scheme: str = "ISIN", db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    q = select(m.SecurityIdentifier).where(m.SecurityIdentifier.scheme == scheme)
    if status:
        q = q.where(m.SecurityIdentifier.status == status)
    rows = db.scalars(q.order_by(m.SecurityIdentifier.id)).all()
    bonds = {b.id: b for b in db.scalars(select(m.Bond).where(m.Bond.id.in_({c.bond_id for c in rows if c.bond_id} or {-1})))}
    docs = {d.id: d for d in db.scalars(select(m.RawDocument).where(
        m.RawDocument.id.in_({c.source_document_id for c in rows if c.source_document_id} or {-1})))}
    items = [ir.claim_view(db, c, bonds.get(c.bond_id), docs.get(c.source_document_id)) for c in rows]
    items.sort(key=lambda x: (x["bond"]["maturity_date"] if x["bond"] else "9999", x["id"]))
    return {"items": items, "total": len(items)}


@router.get("/claims/{claim_id}")
def get_claim(claim_id: int, db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    c = db.get(m.SecurityIdentifier, claim_id)
    if c is None:
        raise ApiError(404, "not_found", f"claim {claim_id} not found")
    return ir.claim_view(db, c)


@router.post("/claims/verify")
def verify(body: VerifyBody, request: Request, db: Session = Depends(get_db, scope="function"),
           principal: Principal = Depends(require("verify_identifier"))):
    try:
        return ir.verify_claims(db, body.claim_ids, principal.name, body.note, fill_issue_date=body.fill_issue_date,
                                client_ip=client_ip(request))
    except ir.ReviewError as exc:
        db.rollback()
        raise _refuse(exc) from exc


@router.post("/claims/{claim_id}/reject")
def reject(claim_id: int, body: NoteBody, request: Request, db: Session = Depends(get_db, scope="function"),
           principal: Principal = Depends(require("verify_identifier"))):
    try:
        return ir.reject_claim(db, claim_id, principal.name, body.note, client_ip=client_ip(request))
    except ir.ReviewError as exc:
        db.rollback()
        raise _refuse(exc) from exc


@router.post("/claims/{claim_id}/supersede")
def supersede(claim_id: int, body: SupersedeBody, request: Request, db: Session = Depends(get_db, scope="function"),
              principal: Principal = Depends(require("verify_identifier"))):
    try:
        return ir.supersede_and_verify(db, claim_id, body.replacement_claim_id, principal.name, body.note,
                                       fill_issue_date=body.fill_issue_date, client_ip=client_ip(request))
    except ir.ReviewError as exc:
        db.rollback()
        raise _refuse(exc) from exc


@router.get("/reviews")
def list_reviews(state: Literal["OPEN", "RESOLVED", "DISMISSED"] | None = "OPEN",
                 db: Session = Depends(get_db, scope="function"), _: Principal = Depends(get_principal)):
    q = select(m.IdentifierReview)
    if state:
        q = q.where(m.IdentifierReview.state == state)
    rows = db.scalars(q.order_by(m.IdentifierReview.id)).all()
    return {"items": [{"id": r.id, "created_at": r.created_at.isoformat() if r.created_at else None, "reason": r.reason,
                       "identifier_ids": r.identifier_ids, "candidate_bond_ids": r.candidate_bond_ids, "details": r.details,
                       "state": r.state, "resolution": r.resolution, "resolved_by": r.resolved_by,
                       "resolved_at": r.resolved_at.isoformat() if r.resolved_at else None,
                       "resolution_note": r.resolution_note} for r in rows], "total": len(rows)}


@router.post("/reviews/{review_id}/defer")
def defer(review_id: int, body: NoteBody, request: Request, db: Session = Depends(get_db, scope="function"),
          principal: Principal = Depends(require("verify_identifier"))):
    try:
        return ir.defer_review(db, review_id, principal.name, body.note, client_ip=client_ip(request))
    except ir.ReviewError as exc:
        db.rollback()
        raise _refuse(exc) from exc
