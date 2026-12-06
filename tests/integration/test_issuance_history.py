"""Identifier mapping, phase 2: issuance history and RBI names built from stored RBI data (TEST_MATRIX section B).

Runs on the seeded test database. Nothing here writes an ISIN; the module checks that bonds and RBI
observations are unchanged by the build."""

from __future__ import annotations

import os

import pytest
import sqlalchemy as sa
from rbi_fingerprint import market_valuations, rbi_observations
from sqlalchemy import select

from bondcore.db import models as m
from bondcore.services.identifiers import build_issuance_history, check_identifiers

RBI_OBS = {"count": 2250, "sha256": "114804277bd70949416080e988cd7b9355bb9f09b57ecdfd6ceefba3ac7f0b3a"}
BOND_COLS = ("id", "security_code", "isin", "name", "bond_type", "coupon_rate", "issue_date", "maturity_date",
             "identity_status", "tenor_days")


def session():
    from bondcore.db.session import get_sessionmaker

    return get_sessionmaker()()


def bond_rows(db):
    return [tuple(getattr(b, c) for c in BOND_COLS) for b in db.scalars(select(m.Bond).order_by(m.Bond.id)).all()]


@pytest.fixture(scope="module")
def built(seeded_db):
    # start from empty history (other modules may already have built it); the schema owner can delete
    owner = sa.create_engine(os.environ.get("BONDCORE_MIGRATION_DATABASE_URL") or os.environ["BONDCORE_DATABASE_URL"])
    with owner.begin() as c:
        c.execute(sa.text("DELETE FROM security_issuance_events"))
        c.execute(sa.text("DELETE FROM security_identifiers WHERE scheme = 'RBI_NAME'"))
    owner.dispose()
    db = session()
    try:
        before = {"bonds": bond_rows(db), "valuations": market_valuations(db)}
        res = build_issuance_history(db, seeded_db["data_dir"], actor="test")
        db.commit()
        return {"result": res, "before": before, "data_dir": seeded_db["data_dir"]}
    finally:
        db.close()


def events_for(db, code):
    bond = db.scalar(select(m.Bond).where(m.Bond.security_code == code))
    return db.scalars(select(m.SecurityIssuanceEvent).where(m.SecurityIssuanceEvent.bond_id == bond.id)
                      .order_by(m.SecurityIssuanceEvent.auction_date)).all()


def test_b1_one_event_per_auction_with_rbi_wording(built):
    res = built["result"]
    assert res["auctions"] == 244 and res["events_created"] == 244
    assert res["events_by_kind"] == {"NEW": 12, "REISSUE": 91, "UNKNOWN": 141}
    assert res["conflicts"] == [] and res["notices_missing"] == []
    db = session()
    try:
        ev = events_for(db, "7.63% GS 2056")
        assert [(str(e.auction_date), e.issue_kind) for e in ev] == [
            ("2026-09-11", "NEW"), ("2026-10-01", "REISSUE"), ("2026-10-30", "REISSUE"), ("2026-11-27", "REISSUE")]
        assert ev[0].notification_ref == "F.No.4(1)-B(W&M)/2026 dated September 07, 2026"
        assert ev[0].notified_amount_crore == 10000 and str(ev[0].settlement_date) == "2026-09-15"
        assert ev[0].source_identifier and ev[0].source_document_id is not None
        # every dated-security auction carries its GoI notification; bills have none in RBI's notices
        rows = db.execute(select(m.SecurityIssuanceEvent, m.Bond).join(m.Bond)).all()
        assert all(e.notification_ref for e, b in rows if b.bond_type == "FIXED")
        assert all(e.issue_kind == "UNKNOWN" and e.tenor_days in (91, 182, 364) for e, b in rows if b.bond_type == "TBILL")
        # each of the 12 securities first issued in the window has exactly one NEW event, and it is the first
        news = [(b.security_code, e.auction_date) for e, b in rows if e.issue_kind == "NEW"]
        assert len({c for c, _ in news}) == 12
        for code, d in news:
            assert events_for(db, code)[0].auction_date == d
        # the 8 reopenings of older securities have no NEW event
        for code in ("5.91% GS 2028", "6.01% GS 2030", "6.28% GS 2032", "6.48% GS 2035", "6.68% GS 2040",
                     "7.24% GS 2055", "6.90% GS 2065", "7.09% GS 2074"):
            assert {e.issue_kind for e in events_for(db, code)} == {"REISSUE"}, code
    finally:
        db.close()


