"""Phase 4: importing ISIN evidence from an RBI outstanding-list page (TEST_MATRIX sections A, C, D, E, F, H).

Pages are synthetic copies of the real layout carrying the real attributes of the 20 dated bonds in the seeded
test database and synthetic IN999 ISINs. Each test removes its claims, reviews and documents afterwards."""

from __future__ import annotations

import os
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from rbi_fingerprint import rbi_observations
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from rbi_outstanding import page, synthetic_isin  # noqa: E402

from bondcore.db import models as m  # noqa: E402
from bondcore.services.identifier_import import SOURCE_KIND, import_outstanding_list  # noqa: E402
from bondcore.services.identifiers import build_issuance_history, check_identifiers  # noqa: E402

RBI_OBS = {"count": 2250, "sha256": "114804277bd70949416080e988cd7b9355bb9f09b57ecdfd6ceefba3ac7f0b3a"}
OLD_ISSUE = {  # original issue dates of the 8 securities reopened in the archive window (synthetic but plausible)
    "5.91% GS 2028": "30-Jun-2025", "6.01% GS 2030": "21-Jul-2025", "6.28% GS 2032": "14-Jul-2025",
    "6.48% GS 2035": "6-Oct-2025", "6.68% GS 2040": "7-Jul-2025", "7.24% GS 2055": "18-Aug-2025",
    "6.90% GS 2065": "15-Apr-2025", "7.09% GS 2074": "25-Nov-2024"}


def session():
    from bondcore.db.session import get_sessionmaker

    return get_sessionmaker()()


@pytest.fixture(scope="module")
def base(seeded_db):
    db = session()
    try:
        build_issuance_history(db, seeded_db["data_dir"], actor="test")  # idempotent; the checks read these events
        db.commit()
        bonds = db.scalars(select(m.Bond).where(m.Bond.bond_type == "FIXED").order_by(m.Bond.maturity_date)).all()
        rows = {b.security_code: [synthetic_isin(i), b.security_code, b.issue_date or OLD_ISSUE[b.security_code], b.maturity_date]
                for i, b in enumerate(bonds, 1)}
        ids = {b.security_code: b.id for b in bonds}
        return {"rows": rows, "ids": ids, "data_dir": seeded_db["data_dir"]}
    finally:
        db.close()


@pytest.fixture
def clean(seeded_db):
    yield
    owner = sa.create_engine(os.environ.get("BONDCORE_MIGRATION_DATABASE_URL") or os.environ["BONDCORE_DATABASE_URL"])
    try:
        with owner.begin() as c:
            c.execute(sa.text("DELETE FROM identifier_reviews"))
            c.execute(sa.text("DELETE FROM security_identifiers WHERE scheme = 'ISIN' AND superseded_by_id IS NOT NULL"))
            c.execute(sa.text("DELETE FROM security_identifiers WHERE scheme = 'ISIN'"))
            c.execute(sa.text("DELETE FROM raw_documents WHERE source_identifier = :k"), {"k": SOURCE_KIND})
            c.execute(sa.text("UPDATE bonds SET isin = NULL WHERE isin LIKE 'IN999%'"))
    finally:
        owner.dispose()


def run(base, rows, dry_run=False, **kw):
    db = session()
    try:
        res = import_outstanding_list(db, base["data_dir"], page(rows, **kw), actor="test", dry_run=dry_run)
        db.rollback() if dry_run else db.commit()
        return res
    finally:
        db.close()


def by_bond(res):
    return {d["bond"]: d for d in res["decisions"]}


def claims(db, code=None):
    q = select(m.SecurityIdentifier).where(m.SecurityIdentifier.scheme == "ISIN")
    if code:
        q = q.join(m.Bond).where(m.Bond.security_code == code)
    return db.scalars(q).all()


