"""Security identifier mapping: identity status of bonds and consistency checks (phase 1).

Design: investigations/security-identifier-mapping/MATCHING_DESIGN.md. Nothing in this module creates,
computes or edits an ISIN. ``refresh_identity_status`` classifies T-Bill rows from the RBI observations
already linked to them; ``check_identifiers`` is read-only and reports anything that breaks the rules.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from bondcore.db import models as m
from bondcore.marketdata.import_rules import isin_valid

BILL_TYPES = ("TBILL",)
TENOR_REF_RE = re.compile(r"^\s*(\d{1,3})\s*-\s*Day\s*$", re.IGNORECASE)  # RBI T-Bill instrument_ref, e.g. "91-Day"
SYNTHETIC_ISIN_PREFIX = "IN999"  # used only by test fixtures; must never appear in a real database
# statuses refresh_identity_status may set or clear; VERIFIED and NEEDS_REVIEW are left to people
AUTO_STATUSES = ("UNVERIFIED", "COMPOSITE")


def tenor_from_ref(ref: str) -> int | None:
    mt = TENOR_REF_RE.match(ref or "")
    return int(mt.group(1)) if mt else None


def bill_tenors(db: Session) -> tuple[dict[int, set[int]], list[str]]:
    """bond_id -> tenors (days) seen in RBI observations linked to that T-Bill row, and unparseable refs."""
    rows = db.execute(
        select(m.MarketObservation.bond_id, m.MarketObservation.instrument_ref).distinct()
        .join(m.Bond, m.Bond.id == m.MarketObservation.bond_id)
        .join(m.Provider, m.Provider.id == m.MarketObservation.provider_id)
        .where(m.Bond.bond_type.in_(BILL_TYPES), m.Provider.code == "RBI")).all()
    tenors: dict[int, set[int]] = defaultdict(set)
    unparsed: set[str] = set()
    for bond_id, ref in rows:
        t = tenor_from_ref(ref)
        if t is None:
            unparsed.add(ref)
        else:
            tenors[bond_id].add(t)
    return dict(tenors), sorted(unparsed)


def refresh_identity_status(db: Session, actor: str = "system") -> dict:
    """Mark T-Bill rows holding more than one tenor COMPOSITE and record the tenor of single-tenor rows.

    Only moves rows between UNVERIFIED and COMPOSITE and fills ``tenor_days``. A VERIFIED or NEEDS_REVIEW row
    that turns out to hold several tenors is reported under ``blocked`` and left alone. Idempotent."""
    tenors, unparsed = bill_tenors(db)
    bills = db.scalars(select(m.Bond).where(m.Bond.bond_type.in_(BILL_TYPES)).order_by(m.Bond.id)).all()
    changed: list[dict] = []
    blocked: list[str] = []
    for b in bills:
        ts = tenors.get(b.id, set())
        if not ts:
            continue
        before = (b.identity_status, b.tenor_days)
        if len(ts) > 1:
            if b.identity_status not in AUTO_STATUSES:
                blocked.append(b.security_code)
                continue
            b.identity_status, b.tenor_days = "COMPOSITE", None
        else:
            if b.identity_status == "COMPOSITE":
                b.identity_status = "UNVERIFIED"
            b.tenor_days = next(iter(ts))
        if (b.identity_status, b.tenor_days) != before:
            changed.append({"security_code": b.security_code, "from": list(before),
                            "to": [b.identity_status, b.tenor_days]})
    db.flush()
    counts = Counter(b.identity_status for b in bills)
    result = {"bills": len(bills), "composite": counts.get("COMPOSITE", 0),
              "single_tenor": sum(1 for b in bills if b.tenor_days is not None),
              "changed": len(changed), "blocked": blocked, "unparsed_refs": unparsed}
    if changed or blocked:
        db.add(m.AuditEvent(actor=actor, action="identifiers.refresh_status", entity_type="bond",
                            outcome="OK" if not blocked else "PARTIAL",
                            details={**result, "changes": changed[:200]}))
    return result


def check_identifiers(db: Session) -> dict:
    """Read-only consistency report. ``problems`` lists must all be empty on a healthy database."""
    bonds = {b.id: b for b in db.scalars(select(m.Bond)).all()}
    claims = db.scalars(select(m.SecurityIdentifier).where(m.SecurityIdentifier.scheme == "ISIN")).all()
    verified = [c for c in claims if c.status == "VERIFIED"]
    verified_by_bond = {c.bond_id: c for c in verified}
    tenors, unparsed = bill_tenors(db)

    def code(bond_id):
        return bonds[bond_id].security_code if bond_id in bonds else f"bond {bond_id}"

    live_by_isin: dict[str, set[int]] = defaultdict(set)
    for c in claims:
        if c.status not in ("REJECTED", "SUPERSEDED") and c.bond_id is not None:
            live_by_isin[c.normalized_value].add(c.bond_id)

    problems = {
        # bonds.isin must be a copy of a verified claim
        "isin_without_verified_claim": sorted(
            b.security_code for b in bonds.values()
            if b.isin and (b.id not in verified_by_bond or verified_by_bond[b.id].normalized_value != b.isin)),
        "verified_claim_not_on_bond": sorted(
            f"{code(c.bond_id)}: {c.normalized_value}" for c in verified
            if c.bond_id not in bonds or bonds[c.bond_id].isin != c.normalized_value),
        "verified_isin_invalid": sorted(c.normalized_value for c in verified if not isin_valid(c.normalized_value)),
        "isin_claimed_for_several_bonds": sorted(
            f"{isin}: {', '.join(sorted(code(i) for i in ids))}" for isin, ids in live_by_isin.items() if len(ids) > 1),
        "synthetic_isins": sorted(
            {b.isin for b in bonds.values() if b.isin and b.isin.startswith(SYNTHETIC_ISIN_PREFIX)}
            | {c.normalized_value for c in claims
               if c.status != "REJECTED" and c.normalized_value.startswith(SYNTHETIC_ISIN_PREFIX)}),
        "composite_with_isin": sorted(b.security_code for b in bonds.values()
                                      if b.identity_status == "COMPOSITE" and (b.isin or b.id in verified_by_bond)),
        # T-Bill rows whose stored classification disagrees with their observations
        "composite_unflagged": sorted(bonds[i].security_code for i, ts in tenors.items()
                                      if len(ts) > 1 and i in bonds and bonds[i].identity_status != "COMPOSITE"),
        "composite_flag_stale": sorted(bonds[i].security_code for i, ts in tenors.items()
                                       if len(ts) == 1 and i in bonds and bonds[i].identity_status == "COMPOSITE"),
        "tenor_mismatch": sorted(bonds[i].security_code for i, ts in tenors.items()
                                 if i in bonds and bonds[i].tenor_days is not None and ts != {bonds[i].tenor_days}),
    }
    info = {
        "bonds": len(bonds),
        "identity_status": dict(sorted(Counter(b.identity_status for b in bonds.values()).items())),
        "bonds_with_isin": sum(1 for b in bonds.values() if b.isin),
        "isin_claims": dict(sorted(Counter(c.status for c in claims).items())),
        "issuance_events": db.query(m.SecurityIssuanceEvent).count(),
        "name_claims": db.query(m.SecurityIdentifier).filter(m.SecurityIdentifier.scheme != "ISIN").count(),
        "open_reviews": db.query(m.IdentifierReview).filter(m.IdentifierReview.state == "OPEN").count(),
        "unparsed_tbill_refs": unparsed,
    }
    return {"ok": not any(problems.values()), "problems": problems, "info": info}


# --------------------------------------------------------------------------- phase 2: issuance history and RBI names
NOTIFICATION_RE = re.compile(r"F\.\s?No\.\s?[\w().\-/&]+\s+dated\s+[A-Z][a-z]+\s+\d{1,2},\s+\d{4}")
REISSUE_RE = re.compile(r"sale\s*\(\s*(issue\s*/\s*)?re-?issue\s*\)", re.IGNORECASE)


def _notice_facts(data_dir, storage_path: str | None) -> dict:
    """Facts printed in an RBI auction notice: the sale wording and the GoI notification reference."""
    from bondcore.marketdata.htmltables import html_to_text
    from bondcore.marketdata.rbi import read_raw

    if not storage_path:
        return {}
    path = data_dir / storage_path
    if not path.is_file():
        return {"missing_file": storage_path}
    text = " ".join(html_to_text(read_raw(path).decode("utf-8", errors="replace")).split())
    sale = REISSUE_RE.search(text)
    notif = NOTIFICATION_RE.search(text)
    return {"reissue_wording": sale.group(0) if sale else None,
            "notification_ref": " ".join(notif.group(0).split()) if notif else None}


def build_issuance_history(db: Session, data_dir, actor: str = "system") -> dict:
    """Record one issuance event per security and auction, and every name RBI printed for each dated security.

    Reads RBI observations already linked to bonds and the stored notice files; writes only to
    ``security_issuance_events`` and to ``security_identifiers`` with scheme RBI_NAME (status CANDIDATE: a name
    is evidence, never an identifier that reaches ``bonds``). Existing rows are never changed: a stored event
    that disagrees with the data is reported under ``conflicts``. Idempotent.

    issue_kind follows what RBI printed: NEW when the security was printed as "New ...", REISSUE when it was
    printed with its coupon and the notice announces a sale "(re-issue)" or "(issue / re-issue)", UNKNOWN
    otherwise (T-Bills, or no notice in the archive)."""
    from bondcore.marketdata.pipeline import normalize_security_name

    rbi = db.scalar(select(m.Provider).where(m.Provider.code == "RBI"))
    if rbi is None:
        return {"events_created": 0, "names_created": 0, "conflicts": [], "notes": ["no RBI provider"]}
    docs = {d.id: d for d in db.scalars(select(m.RawDocument).where(m.RawDocument.provider_id == rbi.id)).all()}
    doc_by_prid: dict[int, m.RawDocument] = {}
    for d in docs.values():
        mt = re.search(r"prid_(\d+)_", d.storage_path or "")
        if mt:
            doc_by_prid[int(mt.group(1))] = d

    rows = db.execute(
        select(m.MarketObservation, m.Bond)
        .join(m.Bond, m.Bond.id == m.MarketObservation.bond_id)
        .where(m.MarketObservation.provider_id == rbi.id)
        .order_by(m.MarketObservation.observation_date, m.MarketObservation.id)).all()

    # one auction of one security = (bond, auction date, printed name)
    auctions: dict[tuple, dict] = {}
    for o, b in rows:
        key = (b.id, o.observation_date, o.instrument_ref)
        a = auctions.setdefault(key, {"bond": b, "obs": o, "amount": None})
        if o.observation_type == "AUCTION_NOTIFIED_AMOUNT":
            a["amount"] = o.normalized_value

    existing = {(e.bond_id, e.auction_date, e.tenor_days): e
                for e in db.scalars(select(m.SecurityIssuanceEvent).where(m.SecurityIssuanceEvent.source_provider_id == rbi.id)).all()}
    names = {(c.bond_id, c.normalized_value) for c in db.scalars(select(m.SecurityIdentifier).where(
        m.SecurityIdentifier.scheme == "RBI_NAME", m.SecurityIdentifier.source_provider_id == rbi.id)).all()}
    notice_cache: dict[int, dict] = {}
    created = names_created = 0
    conflicts: list[str] = []
    kinds: Counter = Counter()
    missing_notices: set[int] = set()

    for (bond_id, auction_date, ref), a in auctions.items():
        b, o = a["bond"], a["obs"]
        prov = o.provenance or {}
        notice_prid = prov.get("notice_prid")
        facts = {}
        if notice_prid:
            if notice_prid not in notice_cache:
                nd = doc_by_prid.get(int(notice_prid))
                notice_cache[notice_prid] = _notice_facts(data_dir, nd.storage_path if nd else None)
            facts = notice_cache[notice_prid]
        if not facts or facts.get("missing_file"):
            missing_notices.add(int(notice_prid) if notice_prid else 0)
        tenor = tenor_from_ref(ref) if b.bond_type in BILL_TYPES else None
        printed, _ = normalize_security_name(ref)
        if b.bond_type in BILL_TYPES:
            kind = "UNKNOWN"
        elif printed.upper().startswith("NEW "):
            kind = "NEW"
        elif facts.get("reissue_wording"):
            kind = "REISSUE"
        else:
            kind = "UNKNOWN"
        fields = {"settlement_date": o.settlement_date, "issue_kind": kind, "notified_amount_crore": a["amount"],
                  "notification_ref": facts.get("notification_ref") if b.bond_type not in BILL_TYPES else None,
                  "source_document_id": o.raw_document_id, "source_identifier": prov.get("press_release")}
        if b.bond_type not in BILL_TYPES:
            norm = " ".join(ref.split()).upper()
            if (bond_id, norm) not in names:
                doc = docs.get(o.raw_document_id)
                db.add(m.SecurityIdentifier(
                    bond_id=bond_id, scheme="RBI_NAME", value=ref, normalized_value=norm, status="CANDIDATE",
                    match_method="EXACT_ATTRIBUTES", confidence="HIGH", source_provider_id=rbi.id,
                    source_document_id=o.raw_document_id,
                    source_locator=f"prid {prov.get('prid')}, result table, security '{ref}'",
                    source_as_of=doc.published_date if doc else auction_date,
                    source_attributes={"instrument_ref": ref, "auction_date": auction_date.isoformat(),
                                       "press_release": prov.get("press_release"), "linked_by": "RBI ingestion pipeline"},
                    created_by=actor))
                names.add((bond_id, norm))
                names_created += 1
        ev = existing.get((bond_id, auction_date, tenor))
        if ev is not None:
            diff = {k: (getattr(ev, k), v) for k, v in fields.items() if getattr(ev, k) != v}
            if diff:
                conflicts.append(f"{b.security_code} {auction_date}: {sorted(diff)}")
            continue
        ev = m.SecurityIssuanceEvent(bond_id=bond_id, auction_date=auction_date, tenor_days=tenor,
                                     source_provider_id=rbi.id, **fields)
        db.add(ev)
        existing[(bond_id, auction_date, tenor)] = ev
        created += 1
        kinds[kind] += 1

    db.flush()
    result = {"auctions": len(auctions), "events_created": created, "events_by_kind": dict(sorted(kinds.items())),
              "names_created": names_created, "conflicts": conflicts,
              "notices_missing": sorted(p for p in missing_notices if p)}
    if created or names_created or conflicts:
        db.add(m.AuditEvent(actor=actor, action="identifiers.build_issuance_history", entity_type="bond",
                            outcome="OK" if not conflicts else "PARTIAL", details={**result, "conflicts": conflicts[:200]}))
    return result
