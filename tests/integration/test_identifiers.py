"""Identifier mapping, phase 1: schema guards on PostgreSQL (TEST_MATRIX sections F, G1 and J).

Every ISIN here is synthetic (prefix IN999, valid check digit) and is removed again by the schema owner
after each test. No test writes a real ISIN or touches the production database.
"""

from __future__ import annotations

import os
import threading
import time

import pytest
import sqlalchemy as sa
from rbi_fingerprint import market_valuations, rbi_observations
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from bondcore.db import models as m
from bondcore.marketdata.import_rules import isin_check_digit
from bondcore.services.identifiers import check_identifiers, refresh_identity_status

ISIN_A, ISIN_B, ISIN_D = ("IN99900000A6", "IN99900000B4", "IN99900000D0")
COMPOSITE_BILL = "T-Bill 2026-06-11"  # 182-day bill from 2025-12-10 and 91-day bill from 2026-03-11
SINGLE_BILL = "T-Bill 2026-03-12"  # 91-day only
RBI_OBS = {"count": 2250, "sha256": "114804277bd70949416080e988cd7b9355bb9f09b57ecdfd6ceefba3ac7f0b3a"}


def test_fixture_isins_are_synthetic_and_valid():
    for isin in (ISIN_A, ISIN_B, ISIN_D):
        assert isin.startswith("IN999") and isin_check_digit(isin[:11]) == isin[-1]


def session():
    from bondcore.db.session import get_sessionmaker

    return get_sessionmaker()()


@pytest.fixture(scope="module")
def engines(seeded_db):
    rt = sa.create_engine(os.environ["BONDCORE_DATABASE_URL"])
    owner = sa.create_engine(os.environ.get("BONDCORE_MIGRATION_DATABASE_URL") or os.environ["BONDCORE_DATABASE_URL"])
    yield rt, owner
    rt.dispose()
    owner.dispose()


@pytest.fixture(scope="module")
def refreshed(seeded_db):
    db = session()
    try:
        before = market_valuations(db)
        res = refresh_identity_status(db, actor="test")
        db.commit()
        return {"result": res, "valuations_before": before}
    finally:
        db.close()


@pytest.fixture
def clean(engines):
    yield
    _, owner = engines
    with owner.begin() as c:  # the runtime role has no DELETE; the schema owner tidies up
        c.execute(sa.text("DELETE FROM identifier_reviews"))
        c.execute(sa.text("DELETE FROM security_identifiers WHERE superseded_by_id IS NOT NULL"))
        c.execute(sa.text("DELETE FROM security_identifiers"))
        c.execute(sa.text("UPDATE bonds SET isin = NULL WHERE isin LIKE 'IN999%'"))


def bond_id(conn, code: str) -> int:
    return conn.execute(sa.text("SELECT id FROM bonds WHERE security_code = :c"), {"c": code}).scalar_one()


def add_claim(conn, bond: int | None, isin: str, status: str = "CANDIDATE", **extra) -> int:
    prov = conn.execute(sa.text("SELECT id FROM market_data_providers WHERE code = 'MANUAL'")).scalar_one()
    verified = status == "VERIFIED"
    params = {"b": bond, "v": isin, "n": isin.upper(), "s": status, "p": prov,
              "vb": "test-reviewer" if verified else None, "va": "2026-12-05T10:00:00+00:00" if verified else None,
              "sup": None, **extra}
    return conn.execute(sa.text(
        "INSERT INTO security_identifiers (bond_id, scheme, value, normalized_value, status, match_method, confidence, "
        "source_provider_id, source_attributes, created_by, verified_by, verified_at, superseded_by_id) "
        "VALUES (:b, 'ISIN', :v, :n, :s, 'MANUAL', 'HIGH', :p, '{}', 'test', :vb, :va, :sup) RETURNING id"),
        params).scalar_one()