# ---------------------------------------------------------------- A: exact matches
def test_a1_all_20_exact_written_as_candidates_never_on_bonds(base, clean):
    rows = list(base["rows"].values()) + [
        [synthetic_isin(900), "6.57% GS 2033", "5-Dec-2016", "5-Dec-2033"],  # same name as ours, 2016 issue
        [synthetic_isin(901), "7.29% GOI SGrB 2033", "27-Jan-2023", "27-Jan-2033"],  # same maturity as 6.68% GS 2033
        [synthetic_isin(902), "FRB 2031", "7-Dec-2020", "7-Dec-2031"]]
    dry = run(base, rows, dry_run=True)
    assert dry["outcomes"] == {"EXACT": 20} and dry["claims_written"] == 20 and dry["raw_document_id"] is None
    db = session()
    try:
        assert claims(db) == [] and db.scalar(select(sa.func.count()).select_from(m.RawDocument)
                                              .where(m.RawDocument.source_identifier == SOURCE_KIND)) == 0
    finally:
        db.close()

    res = run(base, rows)
    assert res["outcomes"] == {"EXACT": 20} and res["claims_written"] == 20 and res["reviews_opened"] == 0
    assert res["source_rows"] == 23 and res["source_rows_not_in_master"] == 3
    d = by_bond(res)
    # the 2016 security with the same name is a near miss, never a candidate
    assert d["6.57% GS 2033"]["isin"] == base["rows"]["6.57% GS 2033"][0]
    assert [x["isin"] for x in d["6.57% GS 2033"]["near_misses"]] == [synthetic_isin(900)]
    assert [x["isin"] for x in d["6.68% GS 2033"]["near_misses"]] == [synthetic_isin(901)]
    assert d["6.03% GS 2029"]["checks"]["new_issue"].startswith("source issue date equals")
    assert d["5.91% GS 2028"]["checks"]["issue_date"].startswith("bond has none")
    db = session()
    try:
        cl = claims(db)
        assert len(cl) == 20 and {(c.status, c.match_method, c.confidence) for c in cl} == {("CANDIDATE", "EXACT_ATTRIBUTES", "HIGH")}
        c0 = claims(db, "6.57% GS 2033")[0]
        assert c0.source_as_of.isoformat() == "2026-11-30" and c0.source_document_id == res["raw_document_id"]
        assert c0.source_attributes["nomenclature"] == "6.57% GS 2033" and c0.source_attributes["page_sha256"] == res["page_sha256"]
        assert c0.source_locator.startswith("outstanding list as on 2026-11-30, table row Sl. No.")
        doc = db.get(m.RawDocument, res["raw_document_id"])
        assert doc.published_date.isoformat() == "2026-11-30" and (base["data_dir"] / doc.storage_path).is_file()
        assert db.scalar(select(sa.func.count()).select_from(m.Bond).where(m.Bond.isin.is_not(None), m.Bond.isin.like("IN999%"))) == 0
        assert {b.identity_status for b in db.scalars(select(m.Bond).where(m.Bond.bond_type == "FIXED"))} == {"UNVERIFIED"}
        assert rbi_observations(db) == RBI_OBS
        chk = check_identifiers(db)["problems"]
        assert chk["isin_claimed_for_several_bonds"] == [] and len(chk["synthetic_isins"]) == 20
    finally:
        db.close()

    again = run(base, rows)  # same file: nothing new
    assert again["claims_written"] == 0 and again["claims_already_present"] == 20
    assert again["raw_document_id"] == res["raw_document_id"]


