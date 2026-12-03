"""Manual file import (CSV / XLSX) for sources without permitted automated access.

Supported layouts (header names are case-insensitive; see MARKET_DATA_SOURCES.md):

``observations``
    date, instrument, observation_type, value, unit[, settlement_date][, source_reference]
``curve_points``
    curve_date, tenor_years, rate
``nss_params``  (layout of CCIL's published ZCYC parameter table)
    date, beta0 (or ß0/b0), beta1, beta2, beta3, tau1, tau2

The uploader must declare the provider (CCIL / FBIL / MANUAL), the data
category and whether rates are in percent. Every row is validated; invalid
rows are reported and not stored. SYNTHETIC uploads are stored as SYNTHETIC.
"""

from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

ALIASES = {
    "beta0": ("beta0", "ß0", "β0", "b0"),
    "beta1": ("beta1", "ß1", "β1", "b1"),
    "beta2": ("beta2", "ß2", "β2", "b2"),
    "beta3": ("beta3", "ß3", "β3", "b3"),
    "tau1": ("tau1", "τ1", "t1"),
    "tau2": ("tau2", "τ2", "t2"),
}


@dataclass
class ImportReport:
    layout: str
    rows_read: int = 0
    rows_valid: int = 0
    errors: list[str] = field(default_factory=list)
    records: list[dict] = field(default_factory=list)
    sha256: str = ""


def read_table(content: bytes, filename: str) -> list[dict]:
    name = filename.lower()
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            return []
        header = [str(h).strip() if h is not None else "" for h in rows[0]]
        return [{header[i]: r[i] for i in range(len(header))} for r in rows[1:] if any(c is not None for c in r)]
    if name.endswith((".csv", ".txt")):
        text = content.decode("utf-8-sig", errors="strict")
        return [dict(r) for r in csv.DictReader(io.StringIO(text))]
    raise ValueError("Unsupported file type: use .csv or .xlsx")


def _norm_key(k: str) -> str:
    return str(k).strip().lower().replace(" ", "_")


def _get(row: dict, *names):
    low = {_norm_key(k): v for k, v in row.items()}
    for n in names:
        if _norm_key(n) in low and low[_norm_key(n)] not in (None, ""):
            return low[_norm_key(n)]
    return None


def _to_date(v) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip().split(" ")[0]
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unrecognised date '{v}'")


def _to_dec(v) -> Decimal:
    try:
        return Decimal(str(v).replace(",", "").strip())
    except InvalidOperation as exc:
        raise ValueError(f"not a number: '{v}'") from exc


def parse_file(content: bytes, filename: str, layout: str, rates_in_percent: bool) -> ImportReport:
    rep = ImportReport(layout=layout, sha256=hashlib.sha256(content).hexdigest())
    rows = read_table(content, filename)
    scale = Decimal(100) if rates_in_percent else Decimal(1)
    for i, row in enumerate(rows, start=2):
        rep.rows_read += 1
        try:
            if layout == "observations":
                rec = {
                    "date": _to_date(_get(row, "date", "observation_date")),
                    "instrument": str(_get(row, "instrument", "security", "isin")).strip(),
                    "observation_type": str(_get(row, "observation_type", "type")).strip().upper(),
                    "original_value": str(_get(row, "value")),
                    "value": _to_dec(_get(row, "value")),
                    "unit": str(_get(row, "unit") or "").strip(),
                    "settlement_date": _to_date(_get(row, "settlement_date")) if _get(row, "settlement_date") else None,
                    "source_reference": str(_get(row, "source_reference", "source") or ""),
                }
                if rec["instrument"] in ("", "None"):
                    raise ValueError("instrument missing")
                if not rec["unit"]:
                    raise ValueError("unit missing")
                if "YIELD" in rec["observation_type"]:
                    rec["value"] = rec["value"] / scale
            elif layout == "curve_points":
                rec = {
                    "curve_date": _to_date(_get(row, "curve_date", "date")),
                    "tenor_years": float(_to_dec(_get(row, "tenor_years", "tenor"))),
                    "rate": float(_to_dec(_get(row, "rate", "zero_rate", "yield")) / scale),
                }
                if rec["tenor_years"] <= 0:
                    raise ValueError("tenor must be positive")
            elif layout == "nss_params":
                rec = {"date": _to_date(_get(row, "date"))}
                for k, names in ALIASES.items():
                    val = _get(row, *names)
                    if val is None:
                        raise ValueError(f"{k} missing")
                    d = _to_dec(val)
                    rec[k] = float(d if k.startswith("tau") else d / scale)
                if rec["tau1"] <= 0 or rec["tau2"] <= 0:
                    raise ValueError("tau must be positive")
            else:
                raise ValueError(f"unknown layout {layout}")
        except (ValueError, TypeError) as exc:
            rep.errors.append(f"row {i}: {exc}")
            continue
        rep.rows_valid += 1
        rep.records.append(rec)
    return rep


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
