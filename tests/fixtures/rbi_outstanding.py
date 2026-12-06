"""Synthetic pages shaped like RBI's "List of Government of India Securities outstanding" (Id=1956).

Test fixtures only. ISINs made here start IN999, a range no Government of India security uses, and get a
correct check digit so the importer's other rules can be exercised. They must never reach a real database;
`bondcore identifiers check` reports any IN999 value it finds.
"""

from __future__ import annotations

from datetime import date

from bondcore.marketdata.import_rules import isin_check_digit


def synthetic_isin(n: int) -> str:
    body = f"IN999{n:06d}"
    return body + isin_check_digit(body)


def fmt(d: date) -> str:
    return f"{d.day}-{d:%b-%Y}"


def page(rows: list[tuple], as_of: str = "November 30, 2026", header: list[str] | None = None) -> bytes:
    """rows: (isin, nomenclature, issue date, maturity date[, outstanding]). Dates may be date objects or text."""
    header = header or ["Sl. No.", "ISIN", "Nomenclature", "Date of issue", "Date of maturity", "Outstanding Stock (₹ Crore)#"]
    body = []
    for i, r in enumerate(rows, 1):
        isin, nom, iss, mat, *out = r
        iss = fmt(iss) if isinstance(iss, date) else iss
        mat = fmt(mat) if isinstance(mat, date) else mat
        body.append(f"<tr><td>{i}</td><td>{isin}</td><td>{nom}</td><td>{iss}</td><td>{mat}</td>"
                    f"<td>{out[0] if out else '1,000.000'}</td></tr>")
        if i == 1:
            body.append("<tr><td></td><td></td><td>2027-28</td><td></td><td></td><td></td></tr>")
    head = "".join(f"<td><b>{h}</b></td>" for h in header)
    return (f"<html><body><h2>List of Government of India Securities outstanding as on {as_of}*</h2>"
            f"<table><tr>{head}</tr>{''.join(body)}<tr><td></td><td>Total</td><td></td><td></td><td></td><td>9,999.000</td></tr>"
            f"</table><p>*Excludes special securities,# includes stripped securities</p></body></html>").encode("utf-8")
