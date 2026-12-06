"""Validation rules for the manual file importer (CSV / XLSX).

Every rule belongs to one tier:

R  representational, hard: the value can't be stored faithfully in BondCore's columns, or can't be read
   without guessing. The row is rejected.
S  structural, hard: the value contradicts the definition of the instrument or field, independent of
   market levels. The row is rejected.
W  warning, configurable: possible but unusual for BondCore's current data. The row is stored as WARNING.

Only the functions in this module decide what is accepted, so the parser (files.py) and the import
service (services/manual_import.py) can't drift apart. Nothing here touches the database.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from zoneinfo import ZoneInfo

from bondcore.db import models as m

R, S, W = "R", "S", "W"
ERROR, WARNING, INFO = "ERROR", "WARNING", "INFO"

IST = ZoneInfo("Asia/Kolkata")


def clock() -> datetime:
    """Current time; tests replace this function to fix "today"."""
    return datetime.now(timezone.utc)


def today_ist() -> date:
    """Today's date in India. All supported sources publish on Indian business days."""
    return clock().astimezone(IST).date()


@dataclass
class Issue:
    row: int | None  # physical row in the file (header = 1); None for file-level issues
    column: str | None
    code: str
    tier: str  # R / S / W
    severity: str  # ERROR / WARNING / INFO
    message: str
    original_text: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)

    def as_error_line(self) -> str:
        where = f"row {self.row}: " if self.row is not None else ""
        return f"{where}{self.message}"


class RuleError(ValueError):
    """A hard (tier R or S) failure of one value."""

    def __init__(self, code: str, message: str, tier: str = R):
        super().__init__(message)
        self.code = code
        self.tier = tier
        self.message = message


# --------------------------------------------------------------------------- column limits
def _len(col) -> int:
    return col.property.columns[0].type.length


COLUMN_LIMITS = {
    "instrument_ref": _len(m.MarketObservation.instrument_ref),
    "observation_type": _len(m.MarketObservation.observation_type),
    "original_value": _len(m.MarketObservation.original_value),
    "unit": _len(m.MarketObservation.unit),
    "source_identifier": _len(m.MarketObservation.source_identifier),
    "source_url": _len(m.MarketObservation.source_url),
    "raw_title": _len(m.RawDocument.title),
}
_num_type = m.MarketObservation.normalized_value.property.columns[0].type
VALUE_PRECISION, VALUE_SCALE = _num_type.precision, _num_type.scale  # NUMERIC(28,12)
MAX_ABS_VALUE = Decimal(10) ** (VALUE_PRECISION - VALUE_SCALE)  # |v| must stay below 10^16
SOURCE_URL_NAME_MAX = 200  # file name part kept in source_url


def check_length(text: str, field_name: str, column: str | None = None) -> None:
    limit = COLUMN_LIMITS[field_name]
    if len(text) > limit:
        raise RuleError("too_long", f"{column or field_name} is {len(text)} characters; the limit is {limit}")


def short_filename(name: str, limit: int = SOURCE_URL_NAME_MAX) -> str:
    """Shorten a file name to `limit` characters, keeping the extension."""
    name = name.replace("/", "_").replace("\\", "_")
    if len(name) <= limit:
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot or len(ext) > 10:
        return name[:limit]
    return stem[: limit - len(ext) - 1] + "." + ext


# --------------------------------------------------------------------------- numbers
_NON_FINITE = re.compile(r"[+-]?(s?nan\d*|inf|infinity)", re.IGNORECASE)
_GRAMMAR = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?")
_WESTERN = re.compile(r"[+-]?\d{1,3}(,\d{3})+(\.\d+)?")
_INDIAN = re.compile(r"[+-]?\d{1,2}(,\d{2})*,\d{3}(\.\d+)?")
_GROUPISH = re.compile(r"[+-]?[\d,]+(\.\d*)?")


