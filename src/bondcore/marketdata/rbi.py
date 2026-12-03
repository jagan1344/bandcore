"""Reserve Bank of India connector.

Source and permission
---------------------
RBI press releases on primary auctions of Government of India dated securities
and Treasury Bills (https://www.rbi.org.in, "Press Releases"). RBI's website
policy states that material "may be reproduced accurately and without
modification, subject to appropriate acknowledgement of the RBI as the
source". Every stored observation keeps the press-release URL and number.

What is retrieved
-----------------
* Monthly press-release archive listing (the public archive form the website
  itself uses: one GET + one POST per month).
* The individual press-release pages whose titles are auction notices or
  full auction results.
* The official press-release RSS feed (``/pressreleases_rss.xml``) for the
  daily update workflow.

Requests are throttled (default >= 2 s apart), retried with backoff on
429/5xx, and never bypass authentication. Raw pages are archived under
``data/raw/rbi`` with their SHA-256 so every value can be traced back.

What it is NOT
--------------
RBI publishes auction results once per auction (weekly). This is *not* an
intraday or real-time feed and is never labelled as one.
"""

from __future__ import annotations

import gzip
import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .base import ConnectorCapabilities, IngestionMode, RawDoc
from .htmltables import extract_tables, html_to_text
from .http import PoliteClient, ProviderUnavailable

PROVIDER_CODE = "RBI"
LISTING_PATH = "/Scripts/BS_PressReleaseDisplay.aspx"
RELEASE_PATH = "/scripts/BS_PressReleaseDisplay.aspx?prid={prid}"
RSS_PATH = "/pressreleases_rss.xml"

CAPABILITIES = ConnectorCapabilities(
    provider_code=PROVIDER_CODE,
    modes=(IngestionMode.SCHEDULED_BATCH, IngestionMode.POLLING),
    publication_frequency="Per auction: G-Sec auctions weekly (usually Friday), T-Bill auctions weekly (usually Wednesday)",
    realtime=False,
    requires_credentials=False,
    automated_access_permitted=True,
    notes="Reproduction permitted with acknowledgement (RBI website copyright policy). Low-rate polite access.",
)

TITLE_PATTERNS = {
    "GSEC_NOTICE": re.compile(r"^Auction of Government of India Dated Securit(y|ies)\s*$", re.I),
    "GSEC_RESULT": re.compile(r"^Government Stock\s*-\s*Full Auction Results?\s*$", re.I),
    "TBILL_NOTICE": re.compile(r"^Auction of 91-Day.*Treasury Bills\s*$", re.I),
    "TBILL_RESULT": re.compile(r"^Treasury Bills\s*:\s*Full Auction Results?\s*$", re.I),
}

_MONTHS_FMT = ("%B %d, %Y", "%b %d, %Y", "%B %d,%Y", "%b %d,%Y", "%d %B %Y", "%d %b %Y")
DATE_RE = re.compile(r"([A-Z][a-z]{2,8}\.? \d{1,2}, ?\d{4})")
DATE_WITH_DAY_RE = re.compile(r"([A-Z][a-z]{2,8} \d{1,2}, ?\d{4})\s*\((Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\)")
SECURITY_RE = re.compile(r"^(?P<coupon>\d{1,2}\.\d{1,4})\s*%\s*(?P<body>.*?)(?P<year>(19|20)\d{2})\s*$")


def parse_date(text: str) -> date | None:
    t = text.strip().replace(".", "").replace("Sept ", "Sep ")
    for fmt in _MONTHS_FMT:
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


def parse_number(text: str) -> Decimal | None:
    t = text.replace(",", "").replace("₹", "").strip()
    m = re.search(r"-?\d+(\.\d+)?", t)
    if not m:
        return None
    try:
        return Decimal(m.group(0))
    except InvalidOperation:
        return None


# --------------------------------------------------------------------------- page metadata
@dataclass
class ReleaseMeta:
    prid: int
    url: str
    title: str
    pr_date: date | None
    pr_number: str | None


