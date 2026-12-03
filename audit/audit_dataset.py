"""Independent audit of the archived RBI dataset and the observations stored from it.

    python audit/audit_dataset.py                 # archive + database checks
    python audit/audit_dataset.py --live          # also re-download every release from RBI (2 s apart)

Reads data/raw/rbi/manifest.jsonl and the gzipped HTML directly, and the database named by
BONDCORE_DATABASE_URL (read-only queries). Writes audit/out/dataset_audit.json and
audit/out/DATASET_AUDIT.md. Exit code 1 if any hard check fails.

The checks deliberately avoid the ingestion code paths where possible: dates, release numbers
and values are located in the document text with their own regular expressions, and the
database values are compared with the literal text of the source document.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
OUT = ROOT / "audit" / "out"
AUDIT_DATE = date(2026, 12, 3)  # the date this audit was run; nothing may be dated after it
URL_RE = re.compile(r"^https://www\.rbi\.org\.in/scripts/BS_PressReleaseDisplay\.aspx\?prid=(\d+)$")
MONTHS = {m: i + 1 for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                           "September", "October", "November", "December"])}


def text_of(markup: str) -> str:
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", markup)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", html.unescape(t)).replace("\xa0", " ")


def doc_date(text: str) -> date | None:
    m = re.search(r"Date\s*:\s*([A-Z][a-z]+)\.?\s+(\d{1,2}),\s*(\d{4})", text)
    if not m:
        return None
    month = next((v for k, v in MONTHS.items() if k.startswith(m.group(1)[:3])), None)
    return date(int(m.group(3)), month, int(m.group(2))) if month else None


def doc_number(text: str) -> str | None:
    m = re.search(r"Press Release\s*:\s*(\d{4}-\d{4}/\d+)", text)
    return m.group(1) if m else None


def numbers_in(text: str) -> set[str]:
    return set(re.findall(r"-?\d[\d,]*\.?\d*", text))


def norm_num(s: str) -> str:
    s = s.replace(",", "").strip()
    try:
        return format(Decimal(s).normalize(), "f")
    except Exception:  # noqa: BLE001
        return s


def audit_archive(live: bool) -> tuple[list[dict], dict[int, str]]:
    manifest = [json.loads(line) for line in (ROOT / "data/raw/rbi/manifest.jsonl").read_text().splitlines() if line.strip()]
    rows, texts = [], {}
    client = None
    if live:
        import httpx

        client = httpx.Client(timeout=45, headers={"User-Agent": "BondCore/1.0 (provenance audit; low-rate)"}, follow_redirects=False)
    for e in manifest:
        r = {"prid": e["prid"], "category": e["category"], "manifest_published": e["published_date"],
             "source_identifier": e["source_identifier"], "url": e["url"], "problems": []}
        um = URL_RE.match(e["url"])
        if not um or int(um.group(1)) != e["prid"]:
            r["problems"].append("url does not match the RBI press-release pattern for this prid")
        p = ROOT / "data" / e["path"]
        if not p.exists():
            r["problems"].append("archived file missing")
            rows.append(r)
            continue
        raw = gzip.decompress(p.read_bytes())
        sha = hashlib.sha256(raw).hexdigest()
        r["sha256_ok"] = sha == e["sha256"]
        if not r["sha256_ok"]:
            r["problems"].append("sha256 mismatch")
        if f"prid_{e['prid']}_" not in p.name or e["sha256"][:12] not in p.name:
            r["problems"].append("file name does not carry prid and hash prefix")
        markup = raw.decode("utf-8", errors="replace")
        text = text_of(markup)
        texts[e["prid"]] = text
        d = doc_date(text)
        r["document_date"] = d.isoformat() if d else None
        if d is None:
            r["problems"].append("no date found in document")
        else:
            if d.isoformat() != e["published_date"]:
                r["problems"].append(f"document date {d} differs from manifest {e['published_date']}")
            if d > AUDIT_DATE:
                r["problems"].append(f"FUTURE-DATED: document date {d} is after the audit date {AUDIT_DATE}")
        num = doc_number(text)
        r["document_number"] = num
        if num != e["source_identifier"]:
            r["problems"].append(f"press-release number {num} differs from manifest {e['source_identifier']}")
        retrieved = datetime.fromisoformat(e["retrieved_at"])
        r["retrieved_at"] = e["retrieved_at"]
        if retrieved.date() > AUDIT_DATE:
            r["problems"].append("retrieved_at is after the audit date")
        if d and retrieved.date() < d:
            r["problems"].append("retrieved before its own publication date")
        expect = {"GSEC_NOTICE": ("Auction", "Government"), "GSEC_RESULT": ("Auction Result",),
                  "TBILL_NOTICE": ("Treasury Bill",), "TBILL_RESULT": ("Treasury Bills",)}[e["category"]]
        if not all(k.lower() in text.lower() for k in expect):
            r["problems"].append(f"document text does not match category {e['category']}")
        if client is not None:
            try:
                resp = client.get(e["url"])
                live_text = text_of(resp.text)
                r["live_status"] = resp.status_code
                r["live_bytes_identical"] = hashlib.sha256(resp.content).hexdigest() == e["sha256"]
                r["live_date_and_number_match"] = doc_date(live_text) == d and doc_number(live_text) == num
                # compare the numeric content of the page: every number in the archived copy must still be there
                missing = numbers_in(text) - numbers_in(live_text)
                r["live_numbers_missing"] = sorted(missing)[:10]
                if resp.status_code != 200 or not r["live_date_and_number_match"] or missing:
                    r["problems"].append("live copy differs from the archived copy")
            except Exception as exc:  # noqa: BLE001
                r["live_status"] = f"error: {type(exc).__name__}"
                r["problems"].append("live re-download failed")
            time.sleep(2.0)
        rows.append(r)
    if client is not None:
        client.close()
    return rows, texts


def audit_database(texts: dict[int, str]) -> dict:
    from sqlalchemy import select

    from bondcore.db import models as m
    from bondcore.db.session import session_scope
    from bondcore.engine.errors import EngineError
    from bondcore.engine.pricing import yield_from_price
    from bondcore.marketdata.rbi import parse_security_name
    from bondcore.services.bonds import to_engine

    out: dict = {"observations": [], "bonds": [], "rejections": [], "cross_check": []}
    with session_scope() as db:
        docs = {d.id: d for d in db.scalars(select(m.RawDocument)).all()}
        obs = db.scalars(select(m.MarketObservation)).all()
        counts = Counter()
        for o in obs:
            doc = docs.get(o.raw_document_id)
            prid = (o.provenance or {}).get("prid")
            prob = []
            if doc is None or prid not in texts:
                prob.append("observation not linked to an archived document")
            else:
                t = texts[prid]
                if o.instrument_ref and re.sub(r"\s+", " ", o.instrument_ref.split("|")[0]).strip()[:12] not in t:
                    prob.append(f"instrument '{o.instrument_ref}' not found in source text")
                ov = re.sub(r"\s+", " ", o.original_value).strip() if o.original_value else None
                if ov is not None and ov not in t and norm_num(ov) not in {norm_num(x) for x in numbers_in(t)}:
                    prob.append(f"value {o.original_value} not found in source text")
                if o.source_url != doc.source_url:
                    prob.append("source_url differs from the raw document url")
            for label, dt in (("observation_date", o.observation_date), ("settlement_date", o.settlement_date)):
                if dt and dt > AUDIT_DATE:
                    prob.append(f"FUTURE-DATED {label} {dt}")
            if o.retrieved_at and o.retrieved_at.date() > AUDIT_DATE:
                prob.append("retrieved_at after audit date")
            counts["checked"] += 1
            if prob:
                counts["with_problems"] += 1
                out["observations"].append({"id": o.id, "type": o.observation_type, "ref": o.instrument_ref,
                                            "date": o.observation_date.isoformat(), "problems": prob})
        out["observation_counts"] = dict(counts)
        out["observation_dates"] = {"min": min(o.observation_date for o in obs).isoformat(),
                                    "max": max(o.observation_date for o in obs).isoformat(),
                                    "max_settlement": max(o.settlement_date for o in obs if o.settlement_date).isoformat(),
                                    "after_audit_date": sum(1 for o in obs if o.observation_date > AUDIT_DATE),
                                    "settlement_after_audit_date": sum(1 for o in obs if o.settlement_date and o.settlement_date > AUDIT_DATE)}
        out["by_month"] = dict(sorted(Counter(o.observation_date.strftime("%Y-%m") for o in obs
                                              if o.observation_type == "AUCTION_CUTOFF_PRICE").items()))

        # bond master: coupon and maturity year must agree with the security name RBI printed
        for b in db.scalars(select(m.Bond)).all():
            prob = []
            if b.bond_type.value == "FIXED" if hasattr(b.bond_type, "value") else b.bond_type == "FIXED":
                sn = parse_security_name(b.name or b.security_code)
                if sn.coupon_pct is not None and Decimal(str(b.coupon_rate)) * 100 != sn.coupon_pct and Decimal(str(b.coupon_rate)) != sn.coupon_pct:
                    prob.append(f"coupon {b.coupon_rate} vs name {sn.coupon_pct}")
                if sn.maturity_year and b.maturity_date.year != sn.maturity_year:
                    prob.append(f"maturity {b.maturity_date} vs name year {sn.maturity_year}")
                md = b.maturity_date
                forms = {md.strftime(f) for f in ("%B %d, %Y", "%b %d, %Y", "%d/%m/%Y")}
                forms |= {f.replace(" 0", " ") for f in forms}
                if not any(f in t for t in texts.values() for f in forms):
                    prob.append(f"maturity date {b.maturity_date} not found in any archived notice")
            out["bonds"].append({"code": b.security_code, "type": str(getattr(b.bond_type, "value", b.bond_type)),
                                 "coupon": str(b.coupon_rate), "maturity": b.maturity_date.isoformat(), "problems": prob})

        # rejected / flagged records with their stored reasons
        for q in db.scalars(select(m.DataQualityResult).where(m.DataQualityResult.passed.is_(False))).all():
            out["rejections"].append({"check": q.check_name, "severity": str(getattr(q.severity, "value", q.severity)),
                                      "subject": q.subject, "message": q.message})

        # recompute every published cut-off yield from the published price with the engine
        by_key = defaultdict(dict)
        for o in obs:
            if o.bond_id and o.settlement_date and o.observation_type in ("AUCTION_CUTOFF_PRICE", "AUCTION_CUTOFF_YIELD"):
                by_key[(o.bond_id, o.observation_date, o.settlement_date)][o.observation_type] = o
        for (bond_id, d, s), pair in sorted(by_key.items(), key=lambda kv: kv[0][1]):
            if len(pair) < 2:
                continue
            b = pair["AUCTION_CUTOFF_PRICE"].bond
            try:
                y = yield_from_price(to_engine(b), s, Decimal(str(pair["AUCTION_CUTOFF_PRICE"].normalized_value))).ytm
                diff = float((y - Decimal(str(pair["AUCTION_CUTOFF_YIELD"].normalized_value))) * 10000)
            except EngineError as exc:
                diff = None
                out["observations"].append({"id": pair["AUCTION_CUTOFF_PRICE"].id, "problems": [f"engine: {exc}"]})
            out["cross_check"].append({"security": b.security_code, "auction": d.isoformat(), "settlement": s.isoformat(),
                                       "price": str(pair["AUCTION_CUTOFF_PRICE"].original_value),
                                       "published_yield_pct": str(pair["AUCTION_CUTOFF_YIELD"].original_value),
                                       "diff_bp": diff})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="re-download every release from rbi.org.in (2 s apart)")
    args = ap.parse_args()
    import warnings

    warnings.filterwarnings("ignore")
    rows, texts = audit_archive(args.live)
    db = audit_database(texts)
    diffs = [abs(c["diff_bp"]) for c in db["cross_check"] if c["diff_bp"] is not None]
    summary = {
        "audit_date": AUDIT_DATE.isoformat(),
        "documents": len(rows),
        "documents_by_category": dict(Counter(r["category"] for r in rows)),
        "documents_with_problems": sum(1 for r in rows if r["problems"]),
        "sha256_verified": sum(1 for r in rows if r.get("sha256_ok")),
        "document_date_range": [min(r["document_date"] for r in rows if r.get("document_date")),
                                max(r["document_date"] for r in rows if r.get("document_date"))],
        "future_dated_documents": [r["prid"] for r in rows if any("FUTURE" in p for p in r["problems"])],
        "observations": db["observation_counts"],
        "observation_dates": db["observation_dates"],
        "bonds": len(db["bonds"]), "bonds_with_problems": sum(1 for b in db["bonds"] if b["problems"]),
        "yield_cross_check": {"n": len(diffs), "max_abs_bp": max(diffs) if diffs else None,
                              "over_0.5bp": sum(1 for x in diffs if x > 0.5)},
        "failed_quality_checks": dict(Counter(r["check"] for r in db["rejections"])),
        "live": None,
    }
    if args.live:
        summary["live"] = {"http_200": sum(1 for r in rows if r.get("live_status") == 200),
                           "byte_identical": sum(1 for r in rows if r.get("live_bytes_identical")),
                           "date_and_number_match": sum(1 for r in rows if r.get("live_date_and_number_match")),
                           "numbers_all_present": sum(1 for r in rows if r.get("live_status") == 200 and not r.get("live_numbers_missing"))}
    OUT.mkdir(parents=True, exist_ok=True)
    name = "dataset_audit_live.json" if args.live else "dataset_audit.json"
    (OUT / name).write_text(json.dumps({"summary": summary, "documents": rows, **db}, indent=1, default=str))
    print(json.dumps(summary, indent=1))
    hard = summary["documents_with_problems"] or summary["future_dated_documents"] or db["observation_counts"].get("with_problems")
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())
