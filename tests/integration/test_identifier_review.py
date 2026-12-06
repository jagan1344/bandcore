"""Phase 5: people verify, reject or supersede ISIN claims (TEST_MATRIX sections G, H and I).

Claims come from a synthetic RBI page carrying the real attributes of the 20 dated bonds in the seeded test
database and synthetic IN999 ISINs. After each test the schema owner removes the claims and puts every bond back
as it was (isin, identity_status, issue_date)."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest
import sqlalchemy as sa
from rbi_fingerprint import market_valuations, rbi_observations
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from rbi_outstanding import page, synthetic_isin  # noqa: E402

from bondcore.db import models as m  # noqa: E402
from bondcore.services import identifier_review as ir  # noqa: E402
from bondcore.services.identifier_import import SOURCE_KIND, import_outstanding_list  # noqa: E402
from bondcore.services.identifiers import build_issuance_history, check_identifiers, refresh_identity_status  # noqa: E402

RBI_OBS = {"count": 2250, "sha256": "114804277bd70949416080e988cd7b9355bb9f09b57ecdfd6ceefba3ac7f0b3a"}
# original issue dates of the 8 securities reopened in the archive window (synthetic, on the maturity day and month,
# as RBI's real list prints them)
OLD_ISSUE = {
    "5.91% GS 2028": "30-Jun-2025", "6.01% GS 2030": "21-Jul-2025", "6.28% GS 2032": "14-Jul-2025",
    "6.48% GS 2035": "6-Oct-2025", "6.68% GS 2040": "7-Jul-2025", "7.24% GS 2055": "18-Aug-2025",
    "6.90% GS 2065": "15-Apr-2025", "7.09% GS 2074": "25-Nov-2024"}
NOTE = "checked against the synthetic RBI list as on 30 Nov 2026"
COMPOSITE_BILL = "T-Bill 2026-06-11"


def session():
    from bondcore.db.session import get_sessionmaker

    return get_sessionmaker()()


def owner_engine():
    return sa.create_engine(os.environ.get("BONDCORE_MIGRATION_DATABASE_URL") or os.environ["BONDCORE_DATABASE_URL"])


@pytest.fixture(scope="module")
def base(seeded_db):
    db = session()
    try:
        build_issuance_history(db, seeded_db["data_dir"], actor="test")
        refresh_identity_status(db, actor="test")  # marks the composite bill records, as in production
        db.commit()
        bonds = db.scalars(select(m.Bond).where(m.Bond.bond_type == "FIXED").order_by(m.Bond.maturity_date)).all()
        rows = {b.security_code: [synthetic_isin(i), b.security_code, b.issue_date or OLD_ISSUE[b.security_code], b.maturity_date]
                for i, b in enumerate(bonds, 1)}
        original = {b.id: (b.isin, b.identity_status, b.issue_date) for b in db.scalars(select(m.Bond))}
        return {"rows": rows, "ids": {b.security_code: b.id for b in bonds}, "data_dir": seeded_db["data_dir"],
                "original": original, "valuations": market_valuations(db)}
    finally:
        db.close()


@pytest.fixture
def claims(base):
    """Import the 20 exact rows as CANDIDATE claims; afterwards remove every claim and restore every bond."""
    db = session()
    try:
        res = import_outstanding_list(db, base["data_dir"], page(list(base["rows"].values())), actor="test")
        db.commit()
        assert res["outcomes"] == {"EXACT": 20}
        ids = dict(db.execute(select(m.Bond.security_code, m.SecurityIdentifier.id).join(
            m.Bond, m.Bond.id == m.SecurityIdentifier.bond_id).where(m.SecurityIdentifier.scheme == "ISIN")).all())
    finally:
        db.close()
    yield ids
    eng = owner_engine()
    try:
        with eng.begin() as c:
            c.execute(sa.text("DELETE FROM identifier_reviews"))
            c.execute(sa.text("DELETE FROM security_identifiers WHERE scheme = 'ISIN' AND superseded_by_id IS NOT NULL"))
            c.execute(sa.text("DELETE FROM security_identifiers WHERE scheme = 'ISIN'"))
            c.execute(sa.text("DELETE FROM raw_documents WHERE source_identifier = :k"), {"k": SOURCE_KIND})
            for bid, (isin, status, issue) in base["original"].items():
                c.execute(sa.text("UPDATE bonds SET isin = :i, identity_status = :s, issue_date = :d WHERE id = :b"),
                          {"i": isin, "s": status, "d": issue, "b": bid})
    finally:
        eng.dispose()


def add_claim(bond_id, isin, status="CANDIDATE", like=None):
    """A claim written directly (for cases the importer never produces), copying a real claim's source fields."""
    db = session()
    try:
        src = db.get(m.SecurityIdentifier, like) if like else None
        rbi = db.scalar(select(m.Provider.id).where(m.Provider.code == "RBI"))
        c = m.SecurityIdentifier(bond_id=bond_id, scheme="ISIN", value=isin, normalized_value=isin, status=status,
                                 match_method="EXACT_ATTRIBUTES", confidence="HIGH", created_by="test", source_provider_id=rbi,
                                 source_document_id=src.source_document_id if src else None,
                                 source_as_of=src.source_as_of if src else None,
                                 source_locator=src.source_locator if src else None,
                                 source_attributes=dict(src.source_attributes) if src else {})
        db.add(c)
        db.commit()
        return c.id
    finally:
        db.close()