def release_meta(markup: str, prid: int, url: str) -> ReleaseMeta:
    text = html_to_text(markup)
    m = re.search(r"Date\s*:\s*([A-Z][a-z]{2,8} \d{1,2}, \d{4})", text)
    pr_date = parse_date(m.group(1)) if m else None
    n = re.search(r"Press Release\s*:\s*(\d{4}-\d{4}/\d+)", text)
    title = ""
    for tm in re.finditer(r"<td[^>]*class=['\"]?tableheader['\"]?[^>]*>\s*<b>(.*?)</b>", markup, re.S | re.I):
        candidate = html_to_text(tm.group(1))
        if candidate and not candidate.startswith("Date"):
            title = candidate
            break
    return ReleaseMeta(prid, url, title, pr_date, n.group(1) if n else None)


# --------------------------------------------------------------------------- notices
@dataclass
class NoticeSecurity:
    name: str
    notified_amount_cr: Decimal | None
    maturity_date: date | None = None  # dated securities
    tenor_days: int | None = None  # treasury bills


@dataclass
class AuctionNotice:
    kind: str  # GSEC / TBILL
    meta: ReleaseMeta
    auction_date: date | None
    settlement_date: date | None
    securities: list[NoticeSecurity] = field(default_factory=list)


def _main_table(markup: str, must_contain: str) -> list[list[str]] | None:
    for t in extract_tables(markup):
        flat = " ".join(" ".join(r) for r in t)
        if must_contain.lower() in flat.lower() and len(t) >= 2:
            return t
    return None


def parse_gsec_notice(markup: str, meta: ReleaseMeta) -> AuctionNotice:
    table = _main_table(markup, "Date of Repayment")
    notice = AuctionNotice("GSEC", meta, None, None)
    if table is None:
        return notice
    dates_with_day = []
    for row in table:
        for cell in row:
            for m in DATE_WITH_DAY_RE.finditer(cell):
                dates_with_day.append(parse_date(m.group(1)))
        sec_idx = None
        for i, cell in enumerate(row):
            if re.search(r"(%\s*.*\b(GS|SGrB|GOI)\b.*\d{4})|(\bFRB\b.*\d{4})|(^New\b.*\d{4})", cell):
                sec_idx = i
                break
        if sec_idx is None:
            continue
        name = row[sec_idx]
        mat = parse_date(row[sec_idx + 1]) if sec_idx + 1 < len(row) else None
        amt = parse_number(row[sec_idx + 2]) if sec_idx + 2 < len(row) else None
        notice.securities.append(NoticeSecurity(name=name, notified_amount_cr=amt, maturity_date=mat))
    if dates_with_day:
        notice.auction_date = dates_with_day[0]
        notice.settlement_date = dates_with_day[1] if len(dates_with_day) > 1 else None
    return notice


def parse_tbill_notice(markup: str, meta: ReleaseMeta) -> AuctionNotice:
    table = _main_table(markup, "Treasury Bill")
    notice = AuctionNotice("TBILL", meta, None, None)
    if table is None:
        return notice
    dates = []
    for row in table:
        for cell in row:
            for m in DATE_WITH_DAY_RE.finditer(cell):
                dates.append(parse_date(m.group(1)))
        for i, cell in enumerate(row):
            m = re.fullmatch(r"(\d{2,3})\s*-?\s*Day", cell, re.I)
            if m:
                amt = parse_number(row[i + 1]) if i + 1 < len(row) else None
                notice.securities.append(NoticeSecurity(name=f"{m.group(1)}-Day", notified_amount_cr=amt, tenor_days=int(m.group(1))))
                break
    if dates:
        notice.auction_date = dates[0]
        notice.settlement_date = dates[1] if len(dates) > 1 else None
    return notice


# --------------------------------------------------------------------------- results
RESULT_FIELDS = {
    # (section regex, sub-label regex or None) -> field
    "notified_amount_cr": (r"^Notified Amount", None),
    "comp_bids_received_number": (r"^Competitive Bids Received", r"\(i\)\s*Number"),
    "comp_bids_received_amount_cr": (r"^Competitive Bids Received", r"\(ii\)\s*Amount"),
    "comp_bids_accepted_number": (r"^Competitive Bids Accepted", r"\(i\)\s*Number"),
    "comp_bids_accepted_amount_cr": (r"^Competitive Bids Accepted", r"\(ii\)\s*Amount"),
    "noncomp_bids_received_amount_cr": (r"^Non-Competitive Bids Received", r"\(ii\)\s*Amount"),
    "noncomp_bids_accepted_amount_cr": (r"^Non-Competitive Bids Accepted", r"\(ii\)\s*Amount"),
}