@dataclass
class ParsedNumber:
    value: Decimal  # as written (percent sign removed, not yet divided)
    text: str  # original text, as stored in original_value
    had_percent: bool
    from_float: bool  # an XLSX numeric cell (binary double)


def cell_text(raw) -> str:
    """The original text of a cell, as it will be stored in original_value."""
    if isinstance(raw, float):
        return repr(raw)
    if isinstance(raw, datetime):
        return raw.isoformat(sep=" ")
    if isinstance(raw, date):
        return raw.isoformat()
    return str(raw)


def is_blank(raw) -> bool:
    return raw is None or (isinstance(raw, str) and not raw.strip())


def parse_decimal(raw) -> ParsedNumber:
    """Read one numeric cell exactly. Raises RuleError (tier R) on anything that can't be read without guessing.

    Accepted: optional sign, digits with optional fraction, optional exponent (9.95E1), well-formed Western
    (1,234,567.5) or Indian (12,34,567.5) grouping, and a trailing % (whether % is allowed is decided by
    the caller). Rejected: NaN / Infinity in any spelling (not_finite), malformed grouping or a decimal
    comma (ambiguous_grouping), anything else (not_a_number)."""
    if isinstance(raw, bool):
        raise RuleError("not_a_number", f"not a number: '{raw}'")
    if isinstance(raw, float):
        if raw != raw or raw in (float("inf"), float("-inf")):
            raise RuleError("not_finite", f"not a finite number: '{raw}'")
        text = repr(raw)
        return ParsedNumber(Decimal(text), text, False, True)
    if isinstance(raw, int):
        return ParsedNumber(Decimal(raw), str(raw), False, False)
    if isinstance(raw, Decimal):
        if not raw.is_finite():
            raise RuleError("not_finite", f"not a finite number: '{raw}'")
        return ParsedNumber(raw, str(raw), False, False)
    text = str(raw).strip()  # surrounding spaces carry no meaning and are not kept
    s = text
    had_percent = s.endswith("%")
    if had_percent:
        s = s[:-1].rstrip()
    if _NON_FINITE.fullmatch(s):
        raise RuleError("not_finite", f"not a finite number: '{text}'")
    if "," in s:
        if _WESTERN.fullmatch(s) or _INDIAN.fullmatch(s):
            s = s.replace(",", "")
        elif _GROUPISH.fullmatch(s):
            raise RuleError("ambiguous_grouping",
                            f"'{text}' has a comma that is not a thousands (1,234,567.5) or Indian (12,34,567.5) "
                            "group separator; decimal commas are not accepted")
        else:
            raise RuleError("not_a_number", f"not a number: '{text}'")
    if not _GRAMMAR.fullmatch(s):
        raise RuleError("not_a_number", f"not a number: '{text}'")
    try:
        with localcontext() as ctx:
            ctx.prec = 60
            value = Decimal(s)
    except InvalidOperation as exc:  # pragma: no cover - the grammar check above makes this unreachable
        raise RuleError("not_a_number", f"not a number: '{text}'") from exc
    return ParsedNumber(value, text, had_percent, False)


def to_column(value: Decimal) -> tuple[Decimal, bool]:
    """Fit a normalised value into NUMERIC(28,12). Returns (stored value, rounded?).

    Raises column_capacity when |v| >= 10^16. More than 12 decimal places are rounded half-even; the
    caller records an INFO row and keeps the exact text in original_value."""
    if abs(value) >= MAX_ABS_VALUE:
        raise RuleError("column_capacity", f"{value:E} is too large to store: magnitude must be below 1E+16 "
                                           f"(NUMERIC({VALUE_PRECISION},{VALUE_SCALE}))")
    with localcontext() as ctx:
        ctx.prec = 60
        stored = value.quantize(Decimal(1).scaleb(-VALUE_SCALE), rounding=ROUND_HALF_EVEN)
    if stored == 0:
        stored = abs(stored)  # -0 is stored as 0
    return stored, stored != value