# ---------------------------------------------------------------- C, D, E, F: everything that is not clean
def test_conflicts_go_to_review_and_never_become_candidates(base, clean):
    rows = {k: list(v) for k, v in base["rows"].items()}
    rows["6.68% GS 2040"][3] = rows["6.68% GS 2040"][3] + timedelta(days=1)  # D1: maturity a day off
    good = rows["6.20% GS 2029"][0]
    rows["6.20% GS 2029"][0] = good[:-1] + str((int(good[-1]) + 1) % 10)  # E1: check digit wrong
    rows["6.94% GS 2036"][2] = "12-May-2026"  # D4: issue date differs from the bond and the 'New' settlement
    rows["7.06% GS 2041"][2] = "27-Jul-2027"  # issue date after archived auctions
    del rows["5.91% GS 2028"]  # G4: not in this source
    extra = [[synthetic_isin(950)] + rows["6.36% GS 2031"][1:]]  # AMBIGUOUS: two ISINs for one key
    res = run(base, list(rows.values()) + extra)
    d = by_bond(res)
    assert d["6.68% GS 2040"]["outcome"] == "ATTRIBUTE_CONFLICT" and d["6.68% GS 2040"]["isin"] is None
    assert d["6.20% GS 2029"]["outcome"] == "REJECTED" and d["6.20% GS 2029"]["reasons"] == ["INVALID_ISIN"]
    assert d["6.94% GS 2036"]["outcome"] == "CONFLICT" and "ATTRIBUTE_CONFLICT" in d["6.94% GS 2036"]["reasons"]
    assert d["7.06% GS 2041"]["outcome"] == "CONFLICT"
    assert d["5.91% GS 2028"]["outcome"] == "NOT_IN_SOURCE"
    assert d["6.36% GS 2031"]["outcome"] == "AMBIGUOUS"
    assert res["outcomes"]["EXACT"] == 14
    db = session()
    try:
        st = {}
        for c in claims(db):
            st.setdefault(db.get(m.Bond, c.bond_id).security_code, []).append(c.status)
        assert "6.68% GS 2040" not in st and "5.91% GS 2028" not in st
        assert st["6.20% GS 2029"] == ["REJECTED"] and st["6.94% GS 2036"] == ["CONFLICT"]
        assert st["6.36% GS 2031"] == ["CONFLICT", "CONFLICT"]
        reasons = sorted(r.reason for r in db.scalars(select(m.IdentifierReview)))
        assert reasons == ["AMBIGUOUS_MATCH", "ATTRIBUTE_CONFLICT", "ATTRIBUTE_CONFLICT", "ATTRIBUTE_CONFLICT", "INVALID_ISIN"]
        rv = db.scalar(select(m.IdentifierReview).where(m.IdentifierReview.reason == "INVALID_ISIN"))
        assert rv.state == "OPEN" and rv.candidate_bond_ids == [base["ids"]["6.20% GS 2029"]]
        assert rv.details["source_rows"][0]["isin"] == rows["6.20% GS 2029"][0]  # kept exactly as printed, never corrected
    finally:
        db.close()


def test_isin_verified_elsewhere_and_disagreeing_sources(base, clean, seeded_db):
    a, b = base["ids"]["6.57% GS 2033"], base["ids"]["6.20% GS 2029"]
    rt = sa.create_engine(os.environ["BONDCORE_DATABASE_URL"])
    try:
        with rt.begin() as c:
            prov = c.execute(sa.text("SELECT id FROM market_data_providers WHERE code = 'MANUAL'")).scalar_one()
            # F1: the ISIN the page gives 6.20% GS 2029 is already verified on 6.57% GS 2033
            c.execute(sa.text(
                "INSERT INTO security_identifiers (bond_id, scheme, value, normalized_value, status, match_method, confidence, "
                "source_provider_id, source_attributes, created_by, verified_by, verified_at) VALUES "
                "(:b, 'ISIN', :v, :v, 'VERIFIED', 'MANUAL', 'HIGH', :p, '{}', 'test', 'test-reviewer', now())"),
                {"b": a, "v": base["rows"]["6.20% GS 2029"][0], "p": prov})
    finally:
        rt.dispose()
    res = run(base, list(base["rows"].values()))
    d = by_bond(res)
    assert d["6.20% GS 2029"]["outcome"] == "CONFLICT" and "ISIN_ALREADY_ASSIGNED" in d["6.20% GS 2029"]["reasons"]
    # 6.57% GS 2033 already holds a verified ISIN that differs from the page's
    assert "BOND_HAS_OTHER_ISIN" in d["6.57% GS 2033"]["reasons"]
    # H1: a second page (another date) giving 6.03% GS 2029 a different ISIN
    rows2 = {k: list(v) for k, v in base["rows"].items()}
    rows2["6.03% GS 2029"][0] = synthetic_isin(960)
    res2 = run(base, list(rows2.values()), as_of="December 31, 2026")
    assert "SOURCE_DISAGREEMENT" in by_bond(res2)["6.03% GS 2029"]["reasons"]
    db = session()
    try:
        bond_b = db.get(m.Bond, b)
        assert bond_b.isin is None
        assert check_identifiers(db)["problems"]["verified_claim_not_on_bond"]  # the hand-made verified claim
    finally:
        db.close()