@dataclass
class ResultSecurity:
    name: str
    values: dict[str, Decimal | None] = field(default_factory=dict)
    cutoff_price: Decimal | None = None
    cutoff_ytm_pct: Decimal | None = None
    wap: Decimal | None = None
    way_pct: Decimal | None = None
    raw_cells: dict[str, str] = field(default_factory=dict)
    raw: dict[str, str] = field(default_factory=dict)  # field -> exact source cell text


@dataclass
class AuctionResult:
    kind: str
    meta: ReleaseMeta
    securities: list[ResultSecurity]


def parse_full_result(markup: str, meta: ReleaseMeta, kind: str) -> AuctionResult:
    table = _main_table(markup, "Cut-off")
    if table is None:
        return AuctionResult(kind, meta, [])
    header_idx = None
    for i, row in enumerate(table):
        if row and any("Auction Results" in c for c in row):
            header_idx = i
            break
    if header_idx is None:
        return AuctionResult(kind, meta, [])
    header = table[header_idx]
    names = [c for c in header if c and "Auction Results" not in c]
    n = len(names)
    secs = [ResultSecurity(name=nm) for nm in names]
    section = ""
    last_label = ""
    for row in table[header_idx + 1:]:
        if len(row) < n:
            continue
        label_cells = row[:-n]
        vals = row[-n:]
        label = " ".join(c for c in label_cells if c)
        roman = re.match(r"^(I|II|III|IV|V|VI|VII|VIII|IX|X|XI|XII)\.\s*(.*)$", label)
        if roman:
            section = roman.group(2) or section
            sub = ""
        elif label:
            sub = label
        else:
            sub = last_label + " (cont)"
        last_label = label or last_label
        full_label = f"{section} | {sub}".strip()
        for s, v in zip(secs, vals):
            s.raw_cells[full_label] = v
        if re.search(r"Cut-off price", section, re.I):
            for s, v in zip(secs, vals):
                ym = re.search(r"YTM\s*:\s*(-?\d+(\.\d+)?)\s*%", v)
                if ym:
                    s.cutoff_ytm_pct = Decimal(ym.group(1))
                    s.raw["cutoff_ytm_pct"] = v
                elif s.cutoff_price is None and parse_number(v) is not None:
                    s.cutoff_price = parse_number(v)
                    s.raw["cutoff_price"] = v
        elif re.search(r"Weighted Average Price", section, re.I):
            for s, v in zip(secs, vals):
                ym = re.search(r"WAY\s*:\s*(-?\d+(\.\d+)?)\s*%", v)
                if ym:
                    s.way_pct = Decimal(ym.group(1))
                    s.raw["way_pct"] = v
                elif s.wap is None and parse_number(v) is not None:
                    s.wap = parse_number(v)
                    s.raw["wap"] = v
        for fld, (sec_re, sub_re) in RESULT_FIELDS.items():
            if re.match(sec_re, section.strip(), re.I) and (sub_re is None or re.search(sub_re, sub, re.I)):
                if sub_re is None and sub:
                    continue
                for s, v in zip(secs, vals):
                    s.values[fld] = parse_number(v) if v and v not in ("-", "NIL") else None
                    s.raw[fld] = v
    return AuctionResult(kind, meta, secs)


# --------------------------------------------------------------------------- security naming
@dataclass(frozen=True)
class SecurityName:
    raw: str
    coupon_pct: Decimal | None
    maturity_year: int | None
    kind: str  # FIXED / FRB / TBILL / UNKNOWN
    green: bool = False


def parse_security_name(name: str) -> SecurityName:
    n = re.sub(r"\s+", " ", name).strip()
    if re.search(r"\bFRB\b", n):
        y = re.search(r"(20\d{2})", n)
        return SecurityName(n, None, int(y.group(1)) if y else None, "FRB")
    m = SECURITY_RE.match(n)
    if m:
        return SecurityName(n, Decimal(m.group("coupon")), int(m.group("year")), "FIXED", "SGrB" in n)
    if re.fullmatch(r"\d{2,3}-Day", n):
        return SecurityName(n, Decimal(0), None, "TBILL")
    return SecurityName(n, None, None, "UNKNOWN")


# --------------------------------------------------------------------------- network client
@dataclass
class ListingItem:
    prid: int
    title: str
    category: str | None


