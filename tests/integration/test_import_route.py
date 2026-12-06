"""Route tests for POST /market-data/import (matrix sections B-J in
investigations/fbil-2026-12-05/TEST_MATRIX.md). Every input is synthetic; instruments are TEST bonds created
here. Each test uses its own dates or instruments, so tests don't depend on each other's stored rows."""

from __future__ import annotations

import csv
import errno
import hashlib
import io
import os
import threading
import time
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import event, func, select

from bondcore.db import models as m
from bondcore.marketdata import import_rules as ir
from bondcore.services import manual_import as mi

API = "/api/v1"
PU = "INR per 100 face (clean)"
HDR = "date,instrument,observation_type,value,unit"
NOW = datetime(2026, 12, 5, 4, 30, tzinfo=timezone.utc)  # 10:00 IST

ISIN_A = "ZZ0000000A1" + ir.isin_check_digit("ZZ0000000A1")
ISIN_B = "ZZ0000000B2" + ir.isin_check_digit("ZZ0000000B2")
ISIN_SPARE = "ZZ0000000C3" + ir.isin_check_digit("ZZ0000000C3")
BAD_ISIN = ISIN_SPARE[:11] + str((int(ISIN_SPARE[11]) + 1) % 10)


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(ir, "clock", lambda: NOW)


def db_session():
    from bondcore.db.session import get_sessionmaker

    return get_sessionmaker()()


def scalar(stmt):
    s = db_session()
    try:
        return s.scalar(stmt)
    finally:
        s.close()


def rows_of(stmt):
    s = db_session()
    try:
        return s.scalars(stmt).all()
    finally:
        s.close()


@pytest.fixture(scope="module")
def bonds(client, admin):
    """Synthetic bond master rows for these tests."""
    specs = [
        dict(security_code="7.10% TEST 2034", issuer="Test Issuer", coupon_pct="7.10", maturity_date="2034-04-08", issue_date="2024-04-08"),
        dict(security_code="6.79% TEST 2031", issuer="Test Issuer", coupon_pct="6.79", maturity_date="2031-05-15", issue_date="2021-05-15"),
        dict(security_code="TEST TBILL 2027-03-04", issuer="Test Issuer", bond_type="TBILL", coupon_pct="0",
             maturity_date="2027-03-04", issue_date="2026-09-03", day_count="ACT/365F"),
        dict(security_code="TEST ZERO 2075", issuer="Test Issuer", bond_type="ZERO", coupon_pct="0", maturity_date="2075-06-01",
             issue_date="2025-06-01"),
        dict(security_code="7.20% TEST ISIN 2036", issuer="Test Issuer", coupon_pct="7.20", maturity_date="2036-06-01",
             issue_date="2026-06-01", isin=ISIN_A),
        dict(security_code="7.25% TEST ISIN 2037", issuer="Test Issuer", coupon_pct="7.25", maturity_date="2037-06-01",
             issue_date="2026-06-01", isin=ISIN_B),
        dict(security_code="6.00% TEST MATURED 2026", issuer="Test Issuer", coupon_pct="6.00", maturity_date="2026-06-01",
             issue_date="2021-06-01"),
        dict(security_code="7.00% TEST WI 2040", issuer="Test Issuer", coupon_pct="7.00", maturity_date="2040-12-20",
             issue_date="2026-12-20"),
    ]
    for b in specs:
        r = client.post(f"{API}/bonds", headers=admin, json=b)
        assert r.status_code in (201, 409), r.text
    s = db_session()
    try:
        issuer = s.scalar(select(m.Issuer).where(m.Issuer.name == "Test Issuer"))
        for code, btype in (("7.30% TEST NP 2035", "FIXED"), ("TEST NP TBILL 2027", "TBILL"), ("TEST FRB 2033", "FRB")):
            if s.scalar(select(m.Bond).where(m.Bond.security_code == code)) is None:
                s.add(m.Bond(security_code=code, name=code, issuer_id=issuer.id, bond_type=btype, coupon_rate=Decimal("0.073"),
                             frequency=2, maturity_date=date(2035, 1, 1), day_count="30E/360", priceable=False,
                             notes="synthetic, not priceable"))
        s.commit()
    finally:
        s.close()
    return True


def upload(client, admin, content, name="t.csv", **form):
    data = {"layout": "observations", "provider_code": "MANUAL", "data_category": "SYNTHETIC", "rates_in_percent": "true",
            "compounding": "0", "source_reference": "synthetic route test", "date_format": "auto", "currency": "INR"}
    data.update({k: v for k, v in form.items() if v is not None})
    for k in [k for k, v in form.items() if v is None]:
        data.pop(k, None)
    if isinstance(content, str):
        content = content.encode()
    return client.post(f"{API}/market-data/import", headers=admin, files={"file": (name, content, "text/csv")}, data=data)


def ok(r) -> dict:
    assert r.status_code == 200, r.text
    return r.json()


def doc(*lines, header=HDR) -> str:
    return header + "\n" + "\n".join(lines) + "\n"


def codes_by_row(body) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for i in body["issues"]:
        out.setdefault(i["row"], []).append(i["code"])
    return out


def summary(body) -> dict:
    return body["job"]["parameters"]["summary"]


def check_invariant(body):
    s = summary(body)
    assert s["data_rows"] == sum(s[k] for k in mi.PARTITION)


def job_obs(job_id):
    return rows_of(select(m.MarketObservation).where(m.MarketObservation.ingestion_job_id == job_id)
                   .order_by(m.MarketObservation.id))


def manual_dir(seeded_db) -> Path:
    return seeded_db["data_dir"] / "raw" / "manual"


def staging_files(seeded_db):
    d = manual_dir(seeded_db) / ".staging"
    return list(d.glob("*")) if d.is_dir() else []


def n_jobs():
    return scalar(select(func.count()).select_from(m.IngestionJob))


def n_audit(action):
    return scalar(select(func.count()).select_from(m.AuditEvent).where(m.AuditEvent.action == action))