# ---------------------------------------------------------------- G1: classification, nothing else changes
def test_g1_refresh_marks_35_composite_bills_and_changes_no_market_data(refreshed):
    res = refreshed["result"]
    assert res["bills"] == 99 and res["composite"] == 35 and res["single_tenor"] == 64
    assert res["blocked"] == [] and res["unparsed_refs"] == []
    db = session()
    try:
        bonds = db.scalars(select(m.Bond)).all()
        rbi_bonds = [b for b in bonds if b.source_url and "rbi.org.in" in b.source_url]
        assert len(rbi_bonds) == 119 and [b for b in rbi_bonds if b.isin] == []
        fixed = [b for b in rbi_bonds if b.bond_type == "FIXED"]
        assert len(fixed) == 20 and {b.identity_status for b in fixed} == {"UNVERIFIED"}
        comp = db.scalar(select(m.Bond).where(m.Bond.security_code == COMPOSITE_BILL))
        single = db.scalar(select(m.Bond).where(m.Bond.security_code == SINGLE_BILL))
        assert (comp.identity_status, comp.tenor_days) == ("COMPOSITE", None)
        assert (single.identity_status, single.tenor_days) == ("UNVERIFIED", 91)
        assert rbi_observations(db) == RBI_OBS
        assert market_valuations(db) == refreshed["valuations_before"]
        # idempotent
        again = refresh_identity_status(db, actor="test")
        assert again["changed"] == 0 and again["composite"] == 35
        db.rollback()
    finally:
        db.close()


def test_check_is_clean_for_rbi_bonds_after_refresh(refreshed, clean):
    db = session()
    try:
        res = check_identifiers(db)
    finally:
        db.close()
    p = res["problems"]
    for key in ("verified_claim_not_on_bond", "verified_isin_invalid", "isin_claimed_for_several_bonds", "synthetic_isins",
                "composite_with_isin", "composite_unflagged", "composite_flag_stale", "tenor_mismatch"):
        assert p[key] == [], key
    # bonds created through POST /bonds by other test modules may carry an ISIN without a claim; RBI bonds never do
    assert not [c for c in p["isin_without_verified_claim"] if c.startswith(("T-Bill", "5.", "6.", "7."))]
    assert res["info"]["identity_status"]["COMPOSITE"] == 35


# ---------------------------------------------------------------- F: one ISIN, one security
def test_f1_verified_isin_cannot_reach_a_second_bond(refreshed, engines, clean):
    rt, _ = engines
    with rt.begin() as c:
        a, b = bond_id(c, "6.57% GS 2033"), bond_id(c, "6.20% GS 2029")
        add_claim(c, a, ISIN_A, "VERIFIED")
        add_claim(c, b, ISIN_A, "CANDIDATE")  # a competing claim may be recorded as evidence...
    with pytest.raises(IntegrityError, match="uq_secid_verified_isin_value"):
        with rt.begin() as c:
            add_claim(c, b, ISIN_A, "VERIFIED")  # ...but never verified while the first stands
    db = session()
    try:
        assert "IN99900000A6: 6.20% GS 2029, 6.57% GS 2033" in check_identifiers(db)["problems"]["isin_claimed_for_several_bonds"]
    finally:
        db.close()


def test_f3_supersede_then_verify_is_the_only_way_to_move_an_isin(refreshed, engines, clean):
    rt, _ = engines
    with rt.begin() as c:
        a, b = bond_id(c, "6.57% GS 2033"), bond_id(c, "6.20% GS 2029")
        first = add_claim(c, a, ISIN_A, "VERIFIED")
        second = add_claim(c, b, ISIN_A, "CANDIDATE")
    with pytest.raises(IntegrityError, match="ck_secid_superseded_link"):
        with rt.begin() as c:
            c.execute(sa.text("UPDATE security_identifiers SET status = 'SUPERSEDED' WHERE id = :i"), {"i": first})
    with rt.begin() as c:
        c.execute(sa.text("UPDATE security_identifiers SET status = 'SUPERSEDED', superseded_by_id = :s WHERE id = :i"),
                  {"s": second, "i": first})
        c.execute(sa.text("UPDATE security_identifiers SET status = 'VERIFIED', verified_by = 'test-reviewer', "
                          "verified_at = now() WHERE id = :i"), {"i": second})