def bond(code):
    db = session()
    try:
        return db.scalar(select(m.Bond).where(m.Bond.security_code == code))
    finally:
        db.close()


def claim(cid):
    db = session()
    try:
        return db.get(m.SecurityIdentifier, cid)
    finally:
        db.close()


def audit(action):
    db = session()
    try:
        return db.scalars(select(m.AuditEvent).where(m.AuditEvent.action == action).order_by(m.AuditEvent.id)).all()
    finally:
        db.close()


# ---------------------------------------------------------------- reading
def test_any_role_can_read_claims_and_the_comparison(client, claims):
    r = client.get("/api/v1/identifiers/claims", params={"status": "CANDIDATE"})
    assert r.status_code == 200 and r.json()["total"] == 20
    row = next(x for x in r.json()["items"] if x["bond"]["security_code"] == "5.91% GS 2028")
    assert row["comparison"]["coupon"]["equal"] and row["comparison"]["maturity_date"]["equal"]
    assert row["comparison"]["issue_date"] == {"source": "2025-06-30", "bond": None, "equal": True}
    assert row["source"]["as_of"] == "2026-11-30" and row["source"]["url"]
    assert client.get(f"/api/v1/identifiers/claims/{claims['5.91% GS 2028']}").json()["normalized_value"] == row["normalized_value"]
    assert client.get("/api/v1/identifiers/claims/999999").status_code == 404
    assert client.get("/api/v1/identifiers/summary").status_code == 200


@pytest.mark.parametrize("who", ["viewer", "analyst"])
def test_only_admins_can_change_claims(client, analyst, claims, who):
    headers = analyst if who == "analyst" else {}
    cid = claims["6.57% GS 2033"]
    for path, body in (("/api/v1/identifiers/claims/verify", {"claim_ids": [cid], "note": NOTE}),
                       (f"/api/v1/identifiers/claims/{cid}/reject", {"note": NOTE}),
                       (f"/api/v1/identifiers/claims/{cid}/supersede", {"replacement_claim_id": cid, "note": NOTE})):
        assert client.post(path, json=body, headers=headers).status_code == 403
    assert claim(cid).status == "CANDIDATE" and bond("6.57% GS 2033").isin is None


def test_note_and_claims_are_required(client, admin, claims):
    cid = claims["6.57% GS 2033"]
    assert client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [cid], "note": "ok"}, headers=admin).status_code == 422
    assert client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [], "note": NOTE}, headers=admin).status_code == 422
    assert client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [cid]}, headers=admin).status_code == 422
    db = session()
    try:
        with pytest.raises(ir.ReviewError):
            ir.verify_claims(db, [cid], "", NOTE)
        with pytest.raises(ir.ReviewError):
            ir.verify_claims(db, [cid], "someone", "   ")
    finally:
        db.rollback()
        db.close()
    assert claim(cid).status == "CANDIDATE"