def test_b1_composite_bill_keeps_tenors_apart(built):
    db = session()
    try:
        ev = events_for(db, "T-Bill 2026-06-11")
        assert [(str(e.auction_date), e.tenor_days, e.notified_amount_crore) for e in ev] == [
            ("2025-12-10", 182, 6000), ("2026-03-11", 91, 14000)]
    finally:
        db.close()


def test_b5_every_rbi_spelling_is_kept(built):
    assert built["result"]["names_created"] == 33  # 20 codes + 12 "New ..." + "6.20% GS 2029*"
    db = session()
    try:
        names = db.execute(select(m.Bond.security_code, m.SecurityIdentifier.value, m.SecurityIdentifier.status)
                           .join(m.Bond).where(m.SecurityIdentifier.scheme == "RBI_NAME")).all()
        assert {s for *_, s in names} == {"CANDIDATE"}
        by_bond: dict[str, set] = {}
        for code, value, _ in names:
            by_bond.setdefault(code, set()).add(value)
        assert by_bond["6.20% GS 2029"] == {"New GS 2029", "6.20% GS 2029", "6.20% GS 2029*"}
        assert by_bond["7.50% GOI SGrB 2056"] == {"New GOI SGrB 2056", "7.50% GOI SGrB 2056"}
        assert by_bond["5.91% GS 2028"] == {"5.91% GS 2028"}
        assert by_bond["6.03% GS 2029"] == {"New GS 2029", "6.03% GS 2029"}
        # "New GS 2029" was printed for two different securities: names are evidence, never keys
        assert sorted(c for c, v, _ in names if v == "New GS 2029") == ["6.03% GS 2029", "6.20% GS 2029"]
        assert check_identifiers(db)["problems"]["isin_claimed_for_several_bonds"] == []
    finally:
        db.close()


def test_build_changes_no_bond_and_no_market_data(built):
    db = session()
    try:
        assert bond_rows(db) == built["before"]["bonds"]
        assert rbi_observations(db) == RBI_OBS
        assert market_valuations(db) == built["before"]["valuations"]
        assert db.scalar(select(sa.func.count()).select_from(m.SecurityIdentifier).where(m.SecurityIdentifier.scheme == "ISIN")) == 0
    finally:
        db.close()


def test_rerun_is_idempotent_and_reports_a_tampered_event(built):
    db = session()
    try:
        again = build_issuance_history(db, built["data_dir"], actor="test")
        db.commit()
        assert (again["events_created"], again["names_created"], again["conflicts"]) == (0, 0, [])
        ev = events_for(db, "6.57% GS 2033")[0]
        ev_id, kind = ev.id, ev.issue_kind
    finally:
        db.close()
    owner = sa.create_engine(os.environ.get("BONDCORE_MIGRATION_DATABASE_URL") or os.environ["BONDCORE_DATABASE_URL"])
    try:
        with owner.begin() as c:
            c.execute(sa.text("UPDATE security_issuance_events SET issue_kind = 'UNKNOWN' WHERE id = :i"), {"i": ev_id})
        db = session()
        try:
            res = build_issuance_history(db, built["data_dir"], actor="test")
            db.commit()
            assert res["events_created"] == 0
            assert res["conflicts"] == [f"6.57% GS 2033 {events_for(db, '6.57% GS 2033')[0].auction_date}: ['issue_kind']"]
            assert db.get(m.SecurityIssuanceEvent, ev_id).issue_kind == "UNKNOWN"  # reported, not overwritten
        finally:
            db.close()
    finally:
        with owner.begin() as c:
            c.execute(sa.text("UPDATE security_issuance_events SET issue_kind = :k WHERE id = :i"), {"k": kind, "i": ev_id})
        owner.dispose()


def test_missing_notice_file_is_reported_and_kind_left_unknown(built, tmp_path):
    """A G-Sec auction whose notice file is gone is not classified from the name alone (except 'New ...')."""
    import shutil

    from bondcore.services.identifiers import _notice_facts

    data = built["data_dir"]
    db = session()
    try:
        doc = db.scalar(select(m.RawDocument).where(m.RawDocument.title.like("Auction of Government of India Dated Secur%"))
                        .order_by(m.RawDocument.id))
        facts = _notice_facts(data, doc.storage_path)
        assert facts["reissue_wording"] and facts["notification_ref"].startswith("F.No.")
        copy = tmp_path / "data"
        shutil.copytree(data, copy)
        (copy / doc.storage_path).unlink()
        assert _notice_facts(copy, doc.storage_path) == {"missing_file": doc.storage_path}
    finally:
        db.close()