def test_f4_concurrent_verifications_one_wins(refreshed, engines, clean):
    rt, _ = engines
    with rt.connect() as c:
        a, b = bond_id(c, "6.57% GS 2033"), bond_id(c, "6.20% GS 2029")
    first = rt.connect()
    tx = first.begin()
    add_claim(first, a, ISIN_D, "VERIFIED")  # holds the index entry, uncommitted
    outcome: dict = {}

    def second():
        try:
            with rt.begin() as c2:
                add_claim(c2, b, ISIN_D, "VERIFIED")
            outcome["result"] = "committed"
        except IntegrityError as exc:
            outcome["result"] = "unique_violation" if "uq_secid_verified_isin_value" in str(exc) else repr(exc)

    t = threading.Thread(target=second)
    t.start()
    time.sleep(0.5)
    assert t.is_alive(), "the second verification should wait on the first transaction's index entry"
    tx.commit()
    first.close()
    t.join(10)
    assert outcome["result"] == "unique_violation"
    with rt.connect() as c:
        rows = c.execute(sa.text("SELECT bond_id FROM security_identifiers WHERE normalized_value = :v AND status = 'VERIFIED'"),
                         {"v": ISIN_D}).scalars().all()
    assert rows == [a]


def test_f5_one_verified_isin_per_bond(refreshed, engines, clean):
    rt, _ = engines
    with rt.begin() as c:
        a = bond_id(c, "6.57% GS 2033")
        add_claim(c, a, ISIN_A, "VERIFIED")
        add_claim(c, a, ISIN_B, "CONFLICT")
    with pytest.raises(IntegrityError, match="uq_secid_verified_isin_bond"):
        with rt.begin() as c:
            add_claim(c, a, ISIN_B, "VERIFIED")


def test_f6_composite_bill_cannot_take_an_isin(refreshed, engines, clean):
    rt, _ = engines
    with rt.connect() as c:
        comp = bond_id(c, COMPOSITE_BILL)
    with pytest.raises(IntegrityError, match="ck_bond_composite_no_isin"):
        with rt.begin() as c:
            c.execute(sa.text("UPDATE bonds SET isin = :v WHERE id = :i"), {"v": ISIN_A, "i": comp})
    with pytest.raises(IntegrityError, match="COMPOSITE"):
        with rt.begin() as c:
            add_claim(c, comp, ISIN_A, "VERIFIED")
    with rt.begin() as c:
        add_claim(c, comp, ISIN_A, "CANDIDATE")  # evidence may be kept; only verification is blocked


def test_f6_bond_with_verified_isin_cannot_become_composite(refreshed, engines, clean):
    rt, _ = engines
    with rt.begin() as c:
        single = bond_id(c, SINGLE_BILL)
        add_claim(c, single, ISIN_A, "VERIFIED")
    with pytest.raises(IntegrityError, match="cannot be marked COMPOSITE"):
        with rt.begin() as c:
            c.execute(sa.text("UPDATE bonds SET identity_status = 'COMPOSITE' WHERE id = :i"), {"i": single})


def test_f7_bonds_isin_stays_unique(refreshed, engines, clean):
    rt, _ = engines
    with rt.begin() as c:
        c.execute(sa.text("UPDATE bonds SET isin = :v WHERE security_code = '6.57% GS 2033'"), {"v": ISIN_A})
    with pytest.raises(IntegrityError):
        with rt.begin() as c:
            c.execute(sa.text("UPDATE bonds SET isin = :v WHERE security_code = '6.20% GS 2029'"), {"v": ISIN_A})


