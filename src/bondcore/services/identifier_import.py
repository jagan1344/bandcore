"""Identifier mapping, phase 4: ISIN evidence from RBI's "List of Government of India Securities outstanding".

The operator saves the RBI page (https://www.rbi.org.in/scripts/bs_viewcontent.aspx?Id=1956) and imports the
file. BondCore never fetches it. The file is stored as a raw document under ``raw/reference/rbi/`` with the
SHA-256 of its bytes, parsed strictly, and matched to dated fixed-coupon bonds on coupon, maturity date and
green-bond flag. Names are compared only after a match, as evidence.

What this writes: ``security_identifiers`` rows with scheme ISIN and status CANDIDATE (clean exact match),
CONFLICT or REJECTED, and ``identifier_reviews`` rows for anything that is not a clean match. It never writes
``bonds.isin``, never creates a bond, never touches T-Bills, and never computes or corrects an ISIN.
Design: investigations/security-identifier-mapping/MATCHING_DESIGN.md.
"""

from __future__ import annotations

import gzip
import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from bondcore.db import models as m
from bondcore.marketdata.htmltables import extract_tables, html_to_text
from bondcore.marketdata.import_rules import ISIN_RE, isin_valid

SOURCE_URL = "https://www.rbi.org.in/scripts/bs_viewcontent.aspx?Id=1956"
SOURCE_KIND = "RBI_GOI_OUTSTANDING_LIST"
STORAGE_DIR = "raw/reference/rbi"
HEADING_RE = re.compile(r"List of Government of India Securities outstanding as on\s+([A-Z][a-z]+ \d{1,2}, \d{4})")
EXPECTED_HEADER = ["sl. no.", "isin", "nomenclature", "date of issue", "date of maturity", "outstanding stock"]
FIXED_RE = re.compile(r"^(?P<coupon>\d{1,2}\.\d{1,4})\s*%\s*(?P<body>.*?)(?P<year>(19|20)\d{2})\b(?P<rest>.*)$")


class SourceFormatError(ValueError):
    """The file does not look like the RBI outstanding list this parser was written for."""


@dataclass
class SourceRow:
    sl: str
    isin: str
    nomenclature: str
    issue_text: str
    maturity_text: str
    outstanding_text: str
    issue_date: date
    maturity_date: date
    coupon_pct: Decimal | None  # None for floating rate bonds
    green: bool
    floating: bool

    def attributes(self) -> dict:
        return {"sl_no": self.sl, "isin": self.isin, "nomenclature": self.nomenclature, "date_of_issue": self.issue_text,
                "date_of_maturity": self.maturity_text, "outstanding_stock_crore": self.outstanding_text}


@dataclass
class ParsedList:
    as_of: date
    heading: str
    rows: list[SourceRow]
    footnotes: list[str] = field(default_factory=list)


def _date(text: str, what: str) -> date:
    try:
        return datetime.strptime(text.strip(), "%d-%b-%Y").date()
    except ValueError as exc:
        raise SourceFormatError(f"{what} '{text}' is not a DD-Mon-YYYY date") from exc


def parse_outstanding_list(content: bytes) -> ParsedList:
    """Parse the page. Fails loudly on anything unexpected rather than guessing column positions."""
    markup = content.decode("utf-8", errors="replace")
    text = " ".join(html_to_text(markup).split())
    hm = HEADING_RE.search(text)
    if not hm:
        raise SourceFormatError("heading 'List of Government of India Securities outstanding as on ...' not found")
    as_of = datetime.strptime(hm.group(1), "%B %d, %Y").date()
    table = None
    for t in extract_tables(markup):
        for i, r in enumerate(t):
            cells = [" ".join(c.split()).lower() for c in r if c.strip()]
            if len(cells) >= 6 and all(cells[k].startswith(EXPECTED_HEADER[k]) for k in range(6)):
                table = t[i + 1:]
                break
        if table is not None:
            break
    if table is None:
        raise SourceFormatError(f"column header {EXPECTED_HEADER} not found")
    rows: list[SourceRow] = []
    for r in table:
        cells = [" ".join(c.split()) for c in r]
        isins = [c for c in cells if ISIN_RE.fullmatch(c)]
        if not isins:
            continue  # financial-year separator rows, the total row
        cells = [c for c in cells if c != ""]
        if len(cells) != 6 or cells[1] != isins[0]:
            raise SourceFormatError(f"row with ISIN {isins[0]} has {len(cells)} cells, expected 6: {cells}")
        sl, isin, nom, iss, mat, out = cells
        fm = FIXED_RE.match(nom)
        floating = bool(re.search(r"\bFRB\b|FLOATING", nom, re.I))
        if fm is None and not floating:
            raise SourceFormatError(f"nomenclature '{nom}' ({isin}) is neither fixed-coupon nor FRB")
        rows.append(SourceRow(sl, isin, nom, iss, mat, out, _date(iss, f"{isin} date of issue"),
                              _date(mat, f"{isin} date of maturity"),
                              Decimal(fm.group("coupon")) if fm and not floating else None,
                              "SGRB" in nom.upper(), floating))
    if not rows:
        raise SourceFormatError("no security rows found")
    if len({r.isin for r in rows}) != len(rows):
        raise SourceFormatError("an ISIN appears more than once")
    notes = [n for n in ("Excludes special securities", "includes stripped securities") if n.lower() in text.lower()]
    return ParsedList(as_of, hm.group(0), rows, notes)