# --------------------------------------------------------------------------- B. prices by class
class TestPrices:
    def one(self, client, admin, line, **form):
        body = ok(upload(client, admin, doc(line), **form))
        check_invariant(body)
        return body, codes_by_row(body).get(2, [])

    def test_b1_b4_b5_b16_coupon_bond(self, client, admin, bonds):
        body, c = self.one(client, admin, f"2026-11-02,7.10% TEST 2034,CLEAN_PRICE,99.50,{PU}")
        assert c == [] and summary(body)["inserted_valid"] == 1
        o = job_obs(body["job"]["id"])[0]
        assert o.bond_id is not None and o.currency == "INR" and o.provenance["currency_source"] == "upload_form"
        assert Decimal(o.provenance["implied_yield"]) > Decimal("0.07")
        _, c = self.one(client, admin, f"2026-11-03,7.10% TEST 2034,CLEAN_PRICE,30,{PU}")
        assert c == ["implied_yield_band"]
        _, c = self.one(client, admin, f"2026-11-04,7.10% TEST 2034,CLEAN_PRICE,180,{PU}")
        assert c == ["implied_yield_band"]
        _, c = self.one(client, admin, f"2026-11-05,7.10% TEST 2034,CLEAN_PRICE,0.0001,{PU}")
        assert "implied_yield_unsolved" in c and "price_band" in c  # no implied yield, so the class band applies

    def test_b2_b3_not_positive(self, client, admin, bonds):
        body, c = self.one(client, admin, f"2026-11-06,7.10% TEST 2034,CLEAN_PRICE,0,{PU}")
        assert c == ["price_not_positive"] and body["job"]["status"] == "FAILED"

    def test_b6_b9_b18_bands_for_non_priceable(self, client, admin, bonds):
        for d, v, warn in (("2026-11-02", "49.99", True), ("2026-11-03", "50", False), ("2026-11-04", "150", False),
                           ("2026-11-05", "150.01", True)):
            _, c = self.one(client, admin, f"{d},7.30% TEST NP 2035,CLEAN_PRICE,{v},{PU}")
            assert ("price_band" in c) is warn and "implied_yield_skipped" in c
        _, c = self.one(client, admin, f"2026-11-02,TEST NP TBILL 2027,CLEAN_PRICE,79.99,{PU}")
        assert "price_band" in c

    def test_b18_configured_band(self, client, admin, bonds, monkeypatch):
        from bondcore.config import get_settings

        monkeypatch.setenv("BONDCORE_IMPORT_WARN_PRICE_BANDS", '{"FIXED": {"min": 90, "max": 110}}')
        get_settings.cache_clear()
        try:
            body, c = self.one(client, admin, f"2026-11-06,7.30% TEST NP 2035,CLEAN_PRICE,89,{PU}")
        finally:
            monkeypatch.delenv("BONDCORE_IMPORT_WARN_PRICE_BANDS")
            get_settings.cache_clear()
        assert "price_band" in c
        assert body["job"]["parameters"]["thresholds"]["warn_price_bands"]["FIXED"] == {"min": "90", "max": "110"}

    def test_b7_b8_tbill(self, client, admin, bonds):
        _, c = self.one(client, admin, f"2026-11-27,TEST TBILL 2027-03-04,CLEAN_PRICE,98.50,{PU}")
        assert c == []
        _, c = self.one(client, admin, f"2026-11-26,TEST TBILL 2027-03-04,CLEAN_PRICE,100,{PU}")
        assert "above_redemption" not in c  # 100 is the redemption amount (implied yield 0%, outside the yield band)
        body, c = self.one(client, admin, f"2026-11-25,TEST TBILL 2027-03-04,CLEAN_PRICE,100.01,{PU}")
        assert "above_redemption" in c
        msg = next(i["message"] for i in body["issues"] if i["code"] == "above_redemption")
        assert "implied yield -" in msg

    def test_b10_b11_zero(self, client, admin, bonds):
        _, c = self.one(client, admin, f"2026-11-27,TEST ZERO 2075,CLEAN_PRICE,4.20,{PU}")
        assert c == []
        _, c = self.one(client, admin, f"2026-11-26,TEST ZERO 2075,CLEAN_PRICE,100.5,{PU}")
        assert "above_redemption" in c

    def test_b12_unknown_instrument_has_no_band(self, client, admin, bonds):
        for d, v in (("2026-11-02", "0.5"), ("2026-11-03", "5000")):
            _, c = self.one(client, admin, f"{d},TEST UNKNOWN B12,CLEAN_PRICE,{v},{PU}")
            assert c == ["instrument_not_in_bond_master"]

    def test_b13_clean_above_dirty(self, client, admin, bonds):
        body = ok(upload(client, admin, doc(f"2026-11-02,6.79% TEST 2031,DIRTY_PRICE,100.2,INR per 100 face (dirty)",
                                            f"2026-11-02,6.79% TEST 2031,CLEAN_PRICE,101.0,{PU}")))
        c = codes_by_row(body)
        assert "clean_above_dirty" in c[2] and "clean_above_dirty" in c[3] and body["job"]["inserted"] == 2

    def test_b17_frb_not_modelled(self, client, admin, bonds):
        body, c = self.one(client, admin, f"2026-11-02,TEST FRB 2033,CLEAN_PRICE,99,{PU}")
        assert c == ["implied_yield_skipped"] and summary(body)["inserted_valid"] == 1
        o = job_obs(body["job"]["id"])[0]
        assert o.validation_status == m.ValidationStatus.VALID
        assert "implied-yield check skipped: FRB not modelled" in o.validation_messages