class RBIClient:
    def __init__(self, base_url: str, user_agent: str, min_interval_s: float = 2.0, timeout_s: float = 45.0,
                 client: PoliteClient | None = None):
        self.base_url = base_url.rstrip("/")
        self.http = client or PoliteClient(user_agent, min_interval_s, timeout_s)

    def close(self):
        self.http.close()

    @staticmethod
    def classify(title: str) -> str | None:
        for cat, pat in TITLE_PATTERNS.items():
            if pat.match(title.strip()):
                return cat
        return None

    @staticmethod
    def parse_listing(markup: str) -> list[ListingItem]:
        items = []
        for prid, title in re.findall(r"href=['\"]?BS_PressReleaseDisplay\.aspx\?prid=(\d+)['\"]?>(.*?)</a>", markup, re.S | re.I):
            t = html.unescape(re.sub(r"<[^>]+>", "", title)).strip()
            items.append(ListingItem(int(prid), t, RBIClient.classify(t)))
        return items

    def list_month(self, year: int, month: int) -> list[ListingItem]:
        url = self.base_url + LISTING_PATH
        resp, _ = self.http.get(url)
        form = {}
        for m in re.finditer(r"<input[^>]*name=\"(__[A-Z]+)\"[^>]*value=\"([^\"]*)\"", resp.text):
            form[m.group(1)] = html.unescape(m.group(2))
        if "__VIEWSTATE" not in form:
            raise ProviderUnavailable("RBI archive form not found; page layout may have changed")
        form.update({"hdnYear": str(year), "hdnMonth": str(month)})
        resp2, _ = self.http.post(url, data=form)
        return self.parse_listing(resp2.text)

    def fetch_release(self, prid: int, title: str | None = None) -> RawDoc:
        url = self.base_url + RELEASE_PATH.format(prid=prid)
        resp, ts = self.http.get(url)
        meta = release_meta(resp.text, prid, url)
        if "BS_PressReleaseDisplay" not in resp.text and not meta.pr_date:
            raise ProviderUnavailable(f"Unexpected content for press release {prid}")
        return RawDoc(PROVIDER_CODE, url, resp.content, ts, resp.headers.get("content-type"),
                      source_identifier=meta.pr_number or f"prid={prid}", title=title or meta.title,
                      published_date=meta.pr_date)

    def fetch_rss(self) -> tuple[list[dict], RawDoc]:
        url = self.base_url + RSS_PATH
        resp, ts = self.http.get(url)
        root = ET.fromstring(resp.content)
        items = []
        for it in root.iter("item"):
            link = it.findtext("link") or ""
            m = re.search(r"prid=(\d+)", link)
            title = html.unescape((it.findtext("title") or "").strip())
            pub = it.findtext("pubDate") or ""
            items.append({"prid": int(m.group(1)) if m else None, "title": title, "pubDate": pub,
                          "category": self.classify(title)})
        return items, RawDoc(PROVIDER_CODE, url, resp.content, ts, resp.headers.get("content-type"), "rss")

    def health_check(self) -> tuple[str, float | None, str]:
        import time

        t0 = time.perf_counter()
        try:
            items, _ = self.fetch_rss()
        except ProviderUnavailable as exc:
            return "DOWN", None, str(exc)
        except ET.ParseError as exc:
            return "DEGRADED", None, f"RSS not parseable: {exc}"
        return "UP", (time.perf_counter() - t0) * 1000, f"RSS reachable, {len(items)} items"


def archive_raw(doc: RawDoc, data_dir: Path) -> Path:
    """Store raw bytes under data/raw/<provider>/ ; filename includes prid and hash prefix."""
    folder = data_dir / "raw" / doc.provider_code.lower()
    folder.mkdir(parents=True, exist_ok=True)
    m = re.search(r"prid=(\d+)", doc.url)
    stem = f"prid_{m.group(1)}" if m else re.sub(r"[^A-Za-z0-9]+", "_", doc.url)[-60:]
    path = folder / f"{stem}_{doc.sha256[:12]}.html.gz"
    if not path.exists():
        # gzip with mtime=0 so archives are byte-reproducible; SHA-256 is of the original bytes
        path.write_bytes(gzip.compress(doc.content, compresslevel=9, mtime=0))
    return path


def read_raw(path: Path) -> bytes:
    data = path.read_bytes()
    return gzip.decompress(data) if path.suffix == ".gz" else data


def tbill_maturity(settlement: date, tenor_days: int) -> date:
    return settlement + timedelta(days=tenor_days)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