# --------------------------------------------------------------------------- storage
def store_document(db: Session, data_dir: Path, content: bytes, source_url: str, as_of: date, title: str) -> m.RawDocument:
    """Keep the file under raw/reference/rbi/{sha256}.html.gz and register it. Idempotent on the SHA-256."""
    rbi = db.scalar(select(m.Provider).where(m.Provider.code == "RBI"))
    if rbi is None:
        raise RuntimeError("RBI provider missing; run bondcore seed first")
    sha = hashlib.sha256(content).hexdigest()
    existing = db.scalar(select(m.RawDocument).where(m.RawDocument.provider_id == rbi.id, m.RawDocument.sha256 == sha))
    if existing is not None:
        return existing
    rel = f"{STORAGE_DIR}/{sha}.html.gz"
    path = data_dir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        tmp = path.with_suffix(".part")
        tmp.write_bytes(gzip.compress(content, compresslevel=9, mtime=0))
        tmp.replace(path)
    doc = m.RawDocument(provider_id=rbi.id, source_url=source_url, source_identifier=SOURCE_KIND, title=title[:400],
                        published_date=as_of, retrieved_at=datetime.now(timezone.utc), sha256=sha,
                        content_type="text/html", storage_path=rel)
    db.add(doc)
    db.flush()
    return doc


# --------------------------------------------------------------------------- matching
def _normalise(isin: str) -> str:
    return isin.strip().upper()