# --------------------------------------------------------------------------- C/D. yields and dates with the bond master
class TestYieldsAndDates:
    def test_c2_c3_c4_c5_domain(self, client, admin, bonds):
        body = ok(upload(client, admin, doc("2026-11-10,7.10% TEST 2034,CLOSE_YIELD,-150,percent s.a.",
                                            "2026-11-11,7.10% TEST 2034,CLOSE_YIELD,-200,percent s.a.",
                                            "2026-11-10,TEST UNKNOWN C4,CLOSE_YIELD,-100,percent",
                                            "2026-11-11,TEST UNKNOWN C4,CLOSE_YIELD,-99.99,percent")))
        c = codes_by_row(body)
        assert "yield_domain" not in c[2] and "yield_band" in c[2]
        assert "yield_domain" in c[3] and "yield_domain" in c[4]
        assert "yield_domain" not in c[5] and "yield_band" in c[5]
        assert summary(body)["rejected"] == 2 and body["job"]["inserted"] == 2
        assert all(o.currency is None and o.provenance["currency_source"] == "not_applicable" for o in job_obs(body["job"]["id"]))

    def test_d20_after_maturity_d21_when_issued(self, client, admin, bonds):
        body = ok(upload(client, admin, doc(f"2026-11-10,6.00% TEST MATURED 2026,CLEAN_PRICE,99,{PU}",
                                            f"2026-11-10,7.00% TEST WI 2040,CLEAN_PRICE,99,{PU}")))
        c = codes_by_row(body)
        assert c[2] == ["after_maturity"] and "before_issue_date" in c[3]

    def test_d15_future_and_d18_fbil_floor(self, client, admin, bonds):
        body = ok(upload(client, admin, doc(f"2026-12-06,TEST D15,CLEAN_PRICE,99,{PU}", f"2018-03-30,TEST D18,CLEAN_PRICE,99,{PU}",
                                            f"2018-03-31,TEST D18,CLEAN_PRICE,99,{PU}"),
                         provider_code="FBIL", data_category="BENCHMARK"))
        c = codes_by_row(body)
        assert c[2] == ["future_date"] and c[3] == ["before_min_date"] and "before_min_date" not in c.get(4, [])
        assert body["job"]["parameters"]["thresholds"]["min_date"] == "2018-03-31"


# --------------------------------------------------------------------------- E. currency
class TestCurrency:
    def cur(self, client, admin, line, header=HDR, **form):
        body = ok(upload(client, admin, doc(line, header=header), **form))
        obs = job_obs(body["job"]["id"])
        return body, (obs[0].currency, obs[0].provenance["currency_source"]) if obs else None

    def test_e1_to_e11(self, client, admin, bonds):
        hc = HDR + ",currency"
        assert self.cur(client, admin, f"2026-10-20,6.79% TEST 2031,CLEAN_PRICE,99,{PU}")[1] == ("INR", "upload_form")
        assert self.cur(client, admin, f"2026-10-21,6.79% TEST 2031,CLEAN_PRICE,99,{PU}", currency=None)[1] == ("INR", "bond_master")
        body, res = self.cur(client, admin, f"2026-10-20,TEST E3,CLEAN_PRICE,99,{PU}", currency=None)
        assert res is None and codes_by_row(body)[2] == ["instrument_not_in_bond_master", "currency_unresolved"]
        assert self.cur(client, admin, f"2026-10-20,TEST E4,CLEAN_PRICE,99,{PU}", currency=None, provider_code="FBIL",
                        data_category="BENCHMARK")[1] == ("INR", "provider_default:FBIL")
        assert self.cur(client, admin, f"2026-10-20,TEST E5,CLEAN_PRICE,99,{PU}", currency=None, provider_code="CCIL",
                        data_category="BENCHMARK")[1] == ("INR", "provider_default:CCIL")
        body, res = self.cur(client, admin, f"2026-10-22,6.79% TEST 2031,CLEAN_PRICE,99,{PU},USD", header=hc, currency=None)
        assert res is None and codes_by_row(body)[2] == ["currency_mismatch"]
        assert self.cur(client, admin, f"2026-10-20,TEST E8,CLEAN_PRICE,99,{PU},USD", header=hc, currency=None)[1] == ("USD", "row")
        assert self.cur(client, admin, f"2026-10-21,TEST E8,CLEAN_PRICE,99,{PU},EUR", header=hc)[1] == ("EUR", "row")
        assert self.cur(client, admin, f"2026-10-21,TEST E4,CLEAN_PRICE,99,{PU}", currency="USD", provider_code="FBIL",
                        data_category="BENCHMARK")[1] == ("USD", "upload_form")

    def test_invalid_form_currency(self, client, admin, bonds):
        r = upload(client, admin, doc(f"2026-10-20,X,CLEAN_PRICE,99,{PU}"), currency="inr")
        assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_currency"


# --------------------------------------------------------------------------- F. identity
class TestIdentity:
    def test_f1_f2_f3_names(self, client, admin, bonds):
        body = ok(upload(client, admin, doc(f"2026-10-01,6.79% TEST 2031,CLEAN_PRICE,99,{PU}",
                                            f"2026-10-02,  6.79%   test 2031 ,CLEAN_PRICE,99,{PU}",
                                            f"2026-10-01,06.79 GS 2031,CLEAN_PRICE,99,{PU}")))
        c = codes_by_row(body)
        assert 2 not in c and 3 not in c and c[4] == ["instrument_not_in_bond_master"]
        o = job_obs(body["job"]["id"])
        assert o[0].bond_id == o[1].bond_id and o[2].bond_id is None and o[0].provenance["matched_by"] == "security_code"

    def test_f4_f10_isin(self, client, admin, bonds):
        body = ok(upload(client, admin, doc(f"2026-10-03,{ISIN_A},CLEAN_PRICE,99,{PU}")))
        o = job_obs(body["job"]["id"])[0]
        assert o.bond_id is not None and o.provenance["matched_by"] == "isin" and o.provenance["supplied_isin"] == ISIN_A
        body = ok(upload(client, admin, doc(f"2026-10-04,{ISIN_A},CLEAN_PRICE,99,{PU}", header="date,isin,observation_type,value,unit")))
        assert job_obs(body["job"]["id"])[0].bond_id == o.bond_id

    def test_f6_supplied_isin_never_written(self, client, admin, bonds):
        h = "date,instrument,isin,observation_type,value,unit"
        body = ok(upload(client, admin, doc(f"2026-10-05,6.79% TEST 2031,{ISIN_SPARE},CLEAN_PRICE,99,{PU}", header=h)))
        o = job_obs(body["job"]["id"])[0]
        assert o.bond_id is not None and o.provenance["supplied_isin"] == ISIN_SPARE
        assert scalar(select(m.Bond.isin).where(m.Bond.security_code == "6.79% TEST 2031")) is None

    def test_f5_f7_f9(self, client, admin, bonds):
        h = "date,instrument,isin,observation_type,value,unit"
        body = ok(upload(client, admin, doc(f"2026-10-06,{BAD_ISIN},,CLEAN_PRICE,99,{PU}",
                                            f"2026-10-06,6.79% TEST 2031,{BAD_ISIN},CLEAN_PRICE,99,{PU}",
                                            f"2026-10-06,7.25% TEST ISIN 2037,{ISIN_A},CLEAN_PRICE,99,{PU}", header=h)))
        c = codes_by_row(body)
        assert c[2] == ["isin_check_digit"] and c[3] == ["isin_check_digit"] and c[4] == ["identifier_conflict"]

    def test_f14_unmatched_policy_reject(self, client, admin, bonds, monkeypatch):
        from bondcore.config import get_settings

        monkeypatch.setenv("BONDCORE_IMPORT_UNMATCHED_POLICY", "reject")
        get_settings.cache_clear()
        try:
            body = ok(upload(client, admin, doc(f"2026-10-07,TEST F14,CLEAN_PRICE,99,{PU}")))
        finally:
            monkeypatch.delenv("BONDCORE_IMPORT_UNMATCHED_POLICY")
            get_settings.cache_clear()
        assert codes_by_row(body)[2] == ["instrument_not_in_bond_master"] and body["job"]["rejected"] == 1

    def test_f15_bond_creation(self, client, admin):
        r = client.post(f"{API}/bonds", headers=admin, json=dict(security_code="7.40% TEST F15 2039", issuer="Test Issuer",
                                                                  coupon_pct="7.4", maturity_date="2039-01-01", isin=BAD_ISIN))
        assert r.status_code == 422
        r = client.post(f"{API}/bonds", headers=admin, json=dict(security_code="7.40% TEST F15 2039", issuer="Test Issuer",
                                                                  coupon_pct="7.4", maturity_date="2039-01-01"))
        assert r.status_code in (201, 409)


