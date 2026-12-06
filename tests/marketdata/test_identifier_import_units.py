"""Phase 4: parser for RBI's outstanding-securities page (no database). Synthetic pages only."""

from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from rbi_outstanding import page, synthetic_isin  # noqa: E402

from bondcore.services.identifier_import import SourceFormatError, parse_outstanding_list  # noqa: E402

A, B, C = synthetic_isin(1), synthetic_isin(2), synthetic_isin(3)


def test_parses_fixed_green_frb_and_as_of():
    p = parse_outstanding_list(page([
        (A, "6.57% GS 2033", date(2026, 8, 17), date(2033, 8, 17)),
        (B, "7.50% GOI SGrB 2056", "27-Apr-2026", "27-Apr-2056"),
        (C, "FRB 2031", "7-Dec-2020", "7-Dec-2031"),
        (synthetic_isin(4), "6.01% GS 2028 (C Align)", "8-Aug-2003", "25-Mar-2028"),
    ]))
    assert p.as_of == date(2026, 11, 30) and len(p.rows) == 4
    assert p.footnotes == ["Excludes special securities", "includes stripped securities"]
    r0, r1, r2, r3 = p.rows
    assert (r0.coupon_pct, r0.maturity_date, r0.issue_date, r0.green, r0.floating) == (Decimal("6.57"), date(2033, 8, 17), date(2026, 8, 17), False, False)
    assert r1.green and r1.coupon_pct == Decimal("7.50")
    assert r2.floating and r2.coupon_pct is None
    assert r3.coupon_pct == Decimal("6.01") and r3.nomenclature == "6.01% GS 2028 (C Align)"
    assert r0.attributes()["nomenclature"] == "6.57% GS 2033"


@pytest.mark.parametrize("make,msg", [
    (lambda: page([(A, "6.57% GS 2033", "17-Aug-2026", "17-Aug-2033")]).replace(b"List of Government", b"Table of Government"), "heading"),
    (lambda: page([(A, "6.57% GS 2033", "17-Aug-2026", "17-Aug-2033")],
                  header=["Sl. No.", "ISIN", "Security", "Date of issue", "Date of maturity", "Amount"]), "column header"),
    (lambda: page([(A, "6.57% GS 2033", "17/08/2026", "17-Aug-2033")]), "DD-Mon-YYYY"),
    (lambda: page([(A, "6.57% GS 2033", "17-Aug-2026", "17-Aug-2033"), (A, "6.20% GS 2029", "17-Aug-2026", "17-Aug-2029")]), "more than once"),
    (lambda: page([(A, "GOI Special Bond 2033", "17-Aug-2026", "17-Aug-2033")]), "neither fixed-coupon nor FRB"),
    (lambda: page([]), "no security rows"),
])
def test_rejects_unexpected_layouts(make, msg):
    with pytest.raises(SourceFormatError, match=msg):
        parse_outstanding_list(make())


def test_two_digit_years_are_not_accepted():
    with pytest.raises(SourceFormatError):
        parse_outstanding_list(page([(A, "7.09% GS 2074", "25-Nov-24", "25-Nov-74")]))


def test_isin_is_kept_as_printed():
    p = parse_outstanding_list(page([(A, "6.57% GS 2033", "17-Aug-2026", "17-Aug-2033")]))
    assert p.rows[0].isin == A