def match_bonds(db: Session, parsed: ParsedList) -> list[dict]:
    """Decide, for every dated fixed-coupon bond, what the source says about it. Pure read."""
    bonds = db.scalars(select(m.Bond).where(m.Bond.bond_type == "FIXED").order_by(m.Bond.maturity_date, m.Bond.id)).all()
    events: dict[int, list[m.SecurityIssuanceEvent]] = {}
    for e in db.scalars(select(m.SecurityIssuanceEvent).order_by(m.SecurityIssuanceEvent.auction_date)).all():
        events.setdefault(e.bond_id, []).append(e)
    isin_claims = db.scalars(select(m.SecurityIdentifier).where(m.SecurityIdentifier.scheme == "ISIN")).all()
    bond_isins = {b.isin: b for b in db.scalars(select(m.Bond).where(m.Bond.isin.is_not(None))).all()}

    decisions = []
    for b in bonds:
        coupon = (b.coupon_rate * 100).normalize()
        green = "SGRB" in b.security_code.upper()
        exact = [r for r in parsed.rows if not r.floating and r.coupon_pct is not None and r.coupon_pct.normalize() == coupon
                 and r.maturity_date == b.maturity_date and r.green == green]
        near = [r for r in parsed.rows if r not in exact and (r.maturity_date == b.maturity_date or (
            r.coupon_pct is not None and r.coupon_pct.normalize() == coupon and r.maturity_date.year == b.maturity_date.year))]
        dec = {"bond": b, "exact": exact, "near": near, "checks": {}, "reasons": [], "outcome": None}
        if not exact:
            dec["outcome"] = "ATTRIBUTE_CONFLICT" if near else "NOT_IN_SOURCE"
            if near:
                dec["reasons"].append("ATTRIBUTE_CONFLICT")
            decisions.append(dec)
            continue
        if len(exact) > 1:
            dec["outcome"] = "AMBIGUOUS"
            dec["reasons"].append("AMBIGUOUS_MATCH")
            decisions.append(dec)
            continue
        r = exact[0]
        isin = _normalise(r.isin)
        c = dec["checks"]
        c["coupon"], c["maturity_date"] = "equal", "equal"
        c["type"] = "fixed coupon, green" if green else "fixed coupon"
        if not isin_valid(isin) or not isin.startswith("IN"):
            c["isin"] = "invalid (check digit or country)"
            dec["reasons"].append("INVALID_ISIN")
        else:
            c["isin"] = "valid check digit"
        if b.issue_date is not None:
            c["issue_date"] = "equal" if r.issue_date == b.issue_date else f"differs: source {r.issue_date}, bond {b.issue_date}"
            if r.issue_date != b.issue_date:
                dec["reasons"].append("ATTRIBUTE_CONFLICT")
        else:
            c["issue_date"] = f"bond has none; source {r.issue_date}"
        evs = events.get(b.id, [])
        if evs:
            first_settle = min(e.settlement_date or e.auction_date for e in evs)
            ok = r.issue_date <= first_settle
            c["auction_history"] = "no archived auction settles before the source issue date" if ok else \
                f"auction settling {first_settle} precedes source issue date {r.issue_date}"
            new = [e for e in evs if e.issue_kind == "NEW"]
            if new:
                same = new[0].settlement_date == r.issue_date
                c["new_issue"] = "source issue date equals settlement of RBI's 'New' auction" if same else \
                    f"'New' auction settled {new[0].settlement_date}, source issue date {r.issue_date}"
                ok = ok and same
            if not ok:
                dec["reasons"].append("ATTRIBUTE_CONFLICT")
        else:
            c["auction_history"] = "no archived auctions"
        holder = bond_isins.get(isin)
        verified_elsewhere = [x for x in isin_claims if x.normalized_value == isin and x.status == "VERIFIED" and x.bond_id != b.id]
        if (holder is not None and holder.id != b.id) or verified_elsewhere:
            dec["reasons"].append("ISIN_ALREADY_ASSIGNED")
        own_other = [x for x in isin_claims if x.bond_id == b.id and x.status == "VERIFIED" and x.normalized_value != isin]
        if own_other or (b.isin and b.isin != isin):
            dec["reasons"].append("BOND_HAS_OTHER_ISIN")
        live_other_bond = [x for x in isin_claims if x.normalized_value == isin and x.bond_id not in (None, b.id)
                           and x.status in ("CANDIDATE", "CONFLICT")]
        live_other_isin = [x for x in isin_claims if x.bond_id == b.id and x.normalized_value != isin
                           and x.status in ("CANDIDATE", "CONFLICT")]
        if live_other_bond or live_other_isin:
            dec["reasons"].append("SOURCE_DISAGREEMENT")
        c["not_assigned_elsewhere"] = "yes" if "ISIN_ALREADY_ASSIGNED" not in dec["reasons"] else "no"
        c["name"] = "equal" if r.nomenclature == b.security_code else f"differs: source '{r.nomenclature}'"
        dec["reasons"] = sorted(set(dec["reasons"]))
        if "INVALID_ISIN" in dec["reasons"]:
            dec["outcome"] = "REJECTED"
        elif dec["reasons"]:
            dec["outcome"] = "CONFLICT"
        else:
            dec["outcome"] = "EXACT"
        decisions.append(dec)
    return decisions