# --------------------------------------------------------------------------- G. file level
class TestFileLevel:
    def test_g6_g7_category(self, client, admin, seeded_db):
        before_jobs, before_audit = n_jobs(), n_audit("market_data.import_rejected")
        r = upload(client, admin, doc(f"2026-10-01,X,CLEAN_PRICE,99,{PU}"), provider_code="FBIL", data_category="HISTORICAL_OBSERVED")
        assert r.status_code == 422 and r.json()["error"]["code"] == "category_not_allowed_for_provider"
        assert n_jobs() == before_jobs and n_audit("market_data.import_rejected") == before_audit + 1
        ok(upload(client, admin, doc(f"2026-10-01,TEST G7,CLEAN_PRICE,99,{PU}"), provider_code="FBIL", data_category="BENCHMARK"))

    def test_g8_missing_columns_is_file_level(self, client, admin, seeded_db):
        before = n_jobs()
        r = upload(client, admin, "date,instrument,observation_type,value\n2026-10-01,X,CLEAN_PRICE,99\n")
        err = r.json()["error"]
        assert r.status_code == 422 and err["code"] == "missing_columns" and err["details"]["missing"] == ["unit"]
        assert err["request_id"] and n_jobs() == before

    def test_g17_too_large(self, client, admin):
        r = upload(client, admin, b"x" * (5 * 1024 * 1024 + 1))
        assert r.status_code == 413

    def test_g19_long_filename(self, client, admin, bonds):
        name = "n" * 596 + ".csv"
        body = ok(upload(client, admin, doc(f"2026-10-08,TEST G19,CLEAN_PRICE,99,{PU}"), name=name))
        o = job_obs(body["job"]["id"])[0]
        assert o.source_url.startswith("upload:") and len(o.source_url) == len("upload:") + 200 and o.source_url.endswith(".csv")


# --------------------------------------------------------------------------- H. row accounting
H_STORED = doc(f"2026-09-01,7.10% TEST 2034,CLEAN_PRICE,99.5,{PU}", f"2026-09-02,7.10% TEST 2034,CLEAN_PRICE,99.6,{PU}")
H_FILE = "\n".join([
    HDR,
    *[f"2026-10-0{i},7.10% TEST 2034,CLEAN_PRICE,99.5,{PU}" for i in range(1, 7)],  # 1-6 valid
    "2026-10-01,TEST UNMATCHED H1,CLOSE_YIELD,7.1,percent s.a.",  # 7
    "2026-10-02,TEST UNMATCHED H1,CLOSE_YIELD,7.1,percent s.a.",  # 8
    "2026-10-01,7.10% TEST 2034,CLOSE_YIELD,16,percent s.a.",  # 9 matched, outside the yield band
    "",
    "2026-10-01,TEST UNMATCHED H2,CLOSE_YIELD,16,percent s.a.",  # 10 unmatched and outside the band
    f"2026-10-07,6.79% TEST 2031,CLEAN_PRICE,100.25,{PU}",  # 11
    f"2026-10-07,6.79% TEST 2031,CLEAN_PRICE,100.25,{PU}",  # 12 duplicate in file
    f"2026-10-08,6.79% TEST 2031,CLEAN_PRICE,97.00,{PU}",  # 13 conflict
    f"2026-10-08,6.79% TEST 2031,CLEAN_PRICE,97.50,{PU}",  # 14 conflict
    f"2026-09-01,7.10% TEST 2034,CLEAN_PRICE,99.50,{PU}",  # 15 duplicate of stored 99.5
    f"2026-09-02,7.10% TEST 2034,CLEAN_PRICE,99.75,{PU}",  # 16 conflict with stored 99.6
    f"2026-10-09,7.10% TEST 2034,CLEAN_PRICE,NaN,{PU}",  # 17
    "27-11-26,7.10% TEST 2034,CLEAN_PRICE,99.5,",  # 18 bad date and missing unit
    ",,,,",
    f"2026-10-01,7.10% TEST 2034,CLEAN_PRICE,abc,{PU}",  # 19 invalid, same key as row 1
    f"2026-10-01,7.10% TEST 2034,AUCTION_CUTOFF_PRICE,99.5,{PU}",  # 20 reserved
]) + "\n"


