"""Retrieve RBI auction press releases into the local raw archive.

Retrieval is separated from parsing: this module only downloads and archives
(with SHA-256 and a JSONL manifest). The ingestion pipeline then parses the
archived files, which makes every database value reproducible offline.

Usage:
    python -m bondcore.marketdata.rbi_fetch --months 12
    python -m bondcore.marketdata.rbi_fetch --rss          # daily update
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

from bondcore.config import get_settings
from bondcore.logging_setup import configure_logging, get_logger

from .http import ProviderUnavailable
from .rbi import RBIClient, archive_raw

log = get_logger("bondcore.rbi_fetch")


def manifest_path(data_dir: Path) -> Path:
    return data_dir / "raw" / "rbi" / "manifest.jsonl"


def load_manifest(data_dir: Path) -> dict[int, dict]:
    p = manifest_path(data_dir)
    out: dict[int, dict] = {}
    if p.exists():
        for line in p.read_text(encoding="utf8").splitlines():
            if line.strip():
                rec = json.loads(line)
                out[rec["prid"]] = rec
    return out


def _append(data_dir: Path, rec: dict) -> None:
    p = manifest_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf8") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")


def _months_back(n: int, today: date) -> list[tuple[int, int]]:
    out = []
    y, m = today.year, today.month
    for _ in range(n):
        out.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def fetch_items(client: RBIClient, items, data_dir: Path, known: dict[int, dict], stats: dict) -> None:
    for it in items:
        if not it.category or it.prid in known:
            continue
        try:
            doc = client.fetch_release(it.prid, it.title)
        except ProviderUnavailable as exc:
            stats["errors"].append(f"prid {it.prid}: {exc}")
            log.error("rbi.fetch_failed", prid=it.prid, error=str(exc))
            continue
        path = archive_raw(doc, data_dir)
        rec = {
            "prid": it.prid,
            "title": it.title,
            "category": it.category,
            "url": doc.url,
            "source_identifier": doc.source_identifier,
            "published_date": doc.published_date.isoformat() if doc.published_date else None,
            "retrieved_at": doc.retrieved_at.isoformat(),
            "sha256": doc.sha256,
            "path": path.relative_to(data_dir).as_posix(),
        }
        _append(data_dir, rec)
        known[it.prid] = rec
        stats["fetched"] += 1
        log.info("rbi.fetched", prid=it.prid, category=it.category, title=it.title)


def backfill(months: int, data_dir: Path | None = None, client: RBIClient | None = None, today: date | None = None) -> dict:
    s = get_settings()
    data_dir = data_dir or s.data_dir
    client = client or RBIClient(s.rbi_base_url, s.rbi_user_agent, s.rbi_min_request_interval_s, s.rbi_timeout_s)
    known = load_manifest(data_dir)
    stats = {"months": [], "fetched": 0, "errors": [], "already_archived": len(known)}
    for y, m in _months_back(months, today or date.today()):
        try:
            items = client.list_month(y, m)
        except ProviderUnavailable as exc:
            stats["errors"].append(f"listing {y}-{m:02d}: {exc}")
            continue
        relevant = [i for i in items if i.category]
        stats["months"].append({"month": f"{y}-{m:02d}", "listed": len(items), "relevant": len(relevant)})
        fetch_items(client, relevant, data_dir, known, stats)
    stats["requests"] = client.http.requests_made
    return stats


def poll_rss(data_dir: Path | None = None, client: RBIClient | None = None) -> dict:
    s = get_settings()
    data_dir = data_dir or s.data_dir
    client = client or RBIClient(s.rbi_base_url, s.rbi_user_agent, s.rbi_min_request_interval_s, s.rbi_timeout_s)
    known = load_manifest(data_dir)
    stats = {"fetched": 0, "errors": [], "rss_items": 0}
    from .rbi import ListingItem

    rss_items, _ = client.fetch_rss()
    stats["rss_items"] = len(rss_items)
    items = [ListingItem(i["prid"], i["title"], i["category"]) for i in rss_items if i["prid"]]
    fetch_items(client, items, data_dir, known, stats)
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--months", type=int, default=0)
    ap.add_argument("--rss", action="store_true")
    args = ap.parse_args(argv)
    configure_logging(json=False)
    if args.rss:
        print(json.dumps(poll_rss(), indent=2))
    if args.months:
        print(json.dumps(backfill(args.months), indent=2))


if __name__ == "__main__":
    main()