# ---------------------------------------------------------------- verification
def test_batch_verify_sets_isin_status_issue_date_and_audit(client, admin, claims, base):
    ids = list(claims.values())
    r = client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": ids, "note": NOTE}, headers=admin)
    assert r.status_code == 200, r.text
    done = r.json()["verified"]
    assert len(done) == 20 and {d["isin"] for d in done} == {v[0] for v in base["rows"].values()}
    assert sorted(d["security_code"] for d in done if d["issue_date_filled"]) == sorted(OLD_ISSUE)
    db = session()
    try:
        for code, (isin, *_rest) in base["rows"].items():
            b = db.scalar(select(m.Bond).where(m.Bond.security_code == code))
            assert (b.isin, b.identity_status) == (isin, "VERIFIED"), code
        b = db.scalar(select(m.Bond).where(m.Bond.security_code == "5.91% GS 2028"))
        assert b.issue_date.isoformat() == "2025-06-30"
        # an issue date the bond already had is never changed
        assert db.scalar(select(m.Bond).where(m.Bond.security_code == "6.57% GS 2033")).issue_date == base["original"][base["ids"]["6.57% GS 2033"]][2]
        c = db.get(m.SecurityIdentifier, claims["5.91% GS 2028"])
        assert (c.status, c.verified_by, c.verification_note) == ("VERIFIED", "admin", NOTE) and c.verified_at
        # T-bills and the composite record are untouched
        assert {x.isin for x in db.scalars(select(m.Bond).where(m.Bond.bond_type == "TBILL"))} == {None}
        assert db.scalar(select(m.Bond).where(m.Bond.security_code == COMPOSITE_BILL)).identity_status == "COMPOSITE"
        chk = check_identifiers(db)["problems"]
        assert chk["isin_claimed_for_several_bonds"] == []
        # filling the issue dates leaves every valuation as it was (the dates fall on the coupon cycle)
        assert market_valuations(db) == base["valuations"]
        assert rbi_observations(db) == RBI_OBS
    finally:
        db.close()
    ev = [e for e in audit("identifier.verify") if e.details["claim_id"] in ids]
    assert len(ev) == 20
    e = next(x for x in ev if x.details["security_code"] == "5.91% GS 2028")
    assert e.actor == "admin" and e.details["before"] == {"isin": None, "identity_status": "UNVERIFIED", "issue_date": None}
    assert e.details["after"]["issue_date"] == "2025-06-30" and e.details["note"] == NOTE
    assert e.details["source_as_of"] == "2026-11-30" and e.details["source_document_id"]
    # the bond page shows where the ISIN came from
    page_ = client.get(f"/api/v1/bonds/{base['ids']['5.91% GS 2028']}").json()
    assert page_["identity_status"] == "VERIFIED"
    assert page_["isin_source"]["isin"] == base["rows"]["5.91% GS 2028"][0]
    assert page_["isin_source"]["source_as_of"] == "2026-11-30" and page_["isin_source"]["verified_by"] == "admin"
    hist = client.get(f"/api/v1/bonds/{base['ids']['5.91% GS 2028']}/history").json()
    assert hist["bond"]["isin_source"]["claim_id"] == claims["5.91% GS 2028"]
    # verifying again is refused
    r = client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [ids[0]], "note": NOTE}, headers=admin)
    assert r.status_code == 409


def test_without_issue_date_fill(client, admin, claims, base):
    r = client.post("/api/v1/identifiers/claims/verify", headers=admin,
                    json={"claim_ids": [claims["5.91% GS 2028"]], "note": NOTE, "fill_issue_date": False})
    assert r.status_code == 200 and r.json()["verified"][0]["issue_date_filled"] is None
    b = bond("5.91% GS 2028")
    assert b.isin == base["rows"]["5.91% GS 2028"][0] and b.issue_date is None