class TestAccounting:
    def test_h1_partition(self, client, admin, bonds):
        ok(upload(client, admin, H_STORED))
        body = ok(upload(client, admin, H_FILE, name="h1.csv"))
        s = summary(body)
        assert (s["data_rows"], s["blank_lines"]) == (20, 2)
        assert {k: s[k] for k in mi.PARTITION} == {"rejected": 4, "conflict": 3, "duplicate_in_file": 1, "duplicate_stored": 1,
                                                  "inserted_valid": 7, "inserted_warning": 4}
        assert (s["inserted_unmatched"], s["inserted_other_warning"]) == (3, 1)
        assert body["job"]["status"] == "PARTIAL" and body["job"]["duplicates"] == 2 and body["job"]["parsed"] == 20
        check_invariant(body)
        dq = rows_of(select(m.DataQualityResult).where(m.DataQualityResult.ingestion_job_id == body["job"]["id"]))
        row18 = [q for q in dq if q.severity == "ERROR" and q.message.startswith("row 20:")]
        assert sorted(q.check_name for q in row18) == ["invalid_date", "value_missing"]
        info = [q for q in dq if q.check_name == "duplicates"]
        assert len(info) == 1 and "'99.50' vs stored '99.5'" in info[0].message

    def test_h3_j8_invariant_failure(self, client, admin, bonds, monkeypatch, seeded_db):
        monkeypatch.setattr(mi, "_classify_hook", lambda d: dict(list(d.items())[1:]))
        r = upload(client, admin, doc(f"2026-08-01,TEST H3,CLEAN_PRICE,99,{PU}", f"2026-08-02,TEST H3,CLEAN_PRICE,99,{PU}"))
        assert r.status_code == 422 and r.json()["error"]["details"]["stage"] == "S4"
        jid = r.json()["error"]["details"]["job_id"]
        job = scalar(select(m.IngestionJob).where(m.IngestionJob.id == jid))
        assert job.status == m.JobStatus.FAILED and job_obs(jid) == []
        assert scalar(select(m.DataQualityResult.check_name).where(m.DataQualityResult.ingestion_job_id == jid)) == "accounting_invariant"
        assert staging_files(seeded_db) == []

    def test_h4_cap(self, client, admin):
        lines = [f"2026-08-03,TEST H4 {i},CLEAN_PRICE,abc,{PU}" for i in range(250)]
        body = ok(upload(client, admin, doc(*lines)))
        assert body["job"]["rejected"] == 250 and len(body["errors"]) == 200 and len(body["issues"]) == 200
        n = scalar(select(func.count()).select_from(m.DataQualityResult).where(
            m.DataQualityResult.ingestion_job_id == body["job"]["id"], m.DataQualityResult.severity == "ERROR"))
        assert n == 250

    def test_h5_all_duplicates(self, client, admin, bonds):
        text = doc(f"2026-08-04,TEST H5,CLEAN_PRICE,99,{PU}", f"2026-08-05,TEST H5,CLEAN_PRICE,99,{PU}")
        ok(upload(client, admin, text))
        body = ok(upload(client, admin, text, name="again.csv"))
        assert body["job"]["status"] == "SUCCEEDED" and summary(body)["duplicate_stored"] == 2 and body["job"]["inserted"] == 0


# --------------------------------------------------------------------------- I. conflicts keep both values
def _obs_snapshot(o: m.MarketObservation) -> dict:
    return {c.key: getattr(o, c.key) for c in m.MarketObservation.__table__.columns}


class TestConflicts:
    def test_i1_i4_stored_conflict(self, client, admin, bonds, seeded_db):
        first = ok(upload(client, admin, doc(f"2026-07-01,6.79% TEST 2031,CLEAN_PRICE,99.1234,{PU}")))
        stored = job_obs(first["job"]["id"])[0]
        before = _obs_snapshot(stored)
        content = doc(f"2026-07-01,6.79% TEST 2031,CLEAN_PRICE,99.2000,{PU}")
        body = ok(upload(client, admin, content, name="i1.csv"))
        assert body["job"]["inserted"] == 0 and summary(body)["conflict"] == 1
        after = rows_of(select(m.MarketObservation).where(m.MarketObservation.id == stored.id))[0]
        assert _obs_snapshot(after) == before
        msg = next(i["message"] for i in body["issues"] if i["code"] == "duplicate_conflict_stored")
        assert str(stored.id) in msg and "99.1234" in msg and "99.2000" in msg and "row 2" in msg
        c = body["job"]["parameters"]["conflicts"][0]
        assert c["stored"]["observation_id"] == stored.id and c["rows"][0]["cells"]["value"] == "99.2000"
        # I4: the stored file reproduces the row exactly
        sha = hashlib.sha256(content.encode()).hexdigest()
        path = manual_dir(seeded_db) / f"{sha}.csv"
        lines = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8"))))
        hdr, line = lines[0], lines[c["rows"][0]["row"] - 1]
        assert dict(zip(hdr, line)) == c["rows"][0]["cells"]

    def test_i2_i3_in_file_conflict(self, client, admin, bonds):
        first = ok(upload(client, admin, doc(f"2026-07-02,6.79% TEST 2031,CLEAN_PRICE,96.5,{PU}")))
        stored = _obs_snapshot(job_obs(first["job"]["id"])[0])
        body = ok(upload(client, admin, doc(f"2026-07-03,6.79% TEST 2031,CLEAN_PRICE,97.00,{PU}",
                                            f"2026-07-04,6.79% TEST 2031,CLEAN_PRICE,99,{PU}",
                                            f"2026-07-03,6.79% TEST 2031,CLEAN_PRICE,97.50,{PU}",
                                            f"2026-07-02,6.79% TEST 2031,CLEAN_PRICE,96.0,{PU}",
                                            f"2026-07-02,6.79% TEST 2031,CLEAN_PRICE,96.1,{PU}")))
        s = summary(body)
        assert s["conflict"] == 4 and s["inserted_valid"] == 1
        recs = body["job"]["parameters"]["conflicts"]
        r1 = next(r for r in recs if "2026-07-03" in r["key"])
        assert [x["row"] for x in r1["rows"]] == [2, 4] and [x["cells"]["value"] for x in r1["rows"]] == ["97.00", "97.50"]
        r2 = next(r for r in recs if "2026-07-02" in r["key"])
        assert r2["stored"]["original_value"] == "96.5" and len(r2["rows"]) == 2
        dq = rows_of(select(m.DataQualityResult).where(m.DataQualityResult.ingestion_job_id == body["job"]["id"],
                                                       m.DataQualityResult.check_name == "duplicate_conflict_in_file"))
        assert len(dq) == 2 and any("row 2" in q.message and "row 4" in q.message for q in dq)
        after = rows_of(select(m.MarketObservation).where(m.MarketObservation.id == stored["id"]))[0]
        assert _obs_snapshot(after) == stored

    def test_i5_i6_curve_conflicts(self, client, admin):
        nss = ("date,beta0,beta1,beta2,beta3,tau1,tau2\n2026-06-01,7.3,-1.8,4.6,2.9,20,2.1\n2026-06-01,7.4,-1.8,4.6,2.9,20,2.1\n"
               "2026-06-02,7.3,-1.8,4.6,2.9,20,2.1\n")
        body = ok(upload(client, admin, nss, layout="nss_params", currency=None))
        assert len(body["curves"]) == 1 and summary(body)["conflict"] == 2
        assert body["job"]["parameters"]["conflicts"][0]["key"] == "nss_params 2026-06-01"
        check_invariant(body)
        pts = ("curve_date,tenor_years,rate\n2026-06-03,1,6.5\n2026-06-03,5,7.0\n2026-06-03,5,7.1\n"
               "2026-06-04,1,6.5\n2026-06-04,5,7.0\n2026-06-04,5,7.0\n")
        body = ok(upload(client, admin, pts, layout="curve_points", currency=None))
        s = summary(body)
        assert len(body["curves"]) == 1 and s["conflict"] == 3 and s["duplicate_in_file"] == 1 and s["inserted_valid"] == 2
        check_invariant(body)

    def test_i7_no_update_or_delete(self, client, admin, bonds):
        from bondcore.db.session import get_engine

        seen = []

        def rec(conn, cursor, statement, params, context, executemany):
            st = statement.lstrip().upper()
            if st.startswith(("UPDATE", "DELETE")) and ("MARKET_OBSERVATIONS" in st or "YIELD_CURVES" in st):
                seen.append(statement)

        eng = get_engine()
        event.listen(eng, "before_cursor_execute", rec)
        try:
            ok(upload(client, admin, doc(f"2026-07-05,6.79% TEST 2031,CLEAN_PRICE,99,{PU}")))
            ok(upload(client, admin, doc(f"2026-07-05,6.79% TEST 2031,CLEAN_PRICE,98,{PU}")))  # conflict
            ok(upload(client, admin, "date,beta0,beta1,beta2,beta3,tau1,tau2\n2026-06-05,7.3,-1.8,4.6,2.9,20,2.1\n",
                      layout="nss_params", currency=None))
        finally:
            event.remove(eng, "before_cursor_execute", rec)
        assert seen == []