def import_outstanding_list(db: Session, data_dir: Path, content: bytes, *, source_url: str = SOURCE_URL,
                            actor: str = "system", dry_run: bool = False) -> dict:
    """Parse, store, match and write claims. With dry_run the caller must roll back; nothing is stored on disk."""
    parsed = parse_outstanding_list(content)
    sha = hashlib.sha256(content).hexdigest()
    rbi = db.scalar(select(m.Provider).where(m.Provider.code == "RBI"))
    doc = None if dry_run else store_document(db, data_dir, content, source_url, parsed.as_of, parsed.heading)
    # lock the dated bonds so a concurrent verification cannot interleave with these decisions
    db.execute(select(m.Bond.id).where(m.Bond.bond_type == "FIXED").with_for_update()).all()
    decisions = match_bonds(db, parsed)

    known = doc or db.scalar(select(m.RawDocument).where(m.RawDocument.provider_id == rbi.id, m.RawDocument.sha256 == sha))
    already = set()
    if known is not None:
        already = {(x.bond_id, x.normalized_value) for x in db.scalars(select(m.SecurityIdentifier).where(
            m.SecurityIdentifier.scheme == "ISIN", m.SecurityIdentifier.source_document_id == known.id)).all()}
    report, written, reviews, skipped = [], 0, 0, 0
    for d in decisions:
        b = d["bond"]
        row = d["exact"][0] if len(d["exact"]) == 1 else None
        entry = {"bond": b.security_code, "bond_id": b.id, "outcome": d["outcome"], "reasons": d["reasons"],
                 "isin": row.isin if row else None, "source_row": row.attributes() if row else None,
                 "checks": d["checks"], "near_misses": [x.attributes() for x in d["near"]],
                 "candidates": [x.attributes() for x in d["exact"]] if len(d["exact"]) > 1 else []}
        report.append(entry)
        if d["outcome"] == "NOT_IN_SOURCE":
            continue  # absence from one list is not evidence of anything; reported only
        claim_rows = d["exact"] if d["exact"] else []
        claim_ids = []
        for r in claim_rows:
            norm = _normalise(r.isin)
            if (b.id, norm) in already:
                skipped += 1
                continue
            status = {"EXACT": "CANDIDATE", "REJECTED": "REJECTED"}.get(d["outcome"], "CONFLICT")
            claim = m.SecurityIdentifier(
                bond_id=b.id, scheme="ISIN", value=r.isin, normalized_value=norm, status=status,
                match_method="EXACT_ATTRIBUTES", confidence="HIGH" if status == "CANDIDATE" else "LOW",
                source_provider_id=rbi.id, source_document_id=doc.id if doc else None,
                source_locator=f"outstanding list as on {parsed.as_of}, table row Sl. No. {r.sl}",
                source_as_of=parsed.as_of,
                source_attributes={**r.attributes(), "source_kind": SOURCE_KIND, "page_sha256": sha,
                                   "acknowledgement": "Source: Reserve Bank of India", "checks": d["checks"]},
                created_by=actor)
            db.add(claim)
            db.flush()
            claim_ids.append(claim.id)
            written += 1
        if d["outcome"] != "EXACT" and (claim_ids or d["outcome"] == "ATTRIBUTE_CONFLICT"):
            for reason in d["reasons"] or ["ATTRIBUTE_CONFLICT"]:
                db.add(m.IdentifierReview(
                    reason=reason, identifier_ids=claim_ids, candidate_bond_ids=[b.id], state="OPEN",
                    details={"bond": b.security_code, "source_kind": SOURCE_KIND, "source_as_of": parsed.as_of.isoformat(),
                             "page_sha256": sha, "checks": d["checks"],
                             "source_rows": [x.attributes() for x in (d["exact"] or d["near"])]}))
                reviews += 1
    counts: dict[str, int] = {}
    for e in report:
        counts[e["outcome"]] = counts.get(e["outcome"], 0) + 1
    bond_isins = {e["isin"] for e in report if e["isin"]}
    result = {"dry_run": dry_run, "source_as_of": parsed.as_of.isoformat(), "page_sha256": sha, "source_rows": len(parsed.rows),
              "footnotes": parsed.footnotes, "raw_document_id": doc.id if doc else None,
              "storage_path": doc.storage_path if doc else None, "bonds_considered": len(report), "outcomes": counts,
              "claims_written": written, "claims_already_present": skipped, "reviews_opened": reviews,
              "source_rows_not_in_master": sum(1 for r in parsed.rows if r.isin not in bond_isins),
              "decisions": report}
    if not dry_run:
        db.add(m.AuditEvent(actor=actor, action="identifiers.import_rbi_outstanding", entity_type="raw_document",
                            entity_id=str(doc.id), outcome="OK" if counts.get("EXACT", 0) == len(report) else "PARTIAL",
                            details={k: v for k, v in result.items() if k != "decisions"}))
    return result