def check_original_text(text: str, column: str) -> None:
    limit = COLUMN_LIMITS["original_value"]
    if len(text) > limit:
        raise RuleError("original_too_long", f"{column}: the cell has {len(text)} characters; original_value holds "
                                             f"{limit}, and the text is never cut")


# --------------------------------------------------------------------------- dates
DATE_FORMATS = ("auto", "YYYY-MM-DD", "DD-MM-YYYY", "DD/MM/YYYY", "DD-Mon-YYYY")
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")
_MON = re.compile(r"(\d{1,2})([- ])([A-Za-z]{3})\2(\d{4})")
_DMY_DASH = re.compile(r"\d{1,2}-\d{1,2}-\d{4}")
_DMY_SLASH = re.compile(r"\d{1,2}/\d{1,2}/\d{4}")
_NUMERIC_DM = re.compile(r"\d{1,2}[-/.]\d{1,2}[-/.]\d{4}")
_MONTHS = {mn: i for i, mn in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def _make_date(y: int, mo: int, d: int, text: str) -> date:
    try:
        return date(y, mo, d)
    except ValueError as exc:
        raise RuleError("invalid_date", f"'{text}' is not a valid date ({exc})") from exc


def _read_form(s: str, form: str, text: str) -> date:
    if form == "YYYY-MM-DD":
        y, mo, d = s.split("-")
        return _make_date(int(y), int(mo), int(d), text)
    if form == "DD-Mon-YYYY":
        mt = _MON.fullmatch(s)
        mon = _MONTHS.get(mt.group(3).lower())
        if mon is None:
            raise RuleError("invalid_date", f"'{text}' has an unknown month abbreviation '{mt.group(3)}'")
        return _make_date(int(mt.group(4)), mon, int(mt.group(1)), text)
    d, mo, y = re.split(r"[-/]", s)
    return _make_date(int(y), int(mo), int(d), text)


def _form_of(s: str) -> str | None:
    if _ISO.fullmatch(s):
        return "YYYY-MM-DD"
    if _MON.fullmatch(s):
        return "DD-Mon-YYYY"
    if _DMY_DASH.fullmatch(s):
        return "DD-MM-YYYY"
    if _DMY_SLASH.fullmatch(s):
        return "DD/MM/YYYY"
    if _NUMERIC_DM.fullmatch(s):
        return "numeric"
    return None


def parse_date(raw, fmt: str = "auto") -> date:
    """Strict date reading. Raises RuleError (tier R).

    auto accepts only forms that can't be misread: YYYY-MM-DD, DD-Mon-YYYY / DD Mon YYYY and true XLSX
    date cells. Every numeric day-month form is refused (ambiguous_date_needs_format), even with a day
    above 12. An explicit format accepts that format and XLSX date cells only."""
    if fmt not in DATE_FORMATS:
        raise ValueError(f"date_format must be one of {', '.join(DATE_FORMATS)}")
    if isinstance(raw, datetime):
        if raw.time() != datetime.min.time() or raw.tzinfo is not None:
            raise RuleError("date_has_time", f"date cell '{raw.isoformat(sep=' ')}' has a time of day; dates must be whole days")
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        raise RuleError("excel_serial_not_date", f"'{raw}' is a number, not a date; format the cell as a date or write YYYY-MM-DD")
    text = str(raw).strip()
    form = _form_of(text)
    if fmt == "auto":
        if form == "YYYY-MM-DD" or form == "DD-Mon-YYYY":
            return _read_form(text, form, text)
        if form is not None:
            raise RuleError("ambiguous_date_needs_format",
                            f"'{text}' is a numeric day-month date, which can be read two ways; choose a date format "
                            "for the upload (DD-MM-YYYY or DD/MM/YYYY) or write YYYY-MM-DD")
        raise RuleError("invalid_date", f"'{text}' is not a date in an accepted form (YYYY-MM-DD or DD-Mon-YYYY)")
    if form == fmt:
        return _read_form(text, form, text)
    if form is not None:
        raise RuleError("date_format_mismatch", f"'{text}' does not match the declared date format {fmt}")
    raise RuleError("invalid_date", f"'{text}' is not a date in the declared format {fmt}")


def min_date_for(provider_code: str, settings) -> tuple[date, str]:
    """The earliest accepted observation date and the setting it comes from."""
    by_provider = settings.import_min_date_by_provider or {}
    if provider_code in by_provider:
        return by_provider[provider_code], f"BONDCORE_IMPORT_MIN_DATE_BY_PROVIDER[{provider_code}]"
    return settings.import_min_date, "BONDCORE_IMPORT_MIN_DATE"


def check_date_range(d: date, today: date, min_date: date, min_source: str) -> None:
    if d > today:
        raise RuleError("future_date", f"{d} is after today ({today}, India time)", S)
    if d < min_date:
        raise RuleError("before_min_date", f"{d} is before the earliest accepted date {min_date} ({min_source})", S)


# --------------------------------------------------------------------------- ISIN
ISIN_RE = re.compile(r"[A-Z]{2}[A-Z0-9]{9}[0-9]")


def _isin_digits(body: str) -> str:
    return "".join(str(int(ch, 36)) for ch in body)


def _luhn_sum(digits: str) -> int:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total


def isin_check_digit(first11: str) -> str:
    """The ISO 6166 check digit for the first 11 characters of an ISIN."""
    return str((10 - _luhn_sum(_isin_digits(first11) + "0") % 10) % 10)


def isin_valid(isin: str) -> bool:
    return bool(ISIN_RE.fullmatch(isin)) and _luhn_sum(_isin_digits(isin)) % 10 == 0


def looks_like_isin(text: str) -> bool:
    return bool(ISIN_RE.fullmatch(text))


def check_isin(isin: str, column: str = "isin") -> str:
    if not ISIN_RE.fullmatch(isin):
        raise RuleError("isin_format", f"{column} '{isin}' is not an ISIN (2 letters, 9 letters or digits, 1 check digit)")
    if not isin_valid(isin):
        raise RuleError("isin_check_digit", f"{column} '{isin}' fails the ISIN check digit (expected {isin_check_digit(isin[:11])})")
    return isin


def normalise_name(text: str) -> str:
    """Security-code comparison key: case ignored, whitespace collapsed. No other reformatting."""
    return " ".join(text.split()).upper()


# --------------------------------------------------------------------------- observation types
CLEAN_PRICE, DIRTY_PRICE, YIELD, ACCRUED, AMOUNT, COUNT = "CLEAN_PRICE", "DIRTY_PRICE", "YIELD", "ACCRUED", "AMOUNT", "COUNT"
PRICE_KINDS = (CLEAN_PRICE, DIRTY_PRICE)
MONETARY_KINDS = (CLEAN_PRICE, DIRTY_PRICE, ACCRUED, AMOUNT)

OBSERVATION_TYPES: dict[str, str] = {
    "CLOSE_PRICE": CLEAN_PRICE,
    "CLEAN_PRICE": CLEAN_PRICE,
    "VALUATION_CLEAN_PRICE": CLEAN_PRICE,
    "DIRTY_PRICE": DIRTY_PRICE,
    "VALUATION_DIRTY_PRICE": DIRTY_PRICE,
    "CLOSE_YIELD": YIELD,
    "YTM": YIELD,
    "VALUATION_YTM": YIELD,
    "PAR_YIELD": YIELD,
    "ZERO_RATE": YIELD,
    "ACCRUED_INTEREST": ACCRUED,
    "TRADED_AMOUNT": AMOUNT,
    "TRADE_COUNT": COUNT,
}
RESERVED_PREFIX = "AUCTION_"  # RBI auction results; curve fitting and market valuation read these by type


def observation_kind(obs_type: str) -> str:
    if obs_type.startswith(RESERVED_PREFIX):
        raise RuleError("reserved_observation_type",
                        f"{obs_type} is reserved for RBI auction data, which feeds model curves and market valuations; "
                        "manual imports can't use AUCTION_* types", S)
    kind = OBSERVATION_TYPES.get(obs_type)
    if kind is None:
        raise RuleError("unknown_observation_type",
                        f"unknown observation_type '{obs_type}'; allowed: {', '.join(OBSERVATION_TYPES)}")
    return kind


def unit_family(unit: str) -> str | None:
    u = unit.lower()
    if "100" in u or "inr" in u or "rupee" in u or "₹" in u:
        return "price"
    if "percent" in u or "%" in u or "pct" in u:
        return "percent"
    if "decimal" in u:
        return "decimal"
    return None


def frequency_from_unit(unit: str) -> int | None:
    u = unit.lower()
    if "s.a." in u or "semi" in u:
        return 2
    if "quarter" in u:
        return 4
    if "monthly" in u:
        return 12
    if "annual" in u or "p.a." in u:
        return 1
    return None


# --------------------------------------------------------------------------- data category per provider
CATEGORIES_BY_PROVIDER = {
    # from providers.py; SYNTHETIC is allowed for every provider because it is never shown as market data
    "FBIL": ("BENCHMARK", "DAILY_CURVE", "SYNTHETIC"),
    "CCIL": ("BENCHMARK", "DAILY_CURVE", "SYNTHETIC"),
    "MANUAL": ("HISTORICAL_OBSERVED", "BENCHMARK", "DAILY_CURVE", "SYNTHETIC"),
}

# documented publication currency, used only when nothing more specific is given (resolution step 4)
PROVIDER_CURRENCY = {"FBIL": "INR", "CCIL": "INR"}
CURRENCY_RE = re.compile(r"[A-Z]{3}")


def check_currency(text: str) -> str:
    if not CURRENCY_RE.fullmatch(text):
        raise RuleError("invalid_currency", f"currency '{text}' must be an ISO 4217 code of 3 upper-case letters (INR)")
    return text


# --------------------------------------------------------------------------- warning thresholds
def thresholds_snapshot(settings, provider_code: str) -> dict:
    """The values in force for one import, copied into ingestion_jobs.parameters.thresholds."""
    floor, source = min_date_for(provider_code, settings)
    return {
        "min_date": floor.isoformat(),
        "min_date_source": source,
        "warn_yield_min": str(settings.import_warn_yield_min),
        "warn_yield_max": str(settings.import_warn_yield_max),
        "warn_price_bands": {k: {kk: (None if vv is None else str(vv)) for kk, vv in v.items()}
                             for k, v in settings.import_warn_price_bands.items()},
        "warn_settlement_days": settings.import_warn_settlement_days,
        "unmatched_policy": settings.import_unmatched_policy,
    }


def pct(value: Decimal) -> str:
    """A decimal rate as a percentage without trailing zeros: 0.075 -> '7.5%'."""
    return f"{(Decimal(value) * 100).normalize():f}%"


def yield_band_issue(value: Decimal, settings) -> str | None:
    lo, hi = settings.import_warn_yield_min, settings.import_warn_yield_max
    if value < lo or value > hi:
        return f"{pct(value)} is outside the warning band {pct(lo)} to {pct(hi)} (BONDCORE_IMPORT_WARN_YIELD_MIN/MAX)"
    return None


def price_band_issue(value: Decimal, price_class: str, settings) -> str | None:
    band = settings.import_warn_price_bands.get(price_class)
    if not band:
        return None
    lo, hi = band.get("min"), band.get("max")
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        return (f"price {value} is outside the {price_class} warning band {lo if lo is not None else '-'} to "
                f"{hi if hi is not None else '-'} (BONDCORE_IMPORT_WARN_PRICE_BANDS)")
    return None