# --------------------------------------------------------------------------- J. transactions and files
class Boom(Exception):
    pass


class TestStages:
    def _fault_at(self, monkeypatch, stage, exc):
        def f(s):
            if s == stage:
                raise exc
        monkeypatch.setattr(mi, "_fault", f)

    def test_j1_happy_path(self, client, admin, bonds, seeded_db):
        content = doc(f"2026-05-01,TEST J1,CLEAN_PRICE,99,{PU}")
        body = ok(upload(client, admin, content, name="j1.csv"))
        sha = hashlib.sha256(content.encode()).hexdigest()
        assert body["job"]["status"] == "SUCCEEDED" and (manual_dir(seeded_db) / f"{sha}.csv").is_file()
        raw = rows_of(select(m.RawDocument).where(m.RawDocument.sha256 == sha))[0]
        assert raw.storage_path == f"raw/manual/{sha}.csv" and staging_files(seeded_db) == []
        # J10: same bytes, another name -> one file, the raw document is reused
        body2 = ok(upload(client, admin, content, name="j10-other-name.csv"))
        assert body2["job"]["duplicates"] == 1
        assert len(rows_of(select(m.RawDocument).where(m.RawDocument.sha256 == sha))) == 1
        assert len(list(manual_dir(seeded_db).glob(f"{sha}*"))) == 1 and staging_files(seeded_db) == []

    def test_j2_header_error(self, client, admin, seeded_db):
        files_before = sorted(manual_dir(seeded_db).glob("*")) if manual_dir(seeded_db).exists() else []
        before, aud = n_jobs(), n_audit("market_data.import_rejected")
        r = upload(client, admin, "date,instrument,value,unit\n2026-05-02,X,1,u\n")
        assert r.status_code == 422 and r.json()["error"]["code"] == "missing_columns"
        assert n_jobs() == before and n_audit("market_data.import_rejected") == aud + 1
        assert sorted(manual_dir(seeded_db).glob("*")) == files_before

    def test_j3_audit_write_fails(self, client, admin, monkeypatch, capsys):
        def broken():
            raise Boom("audit database down")
        monkeypatch.setattr(mi, "_fresh_session", broken)
        before = n_jobs()
        r = upload(client, admin, "date,instrument,value,unit\n2026-05-02,X,1,u\n")
        assert r.status_code == 422 and n_jobs() == before
        assert "import.audit_failed" in capsys.readouterr().out

    def test_j4_staging_write_fails(self, client, admin, monkeypatch, seeded_db):
        def partial(path, content):
            with open(path, "wb") as fh:
                fh.write(content[:10])
            raise OSError(errno.ENOSPC, "No space left on device")
        monkeypatch.setattr(mi, "_write_staging", partial)
        before, aud = n_jobs(), n_audit("market_data.import_failed")
        r = upload(client, admin, doc(f"2026-05-03,TEST J4,CLEAN_PRICE,99,{PU}"))
        assert r.status_code == 507 and r.json()["error"]["code"] == "storage_error" and r.json()["error"]["request_id"]
        assert staging_files(seeded_db) == [] and n_jobs() == before and n_audit("market_data.import_failed") == aud + 1

    def test_j5_open_fails(self, client, admin, monkeypatch, seeded_db):
        self._fault_at(monkeypatch, "S2", sa.exc.OperationalError("stmt", {}, Exception("connection lost")))
        r = upload(client, admin, doc(f"2026-05-04,TEST J5,CLEAN_PRICE,99,{PU}"))
        assert r.status_code == 500 and r.json()["error"]["code"] == "import_failed"
        jid = r.json()["error"]["details"]["job_id"]
        job = scalar(select(m.IngestionJob).where(m.IngestionJob.id == jid))
        assert job.status == m.JobStatus.FAILED and job.parameters["failed_stage"] == "S2" and staging_files(seeded_db) == []
        monkeypatch.setattr(mi, "_fault", lambda s: None)
        ok(upload(client, admin, doc(f"2026-05-04,TEST J5,CLEAN_PRICE,99,{PU}")))

    def test_j6_database_error_in_savepoint(self, client, admin, monkeypatch, seeded_db):
        content = doc(f"2026-05-05,TEST J6,CLEAN_PRICE,99,{PU}")
        sha = hashlib.sha256(content.encode()).hexdigest()
        self._fault_at(monkeypatch, "S3", sa.exc.DataError("INSERT secret values", {"v": "99"}, Exception("numeric overflow")))
        r = upload(client, admin, content)
        assert r.status_code == 422 and r.json()["error"]["code"] == "import_failed"
        jid = r.json()["error"]["details"]["job_id"]
        job = scalar(select(m.IngestionJob).where(m.IngestionJob.id == jid))
        assert job.status == m.JobStatus.FAILED and job.error.startswith("DataError at S3") and "INSERT" not in job.error
        assert job_obs(jid) == [] and rows_of(select(m.RawDocument).where(m.RawDocument.sha256 == sha)) == []
        assert scalar(select(m.DataQualityResult.check_name).where(m.DataQualityResult.ingestion_job_id == jid)) == "database_error"
        assert scalar(select(func.count()).select_from(m.AuditEvent).where(m.AuditEvent.entity_id == str(jid))) == 1
        assert staging_files(seeded_db) == [] and not (manual_dir(seeded_db) / f"{sha}.csv").exists()
        monkeypatch.setattr(mi, "_fault", lambda s: None)
        ok(upload(client, admin, content))

    def test_j7_constraint_race_without_lock(self, client, admin, monkeypatch):
        monkeypatch.setattr(mi, "USE_ADVISORY_LOCK", False)
        original = mi.classify_observations

        def racing(db, rep, req):
            out = original(db, rep, req)
            key = next(iter(out[1].values()))
            s = db_session()
            try:
                prov = s.scalar(select(m.Provider).where(m.Provider.code == "MANUAL"))
                s.add(m.MarketObservation(provider_id=prov.id, instrument_ref="TEST J7", observation_type="CLEAN_PRICE",
                                          data_category=m.DataCategory.SYNTHETIC, observation_date=date(2026, 5, 6),
                                          retrieved_at=NOW, original_value="98", normalized_value=Decimal(98), unit=PU,
                                          validation_status=m.ValidationStatus.WARNING, source_url="race", dedupe_key=key))
                s.commit()
            finally:
                s.close()
            return out
        monkeypatch.setattr(mi, "classify_observations", racing)
        r = upload(client, admin, doc(f"2026-05-06,TEST J7,CLEAN_PRICE,99,{PU}"))
        assert r.status_code == 422 and r.json()["error"]["details"]["stage"] == "S3"
        monkeypatch.setattr(mi, "classify_observations", original)
        body = ok(upload(client, admin, doc(f"2026-05-06,TEST J7,CLEAN_PRICE,99,{PU}")))
        assert summary(body)["conflict"] == 1  # the racing row is now stored; the retry reports the conflict

    def test_j9_promotion_fails(self, client, admin, monkeypatch, seeded_db):
        def deny(src, dst):
            raise PermissionError("denied")
        monkeypatch.setattr(mi, "_promote", deny)
        content = doc(f"2026-05-07,TEST J9,CLEAN_PRICE,99,{PU}")
        r = upload(client, admin, content)
        assert r.status_code == 500 and r.json()["error"]["code"] == "import_failed"
        jid = r.json()["error"]["details"]["job_id"]
        job = scalar(select(m.IngestionJob).where(m.IngestionJob.id == jid))
        assert job.error == "raw file promotion failed" and job.status == m.JobStatus.FAILED
        assert scalar(select(func.count()).select_from(m.MarketObservation).where(m.MarketObservation.instrument_ref == "TEST J9")) == 0
        assert staging_files(seeded_db) == []

    @pytest.fixture
    def commit_trigger(self, seeded_db):
        """J11: a deferred constraint trigger that fails the commit of a marked job. Created as the schema owner, only in
        the test database, and dropped afterwards."""
        eng = sa.create_engine(os.environ["BONDCORE_MIGRATION_DATABASE_URL"])
        with eng.begin() as c:
            assert c.execute(sa.text("SELECT current_database()")).scalar() == "bondcore_test"
            c.execute(sa.text("""CREATE OR REPLACE FUNCTION bc_test_fail_commit() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN IF NEW.parameters->>'test_fail_commit' = 'true' THEN RAISE EXCEPTION 'test commit failure'; END IF;
                RETURN NULL; END $$"""))
            c.execute(sa.text("DROP TRIGGER IF EXISTS bc_test_fail_commit ON ingestion_jobs"))
            c.execute(sa.text("CREATE CONSTRAINT TRIGGER bc_test_fail_commit AFTER INSERT OR UPDATE ON ingestion_jobs "
                              "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION bc_test_fail_commit()"))
        yield
        with eng.begin() as c:
            c.execute(sa.text("DROP TRIGGER IF EXISTS bc_test_fail_commit ON ingestion_jobs"))
            c.execute(sa.text("DROP FUNCTION IF EXISTS bc_test_fail_commit()"))
        eng.dispose()

    def test_j11_j12_j13_commit_failure(self, client, admin, monkeypatch, seeded_db, commit_trigger):
        mark = lambda p: {**p, "test_fail_commit": "true"}  # noqa: E731
        content = doc(f"2026-05-08,TEST J11,CLEAN_PRICE,99,{PU}")
        sha = hashlib.sha256(content.encode()).hexdigest()
        final = manual_dir(seeded_db) / f"{sha}.csv"
        monkeypatch.setattr(mi, "_job_parameters_hook", mark)
        r = upload(client, admin, content)
        assert r.status_code == 503 and r.json()["error"]["code"] == "import_failed_retry"
        jid = r.json()["error"]["details"]["job_id"]
        job = scalar(select(m.IngestionJob).where(m.IngestionJob.id == jid))
        assert job.error == "commit failed" and job.parameters["failed_stage"] == "S6"
        assert scalar(select(func.count()).select_from(m.MarketObservation).where(m.MarketObservation.instrument_ref == "TEST J11")) == 0
        assert not final.exists() and staging_files(seeded_db) == []
        monkeypatch.setattr(mi, "_job_parameters_hook", lambda p: p)
        ok(upload(client, admin, content))
        assert final.is_file()
        # J12: the file existed before (same bytes) -> it is kept, the earlier import untouched
        monkeypatch.setattr(mi, "_job_parameters_hook", mark)
        r = upload(client, admin, content, name="j12.csv")
        assert r.status_code == 503 and final.is_file()
        assert scalar(select(func.count()).select_from(m.MarketObservation).where(m.MarketObservation.instrument_ref == "TEST J11")) == 1
        # J13: the fresh-session FAILED-job write also fails -> still 503, no partial rows
        content13 = doc(f"2026-05-09,TEST J13,CLEAN_PRICE,99,{PU}")

        def broken():
            raise Boom("fresh session down")
        monkeypatch.setattr(mi, "_fresh_session", broken)
        before = n_jobs()
        r = upload(client, admin, content13)
        assert r.status_code == 503 and r.json()["error"]["details"]["job_id"] is None and n_jobs() == before
        assert scalar(select(func.count()).select_from(m.MarketObservation).where(m.MarketObservation.instrument_ref == "TEST J13")) == 0

    def test_j14_j15_crash_before_commit_and_raw_file_check(self, client, admin, monkeypatch, seeded_db, bonds):
        class Crash(BaseException):
            pass

        def crash(stage):
            if stage == "S6":
                raise Crash()
        monkeypatch.setattr(mi, "_fault", crash)
        content = doc(f"2026-05-10,TEST J14,CLEAN_PRICE,99,{PU}")
        sha = hashlib.sha256(content.encode()).hexdigest()
        req = mi.ImportRequest(content=content.encode(), filename="j14.csv", layout="observations", provider_code="MANUAL",
                               data_category="SYNTHETIC", rates_in_percent=True, compounding=0,
                               source_reference="synthetic crash test", actor="test", currency="INR")
        s = db_session()
        with pytest.raises(Crash):
            mi.run_import(s, req, serialise=lambda j: {})
        s.close()  # the process "dies": the open transaction is rolled back
        monkeypatch.setattr(mi, "_fault", lambda st: None)
        assert scalar(select(func.count()).select_from(m.MarketObservation).where(m.MarketObservation.instrument_ref == "TEST J14")) == 0
        s = db_session()
        try:
            res = mi.check_raw_files(s, seeded_db["data_dir"])
        finally:
            s.close()
        assert f"raw/manual/{sha}.csv" in res["unreferenced"]
        body = ok(upload(client, admin, content))
        assert body["job"]["inserted"] == 1
        # J15: a stale staging file is listed and removed; referenced files are never removed
        st = manual_dir(seeded_db) / ".staging" / "stale.part"
        st.parent.mkdir(parents=True, exist_ok=True)
        st.write_bytes(b"x")
        old = time.time() - 7200
        os.utime(st, (old, old))
        s = db_session()
        try:
            res = mi.check_raw_files(s, seeded_db["data_dir"])
            assert "raw/manual/.staging/stale.part" in res["stale_staging"] and f"raw/manual/{sha}.csv" not in res["unreferenced"]
            res = mi.check_raw_files(s, seeded_db["data_dir"], remove=True)
        finally:
            s.close()
        assert not st.exists() and (manual_dir(seeded_db) / f"{sha}.csv").is_file()
        assert all(not p.startswith("raw/rbi") for p in res["removed"])

    def test_j16_concurrent_same_provider(self, client, admin, monkeypatch, seeded_db):
        def slow(stage):
            if stage == "S2":
                time.sleep(0.5)
        monkeypatch.setattr(mi, "_fault", slow)
        content = doc(f"2026-05-11,TEST J16,CLEAN_PRICE,99,{PU}")
        results = []

        def go(name):
            results.append(upload(client, admin, content, name=name))
        ts = [threading.Thread(target=go, args=(f"j16-{i}.csv",)) for i in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        assert [r.status_code for r in results] == [200, 200]
        sums = sorted((summary(r.json())["inserted_valid"] + summary(r.json())["inserted_warning"],
                       summary(r.json())["duplicate_stored"]) for r in results)
        assert sums == [(0, 1), (1, 0)]
        sha = hashlib.sha256(content.encode()).hexdigest()
        assert len(list(manual_dir(seeded_db).glob(f"{sha}*"))) == 1

    def test_j17_concurrent_different_providers(self, client, admin):
        content = doc(f"2026-05-12,TEST J17,CLEAN_PRICE,99,{PU}")
        results = []
        ts = [threading.Thread(target=lambda p=p: results.append(upload(client, admin, content, provider_code=p)))
              for p in ("MANUAL", "FBIL")]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        assert [r.status_code for r in results] == [200, 200]
        assert all(r.json()["job"]["inserted"] == 1 for r in results)

    def test_j18_response_fails_after_commit(self, client, admin, monkeypatch):
        from bondcore.api.routers import marketdata as md

        original = md.job_dict

        def broken(job):
            raise Boom("serialiser")
        monkeypatch.setattr(md, "job_dict", broken)
        content = doc(f"2026-05-13,TEST J18,CLEAN_PRICE,99,{PU}")
        r = upload(client, admin, content)
        assert r.status_code == 500 and r.json()["error"]["request_id"]
        jid = r.json()["error"]["details"]["job_id"]
        assert len(job_obs(jid)) == 1
        monkeypatch.setattr(md, "job_dict", original)
        body = ok(upload(client, admin, content))
        assert summary(body)["duplicate_stored"] == 1