def test_batch_is_all_or_nothing(client, admin, claims, base):
    good = claims["6.57% GS 2033"]
    bad = claims["6.20% GS 2029"]
    # break one claim: the source maturity no longer matches the bond
    eng = owner_engine()
    try:
        with eng.begin() as c:
            c.execute(sa.text("UPDATE security_identifiers SET source_attributes = jsonb_set(source_attributes::jsonb, "
                              "'{date_of_maturity}', '\"1-Jan-2030\"')::json WHERE id = :i"), {"i": bad})
    finally:
        eng.dispose()
    r = client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [good, bad], "note": NOTE}, headers=admin)
    assert r.status_code == 409
    probs = r.json()["error"]["details"]["problems"]
    assert list(probs) == [str(bad)] and "maturity_date differs" in probs[str(bad)][0]
    assert claim(good).status == "CANDIDATE" and bond("6.57% GS 2033").isin is None
    assert not [e for e in audit("identifier.verify") if e.details["claim_id"] == good]


def test_same_isin_or_same_bond_twice_in_one_request_is_refused(admin, claims, base, client):
    a = claims["6.57% GS 2033"]
    dup = add_claim(base["ids"]["6.57% GS 2033"], synthetic_isin(950), like=a)  # second ISIN for the same bond
    r = client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [a, dup], "note": NOTE}, headers=admin)
    assert r.status_code == 409 and set(r.json()["error"]["details"]["problems"]) == {str(a), str(dup)}
    assert bond("6.57% GS 2033").isin is None


def test_isin_already_verified_for_another_bond_is_refused(admin, claims, base, client):
    a = claims["6.57% GS 2033"]
    assert client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [a], "note": NOTE}, headers=admin).status_code == 200
    # the same ISIN offered for a different bond with matching attributes
    other = add_claim(base["ids"]["6.20% GS 2029"], base["rows"]["6.57% GS 2033"][0], like=claims["6.20% GS 2029"])
    r = client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [other], "note": NOTE}, headers=admin)
    assert r.status_code == 409
    assert any("already verified for another bond" in p for p in r.json()["error"]["details"]["problems"][str(other)])


def test_bad_check_digit_is_refused(admin, claims, base, client):
    good = base["rows"]["6.57% GS 2033"][0]
    wrong = good[:-1] + str((int(good[-1]) + 1) % 10)
    cid = add_claim(base["ids"]["6.57% GS 2033"], wrong, like=claims["6.57% GS 2033"])
    db = session()
    try:  # the importer's claim must go first so this one is alone
        db.get(m.SecurityIdentifier, claims["6.57% GS 2033"]).status = "REJECTED"
        db.commit()
    finally:
        db.close()
    r = client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [cid], "note": NOTE}, headers=admin)
    assert r.status_code == 409 and "check digit" in r.json()["error"]["details"]["problems"][str(cid)][0]


def test_composite_bill_cannot_be_verified(admin, claims, client):
    b = bond(COMPOSITE_BILL)
    cid = add_claim(b.id, synthetic_isin(960))
    r = client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [cid], "note": NOTE}, headers=admin)
    assert r.status_code == 409
    assert any("COMPOSITE" in p for p in r.json()["error"]["details"]["problems"][str(cid)])
    assert bond(COMPOSITE_BILL).isin is None and claim(cid).status == "CANDIDATE"


def test_two_reviewers_at_once_verify_only_once(claims):
    cid = claims["6.57% GS 2033"]
    first_done = threading.Event()
    out: dict = {}

    def first():
        db = session()
        try:
            out["first"] = ir.verify_claims(db, [cid], "reviewer-a", NOTE)
            first_done.set()
            time.sleep(0.6)  # hold the row lock while the second reviewer tries
            db.commit()
        finally:
            first_done.set()
            db.close()

    def second():
        first_done.wait(5)
        db = session()
        try:
            t0 = time.monotonic()
            try:
                ir.verify_claims(db, [cid], "reviewer-b", NOTE)
                db.commit()
                out["second"] = "verified"
            except ir.ReviewError as exc:
                db.rollback()
                out["second"] = exc.problems
            out["waited"] = time.monotonic() - t0
        finally:
            db.close()

    ts = [threading.Thread(target=first), threading.Thread(target=second)]
    [t.start() for t in ts]
    [t.join(15) for t in ts]
    assert out["first"]["verified"][0]["claim_id"] == cid
    assert out["second"] != "verified" and "status is VERIFIED" in out["second"][cid][0]
    assert out["waited"] >= 0.3  # the second reviewer waited for the first one's lock
    c = claim(cid)
    assert (c.status, c.verified_by) == ("VERIFIED", "reviewer-a")


