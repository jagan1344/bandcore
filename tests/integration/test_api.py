"""API + database integration tests on the real archived RBI data.

Every number checked against RBI here is read from the ingested observations at run
time, not hardcoded, so the tests remain valid when the archive is refreshed."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from bondcore.engine.pricing import price_from_yield

API = "/api/v1"


def _err(resp, status, code=None):
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert set(body) == {"error"} and {"code", "message", "details", "request_id"} <= set(body["error"])
    if code:
        assert body["error"]["code"] == code
    return body["error"]


@pytest.fixture(scope="module")
def gsec(client):
    """A G-Sec with an observed RBI cut-off (yield and price) and its settlement date."""
    items = client.get(f"{API}/bonds", params={"bond_type": "FIXED", "size": 200}).json()["items"]
    for b in items:
        obs = client.get(f"{API}/market-data/observations",
                         params={"bond_id": b["id"], "observation_type": "AUCTION_CUTOFF_YIELD"}).json()["items"]
        px = client.get(f"{API}/market-data/observations",
                        params={"bond_id": b["id"], "observation_type": "AUCTION_CUTOFF_PRICE"}).json()["items"]
        if obs and px and obs[0]["settlement_date"]:
            return {"bond": b, "yield": obs[0], "price": px[0]}
    pytest.fail("no G-Sec with an observed cut-off in the seeded data")


class TestSystem:
    def test_seed_loaded_real_data(self, seeded_db):
        s = seeded_db["seed"]
        assert s["documents"] > 0 and s["inserted"] > 0 and s["curves"] > 0

    def test_health_and_ready(self, client):
        assert client.get("/api/health").json()["status"] == "ok"
        r = client.get("/api/health/ready").json()
        assert r["status"] == "ready" and r["migration"]

    def test_security_headers_and_request_id(self, client):
        r = client.get(f"{API}/bonds", headers={"X-Request-ID": "abc123"})
        assert r.headers["X-Request-ID"] == "abc123" and r.headers["X-Content-Type-Options"] == "nosniff"

    def test_system_status(self, client):
        r = client.get(f"{API}/system/status")
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["database"]["revision"] and d["counts"]["observations"] > 0 and d["intraday"]["status"] == "UNCONFIGURED"

    def test_unknown_route_error_format(self, client):
        _err(client.get(f"{API}/bonds/999999999"), 404, "not_found")


class TestAuth:
    def test_anonymous_can_read_but_not_price(self, client, gsec):
        assert client.get(f"{API}/bonds").status_code == 200
        _err(client.post(f"{API}/pricing/value", json={"bond_id": gsec["bond"]["id"], "settlement_date": "2026-12-04",
                                                        "method": "yield", "value": 7}), 403, "forbidden")

    def test_invalid_key(self, client):
        _err(client.get(f"{API}/bonds", headers={"X-API-Key": "nope"}), 401, "invalid_api_key")

    def test_analyst_can_price_not_ingest(self, client, analyst, gsec):
        r = client.post(f"{API}/pricing/value", headers=analyst,
                        json={"bond_id": gsec["bond"]["id"], "settlement_date": gsec["yield"]["settlement_date"],
                              "method": "yield", "value": 7.0})
        assert r.status_code == 200
        _err(client.post(f"{API}/market-data/ingest/rbi", headers=analyst, json={"mode": "archive"}), 403, "forbidden")

    def test_dashboard_key_is_analyst(self, client, ui_key, gsec):
        r = client.post(f"{API}/pricing/value", headers=ui_key, json={"bond_id": gsec["bond"]["id"],
                        "settlement_date": gsec["yield"]["settlement_date"], "method": "yield", "value": "7"})
        assert r.status_code == 200 and r.json()["status"] == "OK"
        _err(client.post(f"{API}/market-data/ingest/rbi", headers=ui_key, json={"mode": "archive"}), 403, "forbidden")
        _err(client.get(f"{API}/audit", headers=ui_key), 403, "forbidden")

    def test_system_status_reports_caller_permissions(self, client, admin, ui_key):
        # the dashboard uses this to avoid requesting the audit log with a key that cannot read it
        assert client.get(f"{API}/system/status", headers=ui_key).json()["auth"]["caller"] == \
            {"name": "dashboard", "role": "analyst", "can_read_audit": False}
        assert client.get(f"{API}/system/status", headers=admin).json()["auth"]["caller"]["can_read_audit"] is True
        assert client.get(f"{API}/system/status").json()["auth"]["caller"]["role"] == "viewer"

    def test_overview_counts_distinct_quality_failures(self, client):
        # the session fixture ingests the archive once; re-ingesting records the same checks again
        alert = next(a for a in client.get(f"{API}/analytics/overview").json()["alerts"] if a["source"] == "DATA_QUALITY")
        assert alert["message"].startswith("22 distinct")

    def test_audit_log_restricted(self, client, admin, analyst):
        _err(client.get(f"{API}/audit"), 403, "forbidden")
        _err(client.get(f"{API}/audit", headers=analyst), 403, "forbidden")
        r = client.get(f"{API}/audit", headers=admin)
        assert r.status_code == 200 and r.json()["total"] > 0

    def test_rate_limit(self, seeded_db, monkeypatch):
        from fastapi.testclient import TestClient

        from bondcore.api.app import create_app
        from bondcore.config import get_settings

        monkeypatch.setenv("BONDCORE_RATE_LIMIT_PER_MINUTE", "3")
        monkeypatch.setenv("BONDCORE_RATE_LIMIT_BURST", "3")
        get_settings.cache_clear()
        try:
            with TestClient(create_app()) as c:
                codes = [c.get(f"{API}/bonds", params={"size": 1}).status_code for _ in range(5)]
                assert codes[:3] == [200, 200, 200] and codes[3] == 429
                r = c.get(f"{API}/bonds")
                _err(r, 429, "rate_limited")
                assert int(r.headers["Retry-After"]) >= 1
                assert c.get("/api/health").status_code == 200  # health is not rate limited
        finally:
            monkeypatch.undo()
            get_settings.cache_clear()


class TestPricing:
    def test_reproduces_rbi_cutoff(self, client, admin, gsec):
        y = Decimal(gsec["yield"]["normalized_value"]) * 100
        r = client.post(f"{API}/pricing/value", headers=admin,
                        json={"bond_id": gsec["bond"]["id"], "settlement_date": gsec["yield"]["settlement_date"],
                              "method": "yield", "value": str(y)})
        assert r.status_code == 200, r.text
        out = r.json()
        rbi_price = Decimal(gsec["price"]["normalized_value"])
        assert abs(Decimal(out["clean_price"]) - rbi_price) < Decimal("0.005")  # RBI prices are published to 2 dp
        assert Decimal(out["dirty_price"]) - Decimal(out["accrued_interest"]) == Decimal(out["clean_price"])
        assert out["valuation_id"]

    def test_api_matches_engine_exactly(self, client, admin, gsec):
        from bondcore.db import models as m
        from bondcore.db.session import session_scope
        from bondcore.services.bonds import to_engine

        sd = date.fromisoformat(gsec["yield"]["settlement_date"])
        with session_scope() as db:
            eng = to_engine(db.get(m.Bond, gsec["bond"]["id"]))
        ref = price_from_yield(eng, sd, Decimal("0.0712"))
        out = client.post(f"{API}/pricing/value", headers=admin, json={"bond_id": gsec["bond"]["id"], "settlement_date": sd.isoformat(),
                                                                       "method": "yield", "value": "7.12"}).json()
        assert out["clean_price"] == str(ref.clean_price) and out["risk"]["dv01"] == str(ref.risk.dv01)

    def test_price_yield_round_trip_and_ytm(self, client, admin, gsec):
        sd = gsec["yield"]["settlement_date"]
        p = client.post(f"{API}/pricing/value", headers=admin,
                        json={"bond_id": gsec["bond"]["id"], "settlement_date": sd, "method": "yield", "value": "6.85"}).json()
        y = client.post(f"{API}/pricing/ytm", headers=admin,
                        json={"bond_id": gsec["bond"]["id"], "settlement_date": sd, "clean_price": p["clean_price"]}).json()
        assert abs(y["ytm_pct"] - 6.85) < 1e-8

    def test_market_method_uses_observed_price_with_provenance(self, client, admin, gsec):
        sd = gsec["price"]["settlement_date"]
        out = client.post(f"{API}/pricing/value", headers=admin,
                          json={"bond_id": gsec["bond"]["id"], "settlement_date": sd, "method": "market"}).json()
        assert out["status"] == "OK"
        assert out["input"]["source"] == "HISTORICAL_OBSERVED" and out["input"]["observation"]["source_url"]
        assert Decimal(out["clean_price"]) == Decimal(gsec["price"]["normalized_value"]).quantize(Decimal("1e-10"))

    def test_stale_market_input_is_flagged(self, client, admin, gsec):
        sd = date.fromisoformat(gsec["price"]["settlement_date"]) + timedelta(days=90)
        while sd.weekday() >= 5:
            sd += timedelta(days=1)
        out = client.post(f"{API}/pricing/value", headers=admin,
                          json={"bond_id": gsec["bond"]["id"], "settlement_date": sd.isoformat(), "method": "market"})
        if out.status_code == 200:
            assert out.json()["status"] == "OK_STALE_INPUT"
        else:  # a newer observation may exist; then no stale case for this bond
            pytest.skip("bond has newer observations")

    def test_curve_method(self, client, admin, gsec):
        out = client.post(f"{API}/pricing/value", headers=admin,
                          json={"bond_id": gsec["bond"]["id"], "settlement_date": gsec["yield"]["settlement_date"],
                                "method": "curve"}).json()
        assert out["input"]["curve"]["category"] == "MODEL_DERIVED" and Decimal(out["clean_price"]) > 0
        assert out["risk"]["key_rate_dv01"]

    def test_valuation_persisted(self, client, admin, gsec):
        out = client.post(f"{API}/pricing/value", headers=admin,
                          json={"bond_id": gsec["bond"]["id"], "settlement_date": gsec["yield"]["settlement_date"],
                                "method": "yield", "value": "7"}).json()
        v = client.get(f"{API}/valuations/{out['valuation_id']}").json()
        assert v["clean_price"].rstrip("0") == out["clean_price"].rstrip("0") or Decimal(v["clean_price"]) == Decimal(out["clean_price"])
        assert len(v["cash_flows"]) == len(out["cashflows"]) and v["request"]["requested_by"] == "admin"

    def test_batch_matches_single(self, client, admin, gsec):
        sd = gsec["yield"]["settlement_date"]
        single = client.post(f"{API}/pricing/value", headers=admin,
                             json={"bond_id": gsec["bond"]["id"], "settlement_date": sd, "method": "yield", "value": "7.3"}).json()
        b = client.post(f"{API}/pricing/batch", headers=admin,
                        json={"items": [{"bond_id": gsec["bond"]["id"], "settlement_date": sd, "method": "yield", "value": "7.3"},
                                        {"bond_id": 999999, "settlement_date": sd, "method": "yield", "value": "7.3"}]}).json()
        ok, bad = b["results"]
        assert abs(ok["dirty_price"] - float(single["dirty_price"])) < 1e-9
        assert bad["status"] == "ERROR" and bad["error"]["code"] == "not_found"

    def test_invalid_inputs(self, client, admin, gsec):
        bid = gsec["bond"]["id"]
        _err(client.post(f"{API}/pricing/value", headers=admin,
                         json={"bond_id": bid, "settlement_date": "2099-01-01", "method": "yield", "value": 7}), 422)
        _err(client.post(f"{API}/pricing/value", headers=admin,
                         json={"bond_id": bid, "settlement_date": "2026-12-04", "method": "price"}), 422, "validation_error")
        _err(client.post(f"{API}/pricing/value", headers=admin,
                         json={"bond_id": bid, "settlement_date": "2026-12-04", "method": "price", "value": -5}), 422)
        _err(client.post(f"{API}/pricing/value", headers=admin,
                         json={"bond_id": 999999, "settlement_date": "2026-12-04", "method": "yield", "value": 7}), 404, "not_found")
        _err(client.post(f"{API}/pricing/value", headers=admin, content=b"{not json", ), 422)

    def test_inline_bond(self, client, admin):
        out = client.post(f"{API}/pricing/value", headers=admin, json={
            "bond": {"coupon_pct": "7.10", "issue_date": "2024-04-08", "maturity_date": "2034-04-08"},
            "settlement_date": "2026-10-08", "method": "yield", "value": "7.10", "synthetic": True}).json()
        # on a coupon date a bond priced at its coupon rate is exactly at par
        assert out["synthetic_inputs"] is True and Decimal(out["clean_price"]) == Decimal(100)


class TestCurvesAndMarketData:
    def test_latest_curve_is_model_derived(self, client):
        c = client.get(f"{API}/curves/latest").json()
        assert c["data_category"] == "MODEL_DERIVED"
        r = client.get(f"{API}/curves/{c['id']}/interpolate", params={"tenor": 10}).json()
        assert 0 < r["zero_rate_cc"] < 0.2 and r["extrapolated"] is False
        assert client.get(f"{API}/curves/{c['id']}/interpolate", params={"tenor": 50}).json()["extrapolated"] is True  # longest input ~49.1y (GS 2076)

    def test_providers_never_claim_live(self, client):
        provs = {p["code"]: p for p in client.get(f"{API}/market-data/providers").json()["providers"]}
        assert provs["CCIL"]["access_mode"] == "MANUAL_IMPORT" and provs["FBIL"]["access_mode"] == "MANUAL_IMPORT"
        assert provs["INTRADAY"]["health"]["status"] == "UNCONFIGURED"
        assert all(p["freshness"] != "LIVE" and p["realtime"] is False for p in provs.values())

    def test_observations_have_provenance(self, client):
        items = client.get(f"{API}/market-data/observations", params={"size": 20}).json()["items"]
        assert items
        for o in items:
            assert o["source_url"].startswith("https://www.rbi.org.in/") and o["raw_document_id"] and o["data_category"]

    def test_archive_reingest_is_idempotent(self, client, admin):
        r = client.post(f"{API}/market-data/ingest/rbi", headers=admin, json={"mode": "archive", "rebuild_curves": False})
        assert r.status_code == 200, r.text
        job = r.json()["job"]
        assert job["inserted"] == 0 and job["duplicates"] > 0

    def test_import_ccil_nss_params_file(self, client, admin):
        csv = "Date,ß0,ß1,ß2,ß3,tau1,tau2\n2026-12-02,7.3539,-1.8362,4.6605,2.9226,20.0,2.1324\n2026-12-01,x,1,1,1,1,1\n"
        r = client.post(f"{API}/market-data/import", headers=admin,
                        files={"file": ("zcyc_test.csv", csv.encode("utf-8"), "text/csv")},
                        data={"layout": "nss_params", "provider_code": "CCIL", "data_category": "SYNTHETIC",
                              "rates_in_percent": "true", "compounding": "0",
                              "source_reference": "integration test - illustrative parameters, not CCIL data"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["job"]["status"] == "PARTIAL" and len(body["curves"]) == 1 and body["errors"]
        c = client.get(f"{API}/curves/{body['curves'][0]}").json()
        assert c["data_category"] == "SYNTHETIC" and c["provider"] == "CCIL"

    def test_import_rejects_bad_file(self, client, admin, analyst):
        _err(client.post(f"{API}/market-data/import", headers=admin,
                         files={"file": ("a.pdf", b"%PDF", "application/pdf")},
                         data={"layout": "observations", "provider_code": "MANUAL", "data_category": "HISTORICAL_OBSERVED",
                               "source_reference": "test file"}), 422, "invalid_file")

    def test_analytics_endpoints(self, client):
        conv = client.get(f"{API}/analytics/validation/convention").json()
        assert conv["overall"]["n"] > 0 and conv["overall"]["max_abs"] < 0.01  # bp
        oos = client.get(f"{API}/analytics/validation/out-of-sample").json()
        assert oos["overall"]["yield_bp"]["n"] > 0
        ov = client.get(f"{API}/analytics/overview").json()
        # a SYNTHETIC curve imported by another test must never become the default curve
        assert ov["curve"]["category"] == "MODEL_DERIVED"
        assert any(a["source"] == "INTRADAY" for a in ov["alerts"])


DASHBOARD_GETS = [
    "/api/health/ready", f"{API}/analytics/overview", f"{API}/bonds?size=5", f"{API}/bonds/summary",
    f"{API}/curves?size=5", f"{API}/curves/latest", f"{API}/market-data/providers", f"{API}/market-data/freshness",
    f"{API}/market-data/jobs", f"{API}/market-data/quality?passed=false", f"{API}/market-data/observations?size=5",
    f"{API}/analytics/validation/convention", f"{API}/analytics/elasticity", f"{API}/system/status",
]


@pytest.mark.parametrize("path", DASHBOARD_GETS)
def test_dashboard_read_endpoints(client, path):
    """Every read endpoint the dashboard calls answers 200 for an anonymous (viewer) client."""
    r = client.get(path)
    assert r.status_code == 200, f"{path}: {r.status_code} {r.text[:300]}"


def test_bond_pages(client):
    b = client.get(f"{API}/bonds", params={"bond_type": "FIXED", "size": 1}).json()["items"][0]
    for sub in ("", "/history", "/schedule", "/observations"):
        assert client.get(f"{API}/bonds/{b['id']}{sub}").status_code == 200, sub
    c = client.get(f"{API}/curves/latest").json()
    assert client.get(f"{API}/curves/compare", params={"ids": str(c["id"])}).status_code == 200
    assert client.post(f"{API}/risk/portfolio", json={}).status_code == 200