def test_f8_check_reports_isin_written_around_the_claims(refreshed, engines, clean):
    rt, _ = engines
    with rt.begin() as c:
        c.execute(sa.text("UPDATE bonds SET isin = :v WHERE security_code = '6.57% GS 2033'"), {"v": ISIN_A})
        add_claim(c, bond_id(c, "6.20% GS 2029"), ISIN_B, "VERIFIED")
    db = session()
    try:
        res = check_identifiers(db)
    finally:
        db.close()
    assert not res["ok"]
    assert "6.57% GS 2033" in res["problems"]["isin_without_verified_claim"]
    assert res["problems"]["verified_claim_not_on_bond"] == [f"6.20% GS 2029: {ISIN_B}"]
    assert res["problems"]["synthetic_isins"] == [ISIN_A, ISIN_B]  # J3: fixture ISINs are always flagged


# ---------------------------------------------------------------- claim shape rules
@pytest.mark.parametrize("value,status,ok", [
    ("IN99900000A", "CANDIDATE", False),  # 11 characters
    ("in99900000a6", "CANDIDATE", False),  # normalised value must be upper case (add_claim upper-cases; see below)
    ("IN99900000A", "REJECTED", True),  # rejected claims keep the malformed value as evidence
])
def test_isin_shape_check(refreshed, engines, clean, value, status, ok):
    rt, _ = engines
    stmt = ("INSERT INTO security_identifiers (scheme, value, normalized_value, status, match_method, confidence, "
            "source_provider_id, source_attributes, created_by) VALUES ('ISIN', :v, :v, :s, 'MANUAL', 'LOW', "
            "(SELECT id FROM market_data_providers WHERE code = 'MANUAL'), '{}', 'test')")
    if ok:
        with rt.begin() as c:
            c.execute(sa.text(stmt), {"v": value, "s": status})
    else:
        with pytest.raises(IntegrityError, match="ck_secid_isin_shape"):
            with rt.begin() as c:
                c.execute(sa.text(stmt), {"v": value, "s": status})


def test_verified_claim_needs_bond_and_reviewer(refreshed, engines, clean):
    rt, _ = engines
    with pytest.raises(IntegrityError, match="ck_secid_verified_complete"):
        with rt.begin() as c:
            add_claim(c, bond_id(c, "6.57% GS 2033"), ISIN_A, "VERIFIED", vb=None)
    with pytest.raises(IntegrityError, match="ck_secid_verified_complete"):
        with rt.begin() as c:
            add_claim(c, None, ISIN_A, "VERIFIED")


def test_review_rows_need_a_note_to_close(refreshed, engines, clean):
    rt, _ = engines
    ins = ("INSERT INTO identifier_reviews (reason, identifier_ids, candidate_bond_ids, details, state, resolution, "
           "resolved_by, resolved_at, resolution_note) VALUES ('NO_MATCH', '[]', '[]', '{}', :st, :r, :by, :at, :n)")
    with rt.begin() as c:
        c.execute(sa.text(ins), {"st": "OPEN", "r": None, "by": None, "at": None, "n": None})
    with pytest.raises(IntegrityError, match="ck_review_closed_complete"):
        with rt.begin() as c:
            c.execute(sa.text(ins), {"st": "RESOLVED", "r": "REJECTED", "by": "test-reviewer", "at": "2026-12-05", "n": None})
    with pytest.raises(IntegrityError, match="ck_review_reason"):
        with rt.begin() as c:
            c.execute(sa.text(ins.replace("'NO_MATCH'", "'GUESSED'")), {"st": "OPEN", "r": None, "by": None, "at": None, "n": None})


def test_runtime_role_cannot_delete_claims(refreshed, engines, clean):
    from sqlalchemy.exc import ProgrammingError

    rt, owner = engines
    if rt.url.username == owner.url.username:
        pytest.skip("runtime and migration roles are the same login")
    with rt.begin() as c:
        add_claim(c, None, ISIN_A, "CANDIDATE")
    with pytest.raises(ProgrammingError, match="permission denied"):
        with rt.begin() as c:
            c.execute(sa.text("DELETE FROM security_identifiers"))