# ---------------------------------------------------------------- reject, supersede, defer
def test_reject_candidate_then_it_cannot_be_verified(admin, claims, client):
    cid = claims["6.57% GS 2033"]
    assert client.post(f"/api/v1/identifiers/claims/{cid}/reject", json={"note": "too short"[:3]}, headers=admin).status_code == 422
    r = client.post(f"/api/v1/identifiers/claims/{cid}/reject", json={"note": NOTE}, headers=admin)
    assert r.status_code == 200 and r.json()["status"] == "REJECTED"
    assert claim(cid).verification_note == NOTE
    ev = [e for e in audit("identifier.reject") if e.details["claim_id"] == cid]
    assert len(ev) == 1 and ev[0].details["before"] == "CANDIDATE"
    assert client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [cid], "note": NOTE}, headers=admin).status_code == 409
    assert client.post(f"/api/v1/identifiers/claims/{cid}/reject", json={"note": NOTE}, headers=admin).status_code == 409
    assert client.post("/api/v1/identifiers/claims/999999/reject", json={"note": NOTE}, headers=admin).status_code == 404


def test_verified_claim_is_superseded_not_rejected(admin, claims, base, client):
    old = claims["6.57% GS 2033"]
    assert client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [old], "note": NOTE}, headers=admin).status_code == 200
    r = client.post(f"/api/v1/identifiers/claims/{old}/reject", json={"note": NOTE}, headers=admin)
    assert r.status_code == 409 and "supersede" in r.json()["error"]["message"]
    new = add_claim(base["ids"]["6.57% GS 2033"], synthetic_isin(970), like=old)
    # a second verified ISIN for the same bond is refused until the old one is superseded
    r = client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [new], "note": NOTE}, headers=admin)
    assert r.status_code == 409 and "supersede it first" in str(r.json()["error"]["details"])
    r = client.post(f"/api/v1/identifiers/claims/{old}/supersede", json={"replacement_claim_id": new, "note": NOTE}, headers=admin)
    assert r.status_code == 200, r.text
    o, n = claim(old), claim(new)
    assert (o.status, o.superseded_by_id) == ("SUPERSEDED", new) and n.status == "VERIFIED"
    b = bond("6.57% GS 2033")
    assert (b.isin, b.identity_status) == (synthetic_isin(970), "VERIFIED")
    assert [e.details["old_claim_id"] for e in audit("identifier.supersede")][-1] == old
    # superseding a claim that is not verified is refused
    r = client.post(f"/api/v1/identifiers/claims/{old}/supersede", json={"replacement_claim_id": new, "note": NOTE}, headers=admin)
    assert r.status_code == 409


def test_conflict_review_closes_when_claim_rejected_and_defer(admin, claims, base, client):
    rows = [list(v) for v in base["rows"].values()]
    i = next(k for k, v in enumerate(rows) if v[1] == "6.57% GS 2033")
    j = next(k for k, v in enumerate(rows) if v[1] == "6.20% GS 2029")
    rows[i] = [synthetic_isin(980)] + rows[i][1:]  # a second ISIN for a bond that already has a candidate
    rows[j] = [rows[j][0], "6.75% GS 2029"] + rows[j][2:]  # a coupon that disagrees with the bond
    db = session()
    try:
        res = import_outstanding_list(db, base["data_dir"], page(rows, as_of="December 1, 2026"), actor="test")
        db.commit()
    finally:
        db.close()
    assert res["outcomes"]["EXACT"] == 18  # the other 18 rows add a second piece of evidence each
    conflicts = client.get("/api/v1/identifiers/claims", params={"status": "CONFLICT"}).json()["items"]
    assert [c["normalized_value"] for c in conflicts] == [synthetic_isin(980)]
    new = conflicts[0]["id"]
    r = client.post("/api/v1/identifiers/claims/verify", json={"claim_ids": [new], "note": NOTE}, headers=admin)
    assert r.status_code == 409 and "status is CONFLICT" in str(r.json()["error"]["details"])
    open_ = client.get("/api/v1/identifiers/reviews").json()["items"]
    with_claim = [x for x in open_ if new in (x["identifier_ids"] or [])]
    no_claim = [x for x in open_ if not x["identifier_ids"]]
    assert len(with_claim) == 1 and len(no_claim) == 1 and no_claim[0]["reason"] == "ATTRIBUTE_CONFLICT"
    # rejecting the conflicting claim closes its review
    assert client.post(f"/api/v1/identifiers/claims/{new}/reject", json={"note": NOTE}, headers=admin).status_code == 200
    closed = {x["id"]: x for x in client.get("/api/v1/identifiers/reviews", params={"state": "RESOLVED"}).json()["items"]}
    assert closed[with_claim[0]["id"]]["resolved_by"] == "admin" and closed[with_claim[0]["id"]]["resolution"] == "REJECTED"
    # a review with nothing to verify or reject can be deferred, once
    rid = no_claim[0]["id"]
    r = client.post(f"/api/v1/identifiers/reviews/{rid}/defer", json={"note": NOTE}, headers=admin)
    assert r.status_code == 200 and (r.json()["state"], r.json()["resolution"]) == ("DISMISSED", "DEFERRED")
    assert client.post(f"/api/v1/identifiers/reviews/{rid}/defer", json={"note": NOTE}, headers=admin).status_code == 409
    assert client.get("/api/v1/identifiers/reviews").json()["items"] == []
    # the original candidate is still there to verify
    assert claim(claims["6.57% GS 2033"]).status == "CANDIDATE"


