"""Manual file import (CSV / XLSX) for sources without permitted automated access.

Supported layouts (header names are case-insensitive; see MARKET_DATA_SOURCES.md):

``observations``
    date, instrument and/or isin, observation_type, value, unit
    [, settlement_date][, currency][, source_reference]
``curve_points``
    curve_date, tenor_years, rate
``nss_params``  (layout of CCIL's published ZCYC parameter table)
    date, beta0 (or ß0/b0), beta1, beta2, beta3, tau1, tau2

This module reads the file and applies every rule that needs no database (marketdata/import_rules.py
defines the rules and their tiers). Rules that need the bond master (matching, currency, maturity, implied
yield) and the row classification run in services/manual_import.py.

File-level problems raise FileRejected before anything is written. Row problems are collected per row:
every error of a row is recorded, not only the first.
"""

from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal

from bondcore.marketdata import import_rules as ir
from bondcore.marketdata.import_rules import ERROR, INFO, R, S, WARNING, W, Issue, RuleError

ALIASES = {
    "beta0": ("beta0", "ß0", "β0", "b0"),
    "beta1": ("beta1", "ß1", "β1", "b1"),
    "beta2": ("beta2", "ß2", "β2", "b2"),
    "beta3": ("beta3", "ß3", "β3", "b3"),
    "tau1": ("tau1", "τ1", "t1"),
    "tau2": ("tau2", "τ2", "t2"),
}

# canonical column -> accepted header names, per layout
COLUMNS = {
    "observations": {
        "date": ("date", "observation_date"),
        "instrument": ("instrument", "security"),
        "isin": ("isin",),
        "observation_type": ("observation_type", "type"),
        "value": ("value",),
        "unit": ("unit",),
        "settlement_date": ("settlement_date",),
        "currency": ("currency",),
        "source_reference": ("source_reference", "source"),
    },
    "curve_points": {
        "curve_date": ("curve_date", "date"),
        "tenor_years": ("tenor_years", "tenor"),
        "rate": ("rate", "zero_rate", "yield"),
    },
    "nss_params": {"date": ("date",), **ALIASES},
}
REQUIRED = {
    "observations": ("date", "observation_type", "value", "unit"),  # plus instrument or isin
    "curve_points": ("curve_date", "tenor_years", "rate"),
    "nss_params": ("date", "beta0", "beta1", "beta2", "beta3", "tau1", "tau2"),
}
_WIDE_HINT_NAMES = {"price", "clean_price", "dirty_price", "ytm", "yield", "maturity", "maturity_date", "security",
                    "isin", "coupon", "security_description", "rate"}