# ---------------------------------------------------------------- CLI
def test_cli_reviewer_must_be_an_active_admin(claims, dashboard_users, capsys):
    from bondcore.cli import main

    cid = claims["6.57% GS 2033"]
    for who in ("dash-analyst", "nobody-here", "dash-disabled"):
        assert main(["identifiers", "verify", "--reviewer", who, "--note", NOTE, "--claim", str(cid)]) == 2
    assert claim(cid).status == "CANDIDATE"
    assert main(["identifiers", "verify", "--reviewer", "dash-admin", "--note", NOTE, "--claim", str(cid)]) == 0
    c = claim(cid)
    assert (c.status, c.verified_by) == ("VERIFIED", "dash-admin")
    ev = [e for e in audit("identifier.verify") if e.details["claim_id"] == cid]
    assert ev[-1].client_ip == "cli"
    # refusals print the problems and change nothing
    assert main(["identifiers", "verify", "--reviewer", "dash-admin", "--note", NOTE, "--claim", str(cid)]) == 1
    assert main(["identifiers", "reject", "--reviewer", "dash-admin", "--note", NOTE, "--claim", str(claims["6.20% GS 2029"])]) == 0
    assert claim(claims["6.20% GS 2029"]).status == "REJECTED"
    # every remaining HIGH candidate in one go
    assert main(["identifiers", "verify", "--reviewer", "dash-admin", "--note", NOTE, "--all-high-candidates"]) == 0
    db = session()
    try:
        assert db.scalar(select(sa.func.count()).select_from(m.SecurityIdentifier).where(
            m.SecurityIdentifier.scheme == "ISIN", m.SecurityIdentifier.status == "VERIFIED")) == 19
    finally:
        db.close()
    capsys.readouterr()


def test_cli_all_high_candidates_takes_one_claim_per_bond(claims, base, dashboard_users, capsys):
    """Two documents carrying the same pairs give two claims per bond; the newest of each pair is verified."""
    from bondcore.cli import main

    db = session()
    try:
        res = import_outstanding_list(db, base["data_dir"], page(list(base["rows"].values()), as_of="December 1, 2026"), actor="test")
        db.commit()
    finally:
        db.close()
    assert res["claims_written"] == 20
    assert main(["identifiers", "verify", "--reviewer", "dash-admin", "--note", NOTE, "--all-high-candidates"]) == 0
    db = session()
    try:
        rows = db.execute(select(m.SecurityIdentifier.status, m.SecurityIdentifier.source_as_of).where(
            m.SecurityIdentifier.scheme == "ISIN")).all()
        assert sorted({(s, str(d)) for s, d in rows}) == [("CANDIDATE", "2026-11-30"), ("VERIFIED", "2026-12-01")]
        assert sum(1 for s, _ in rows if s == "VERIFIED") == 20
    finally:
        db.close()
    capsys.readouterr()