class FileRejected(ValueError):
    """The whole file is refused (stage S0). Nothing is written."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass
class ParseOptions:
    provider_code: str = "MANUAL"
    date_format: str = "auto"
    compounding: int = 0
    settings: object | None = None  # bondcore.config.Settings; None means the built-in defaults
    today: date | None = None  # None means today in India (import_rules.today_ist)


@dataclass
class Row:
    row: int  # physical row number, header = 1
    cells: dict[str, str]  # header as written -> original cell text
    data: dict = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)

    @property
    def rejected(self) -> bool:
        return any(i.severity == ERROR for i in self.issues)

    @property
    def warned(self) -> bool:
        return any(i.severity == WARNING for i in self.issues)

    def add(self, column: str | None, code: str, tier: str, severity: str, message: str, original: str | None = None):
        self.issues.append(Issue(self.row, column, code, tier, severity, message, original))

    def fail(self, column: str | None, exc: RuleError, original: str | None = None):
        self.add(column, exc.code, exc.tier, ERROR, exc.message, original)


@dataclass
class ImportReport:
    layout: str
    rows_read: int = 0  # data rows (lines with at least one non-blank cell after the header)
    rows_valid: int = 0
    errors: list[str] = field(default_factory=list)
    records: list[dict] = field(default_factory=list)
    sha256: str = ""
    rows: list[Row] = field(default_factory=list)
    file_issues: list[Issue] = field(default_factory=list)
    blank_lines: int = 0
    sheet: str | None = None
    other_sheets: list[str] = field(default_factory=list)
    columns: dict[str, str] = field(default_factory=dict)  # canonical -> header as written
    date_format: str = "auto"

    def all_issues(self) -> list[Issue]:
        out = list(self.file_issues)
        for r in self.rows:
            out.extend(r.issues)
        return out

    def refresh(self) -> None:
        """Recompute errors / records / rows_valid from the rows (after the service adds its own checks)."""
        self.errors = [i.as_error_line() for r in self.rows for i in r.issues if i.severity == ERROR]
        valid = [r for r in self.rows if not r.rejected]
        self.rows_valid = len(valid)
        self.records = [r.data for r in valid]


# --------------------------------------------------------------------------- reading
@dataclass
class Table:
    header: list
    rows: list[tuple[int, list]]
    blank_lines: int
    sheet: str | None = None
    other_sheets: list[str] = field(default_factory=list)
    is_xlsx: bool = False


def read_rows(content: bytes, filename: str) -> Table:
    name = filename.lower()
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        try:
            wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001 - any failure to open means the file is not a workbook
            raise FileRejected("invalid_file", f"not a readable XLSX workbook ({type(exc).__name__})") from exc
        try:
            ws = wb.worksheets[0]
            raw = [list(r) for r in ws.iter_rows(values_only=True)]
            sheet, others = ws.title, [w.title for w in wb.worksheets[1:]]
        finally:
            wb.close()
        is_xlsx = True
    elif name.endswith((".csv", ".txt")):
        try:
            text = content.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError as exc:
            raise FileRejected("invalid_file", f"the file is not UTF-8 text ({exc.reason} at byte {exc.start}); "
                                               "save it as CSV UTF-8") from exc
        try:
            raw = [list(r) for r in csv.reader(io.StringIO(text, newline=""))]
        except csv.Error as exc:
            raise FileRejected("invalid_file", f"the CSV can't be read: {exc}") from exc
        sheet, others, is_xlsx = None, [], False
    else:
        raise FileRejected("invalid_file", "Unsupported file type: use .csv or .xlsx")
    if not raw:
        raise FileRejected("empty_file", "the file is empty")
    header, body = raw[0], raw[1:]
    rows, blank = [], 0
    for i, cells in enumerate(body, start=2):
        if all(ir.is_blank(c) for c in cells):
            blank += 1
        else:
            rows.append((i, cells))
    return Table(header, rows, blank, sheet, others, is_xlsx)


def read_table(content: bytes, filename: str) -> list[dict]:
    """Rows as dicts keyed by the header as written (kept for callers outside the importer)."""
    t = read_rows(content, filename)
    hdr = ["" if h is None else str(h).strip() for h in t.header]
    return [{hdr[i]: (cells[i] if i < len(cells) else None) for i in range(len(hdr))} for _, cells in t.rows]


def _norm_key(k) -> str:
    return "_".join(str(k).strip().lower().split())


def check_header(table: Table, layout: str) -> tuple[dict[str, int], list[str], list[Issue]]:
    """Map the header to canonical columns. Raises FileRejected on any file-level problem."""
    if layout not in COLUMNS:
        raise FileRejected("invalid_request", f"unknown layout {layout}")
    header = ["" if h is None else str(h).strip() for h in table.header]
    if not any(header):
        raise FileRejected("empty_file", "the first line (the header) is empty")
    if not table.rows:
        raise FileRejected("empty_file", "the file has a header but no data rows")
    for idx, h in enumerate(header):
        if not h and any(idx < len(c) and not ir.is_blank(c[idx]) for _, c in table.rows):
            raise FileRejected("blank_header", f"column {idx + 1} has no header but contains data",
                               {"column_number": idx + 1})
    lookup = {_norm_key(a): canon for canon, names in COLUMNS[layout].items() for a in names}
    mapped: dict[str, int] = {}
    seen: dict[str, list[str]] = {}
    unknown: list[str] = []
    for idx, h in enumerate(header):
        if not h:
            continue
        key = lookup.get(_norm_key(h), "?" + _norm_key(h))
        seen.setdefault(key, []).append(h)
        if key.startswith("?"):
            unknown.append(h)
        else:
            mapped[key] = idx
    dups = {k.lstrip("?"): v for k, v in seen.items() if len(v) > 1}
    if dups:
        raise FileRejected("duplicate_columns", "the same column appears more than once: "
                           + "; ".join(" / ".join(v) for v in dups.values()), {"duplicates": dups})
    required = list(REQUIRED[layout])
    missing = [c for c in required if c not in mapped]
    if layout == "observations" and "instrument" not in mapped and "isin" not in mapped:
        missing.insert(1, "instrument (or isin)")
    if missing:
        found = [h for h in header if h]
        expected = list(required) + (["instrument or isin"] if layout == "observations" else [])
        hint = None
        if len(found) == 1 and any(sep in found[0] for sep in (";", "\t", "|")):
            hint = "the header is one cell containing ';', tab or '|': the file looks delimited by something other than commas; save it as comma-separated CSV"
        elif layout == "observations" and {_norm_key(h) for h in found} & _WIDE_HINT_NAMES:
            hint = ("the file looks like one row per security with a column per measure (wide format); this layout needs one "
                    "row per observation with date, instrument, observation_type, value and unit columns")
        msg = f"missing column(s) for layout {layout}: {', '.join(missing)}; found: {', '.join(found)}"
        raise FileRejected("missing_columns", msg + (f". Hint: {hint}" if hint else ""),
                           {"missing": missing, "found": found, "expected": expected, "hint": hint})
    issues = []
    if unknown:
        issues.append(Issue(None, None, "unknown_columns", W, WARNING,
                            f"column(s) not used by layout {layout} and ignored: {', '.join(unknown)}"))
    return mapped, header, issues


# --------------------------------------------------------------------------- row rules
def _cell(cells: list, idx: int | None):
    if idx is None or idx >= len(cells):
        return None
    v = cells[idx]
    return v.strip() if isinstance(v, str) else v


class _Ctx:
    def __init__(self, layout: str, opts: ParseOptions, rates_in_percent: bool):
        from bondcore.config import Settings

        self.layout = layout
        self.opts = opts
        self.settings = opts.settings or Settings.model_construct()  # built-in defaults, no environment needed
        self.today = opts.today or ir.today_ist()
        self.min_date, self.min_source = ir.min_date_for(opts.provider_code, self.settings)
        self.percent = rates_in_percent
        self.float_cells = 0


def _required(row: Row, cells, idx, col: str, code: str = "value_missing"):
    v = _cell(cells, idx)
    if ir.is_blank(v):
        row.add(col, code, R, ERROR, f"{col} missing")
        return None
    return v


def _date(row: Row, cells, idx, col: str, ctx: _Ctx, required: bool = True, range_check: bool = True):
    v = _cell(cells, idx)
    if ir.is_blank(v):
        if required:
            row.add(col, "date_missing", R, ERROR, f"{col} missing")
        return None
    try:
        d = ir.parse_date(v, ctx.opts.date_format)
        if range_check:
            ir.check_date_range(d, ctx.today, ctx.min_date, ctx.min_source)
        return d
    except RuleError as exc:
        row.fail(col, RuleError(exc.code, f"{col}: {exc.message}", exc.tier), ir.cell_text(v))
        return None


def _number(row: Row, cells, idx, col: str, ctx: _Ctx, *, is_rate: bool):
    """Parse a numeric cell and normalise it (percent divided by 100 for rates). Returns
    (stored Decimal, as-written Decimal, original text) or None after recording the error(s)."""
    v = _cell(cells, idx)
    if ir.is_blank(v):
        row.add(col, "value_missing", R, ERROR, f"{col} missing")
        return None
    try:
        pn = ir.parse_decimal(v)
        ir.check_original_text(pn.text, col)
        if pn.had_percent and not (is_rate and ctx.percent):
            raise RuleError("unit_conflict", f"{col}: '{pn.text}' has a % sign, but "
                            + ("the upload declares rates as decimals" if is_rate else "this column is not a rate"))
        normalised = pn.value / 100 if (is_rate and ctx.percent) else pn.value
        stored, rounded = ir.to_column(normalised)
    except RuleError as exc:
        msg = exc.message if exc.message.startswith(col) else f"{col}: {exc.message}"
        row.fail(col, RuleError(exc.code, msg, exc.tier), ir.cell_text(v))
        return None
    if pn.from_float:
        ctx.float_cells += 1
    if rounded:
        row.add(col, "rounded_to_column_scale", R, INFO,
                f"{col}: {normalised} has more than {ir.VALUE_SCALE} decimal places; stored as {stored} (rounded half-even), "
                f"original text '{pn.text}' kept", pn.text)
    return stored, pn.value, pn.text


def _rate_warnings(row: Row, col: str, as_written: Decimal, stored: Decimal, ctx: _Ctx, band: bool = True):
    if ctx.percent and Decimal(0) < as_written <= Decimal("0.30"):
        row.add(col, "looks_like_decimal_yield", W, WARNING,
                f"{col}: {as_written} with rates declared in percent looks like a decimal yield (stored as {stored})")
    elif not ctx.percent and as_written > 1:
        row.add(col, "looks_like_percent", W, WARNING,
                f"{col}: {as_written} with rates declared as decimals looks like a percentage")
    if band:
        msg = ir.yield_band_issue(stored, ctx.settings)
        if msg:
            row.add(col, "yield_band", W, WARNING, f"{col}: {msg}")


def _observation_row(row: Row, cells, cols: dict[str, int], ctx: _Ctx) -> None:
    d = row.data
    d["row"] = row.row
    d["date"] = _date(row, cells, cols.get("date"), "date", ctx)
    # identity: isin is checked only when supplied (an isin cell, or an ISIN-shaped instrument)
    instrument = _cell(cells, cols.get("instrument"))
    isin_cell = _cell(cells, cols.get("isin"))
    instrument = None if ir.is_blank(instrument) else str(instrument).strip()
    isin_cell = None if ir.is_blank(isin_cell) else str(isin_cell).strip()
    supplied_isin = None
    if isin_cell is not None:
        try:
            supplied_isin = ir.check_isin(isin_cell, "isin")
        except RuleError as exc:
            row.fail("isin", exc, isin_cell)
    if instrument is not None and ir.looks_like_isin(instrument):
        try:
            ir.check_isin(instrument, "instrument")
            if supplied_isin is None and isin_cell is None:
                supplied_isin = instrument
            elif supplied_isin is not None and supplied_isin != instrument:
                row.add("instrument", "identifier_conflict", S, ERROR,
                        f"instrument '{instrument}' and isin '{supplied_isin}' are two different ISINs")
        except RuleError as exc:
            row.fail("instrument", exc, instrument)
    ref = instrument if instrument is not None else isin_cell
    if ref is None:
        row.add("instrument", "value_missing", R, ERROR, "instrument missing")
    else:
        try:
            ir.check_length(ref, "instrument_ref", "instrument")
        except RuleError as exc:
            row.fail("instrument", exc, ref[:60] + "...")
    d["instrument"] = ref
    d["name"] = instrument
    d["isin"] = supplied_isin
    # type
    obs_type = _required(row, cells, cols.get("observation_type"), "observation_type")
    kind = None
    if obs_type is not None:
        obs_type = str(obs_type).strip().upper()
        try:
            kind = ir.observation_kind(obs_type)
        except RuleError as exc:
            row.fail("observation_type", exc, obs_type)
    d["observation_type"], d["kind"] = obs_type, kind
    # unit
    unit = _required(row, cells, cols.get("unit"), "unit")
    if unit is not None:
        unit = str(unit).strip()
        try:
            ir.check_length(unit, "unit")
        except RuleError as exc:
            row.fail("unit", exc, unit)
        if kind in ir.PRICE_KINDS and "100" not in unit:
            row.add("unit", "unit_basis_missing", R, ERROR,
                    f"price unit '{unit}' does not state the per-100 basis; prices are per 100 of face value "
                    "(for example 'INR per 100 face (clean)')", unit)
        if kind == ir.YIELD:
            fam = ir.unit_family(unit)
            expected = "percent" if ctx.percent else "decimal"
            if fam is not None and fam != expected:
                row.add("unit", "unit_family_mismatch", W, WARNING,
                        f"unit '{unit}' does not fit a yield declared in {expected}", unit)
    d["unit"] = unit
    # value
    d["original_value"] = d["value"] = None
    parsed = _number(row, cells, cols.get("value"), "value", ctx, is_rate=(kind == ir.YIELD))
    if parsed is not None:
        stored, as_written, text = parsed
        d["value"], d["original_value"] = stored, text
        if kind in ir.PRICE_KINDS and stored <= 0:
            row.add("value", "price_not_positive", S, ERROR, f"price {text} must be above zero", text)
        elif kind == ir.ACCRUED and stored < 0:
            row.add("value", "accrued_negative", W, WARNING, f"accrued interest {text} is negative", text)
        elif kind == ir.AMOUNT and stored < 0:
            row.add("value", "amount_negative", S, ERROR, f"amount {text} can't be negative", text)
        elif kind == ir.COUNT and (stored < 0 or stored != stored.to_integral_value()):
            row.add("value", "count_invalid", S, ERROR, f"count {text} must be a whole number of at least 0", text)
        elif kind == ir.YIELD:
            _rate_warnings(row, "value", as_written, stored, ctx)
    # settlement
    sd = _date(row, cells, cols.get("settlement_date"), "settlement_date", ctx, required=False, range_check=False)
    d["settlement_date"] = sd
    if sd is not None and d["date"] is not None:
        if sd < d["date"]:
            row.add("settlement_date", "settlement_before_date", S, ERROR,
                    f"settlement date {sd} is before the observation date {d['date']}", str(sd))
        elif (sd - d["date"]).days > ctx.settings.import_warn_settlement_days:
            row.add("settlement_date", "settlement_far", W, WARNING,
                    f"settlement date {sd} is {(sd - d['date']).days} days after the observation date "
                    f"(warning above {ctx.settings.import_warn_settlement_days}, BONDCORE_IMPORT_WARN_SETTLEMENT_DAYS)", str(sd))
    # currency (row level); resolution happens in the import service
    cur = _cell(cells, cols.get("currency"))
    d["currency"] = None
    if not ir.is_blank(cur):
        cur = str(cur).strip()
        if kind is not None and kind not in ir.MONETARY_KINDS:
            row.add("currency", "currency_not_applicable", W, INFO,
                    f"currency '{cur}' ignored: {obs_type} is unitless and stored without a currency", cur)
        else:
            try:
                d["currency"] = ir.check_currency(cur)
            except RuleError as exc:
                row.fail("currency", exc, cur)
    src = _cell(cells, cols.get("source_reference"))
    d["source_reference"] = None if ir.is_blank(src) else str(src).strip()
    if d["source_reference"]:
        try:
            ir.check_length(d["source_reference"], "source_identifier", "source_reference")
        except RuleError as exc:
            row.fail("source_reference", exc, d["source_reference"][:60] + "...")
    d["frequency_from_unit"] = ir.frequency_from_unit(unit) if unit else None


def _curve_points_row(row: Row, cells, cols, ctx: _Ctx) -> None:
    d = row.data
    d["row"] = row.row
    d["curve_date"] = _date(row, cells, cols.get("curve_date"), "curve_date", ctx)
    t = _number(row, cells, cols.get("tenor_years"), "tenor_years", ctx, is_rate=False)
    if t is not None:
        if t[0] <= 0:
            row.add("tenor_years", "tenor_not_positive", S, ERROR, f"tenor_years {t[2]} must be above zero", t[2])
        d["tenor_years"] = float(t[0])
    r = _number(row, cells, cols.get("rate"), "rate", ctx, is_rate=True)
    if r is not None:
        d["rate"] = float(r[0])
        d["rate_decimal"] = r[0]
        f = ctx.opts.compounding
        if f in (1, 2, 4, 12) and r[0] <= -f:
            row.add("rate", "yield_domain", S, ERROR, f"rate {r[2]} is at or below -{f * 100}% for compounding {f}", r[2])
        else:
            _rate_warnings(row, "rate", r[1], r[0], ctx)


def _nss_row(row: Row, cells, cols, ctx: _Ctx) -> None:
    d = row.data
    d["row"] = row.row
    d["date"] = _date(row, cells, cols.get("date"), "date", ctx)
    for k in ALIASES:
        is_rate = not k.startswith("tau")
        p = _number(row, cells, cols.get(k), k, ctx, is_rate=is_rate)
        if p is None:
            continue
        d[k] = float(p[0])
        d[k + "_decimal"] = p[0]
        if k.startswith("tau") and p[0] <= 0:
            row.add(k, "tau_not_positive", S, ERROR, f"{k} {p[2]} must be above zero (the NSS formula divides by tau)", p[2])
        if k == "beta0":
            _rate_warnings(row, k, p[1], p[0], ctx)


def _clean_dirty_check(rows: list[Row]) -> None:
    groups: dict[tuple, dict[str, list[Row]]] = {}
    for r in rows:
        d = r.data
        if r.rejected or d.get("kind") not in ir.PRICE_KINDS:
            continue
        key = (ir.normalise_name(d["instrument"]), d["date"], d["settlement_date"])
        groups.setdefault(key, {}).setdefault(d["kind"], []).append(r)
    for g in groups.values():
        for c in g.get(ir.CLEAN_PRICE, []):
            for dr in g.get(ir.DIRTY_PRICE, []):
                if c.data["value"] > dr.data["value"]:
                    msg = (f"clean price {c.data['original_value']} (row {c.row}) is above dirty price "
                           f"{dr.data['original_value']} (row {dr.row}): negative accrued interest is unusual")
                    for r in (c, dr):
                        if not any(i.code == "clean_above_dirty" for i in r.issues):
                            r.add("value", "clean_above_dirty", W, WARNING, msg)


def parse_file(content: bytes, filename: str, layout: str, rates_in_percent: bool,
               options: ParseOptions | None = None) -> ImportReport:
    opts = options or ParseOptions()
    if opts.date_format not in ir.DATE_FORMATS:
        raise FileRejected("invalid_request", f"date_format must be one of {', '.join(ir.DATE_FORMATS)}")
    rep = ImportReport(layout=layout, sha256=hashlib.sha256(content).hexdigest(), date_format=opts.date_format)
    if layout not in COLUMNS:
        raise FileRejected("invalid_request", f"unknown layout {layout}")
    table = read_rows(content, filename)
    cols, header, issues = check_header(table, layout)
    rep.file_issues.extend(issues)
    rep.sheet, rep.other_sheets, rep.blank_lines = table.sheet, table.other_sheets, table.blank_lines
    rep.columns = {k: header[i] for k, i in cols.items()}
    if table.other_sheets:
        rep.file_issues.append(Issue(None, None, "other_sheets_ignored", W, WARNING,
                                     f"only the first sheet '{table.sheet}' was read; ignored: {', '.join(table.other_sheets)}"))
    ctx = _Ctx(layout, opts, rates_in_percent)
    handler = {"observations": _observation_row, "curve_points": _curve_points_row, "nss_params": _nss_row}[layout]
    width = len(header)
    for n, cells in table.rows:
        row = Row(n, {header[i] or f"column {i + 1}": ir.cell_text(c) for i, c in enumerate(cells[:width]) if c is not None})
        rep.rows.append(row)
        extra = [c for c in cells[width:] if not ir.is_blank(c)]
        if extra:
            row.add(None, "too_many_cells", R, ERROR,
                    f"row has {width + len(extra)} cells with data but the header has {width} columns")
        handler(row, cells, cols, ctx)
    if layout == "observations":
        _clean_dirty_check(rep.rows)
    if ctx.float_cells:
        rep.file_issues.append(Issue(None, None, "xlsx_binary_float", R, INFO,
                                     f"{ctx.float_cells} numeric cell(s) were XLSX numbers, which Excel stores as binary "
                                     "floating point (about 15-17 significant digits); they were read in their shortest exact "
                                     "form. Text cells or CSV keep exact decimals."))
    rep.rows_read = len(rep.rows)
    rep.refresh()
    return rep


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
