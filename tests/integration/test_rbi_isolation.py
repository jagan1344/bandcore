"""Matrix section K: manual imports leave the RBI data, model curves and market valuations unchanged.

The expected values were recorded with the code of commit b2e271e (before the importer remediation) on a test
database seeded from the bundled RBI archive: rbi_baseline_b2e271e.json. Model curves are compared by zero rates
with a 0.1 bp tolerance, because the NSS fit is not bit-for-bit repeatable between two fits of the same data
(see rbi_fingerprint.model_curve_values). Within one test run, before/after comparisons are exact."""

from __future__ import annotations

import json
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from rbi_fingerprint import market_valuations, model_curve_values, model_curves, rbi_observations
from sqlalchemy import select

from bondcore.config import PROJECT_ROOT
from bondcore.db import models as m
from bondcore.marketdata import import_rules as ir

API = "/api/v1"
PU = "INR per 100 face (clean)"
BASE_COMMIT = "b2e271e"

SEED = {"inserted": 2250, "documents": 200, "rejected": 18, "curves": 47}
BASE = json.loads((Path(__file__).parent / "rbi_baseline_b2e271e.json").read_text())
RBI_OBS = {"count": 2250, "sha256": "114804277bd70949416080e988cd7b9355bb9f09b57ecdfd6ceefba3ac7f0b3a"}
MARKET = [("5.91% GS 2028", "5.91% GS 2028", "2025-12-26", "100.1800000000", "0.057850561733"),
          ("6.03% GS 2029", "6.03% GS 2029", "2026-07-17", "99.6100000000", "0.062219870905"),
          ("6.20% GS 2029", "6.20% GS 2029", "2026-11-27", "98.0500000000", "0.069990786912")]
CURVE_TOL = 1e-5  # 0.1 bp


def assert_curves_match_base(values: list) -> None:
    base = BASE["model_curve_values"]
    assert [list(v[:2]) for v in values] == [b[:2] for b in base]  # same dates, same validation status
    worst = max(abs(x - y) for v, b in zip(values, base) for x, y in zip(v[2], b[2]))
    assert worst < CURVE_TOL, f"model zero rates differ from b2e271e by {worst * 1e4:.4f} bp"
RBI_FILES = ["src/bondcore/marketdata/rbi.py", "src/bondcore/marketdata/rbi_fetch.py", "src/bondcore/marketdata/pipeline.py",
             "src/bondcore/marketdata/validation.py", "src/bondcore/services/curves.py", "src/bondcore/services/valuation.py"]


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(ir, "clock", lambda: datetime(2026, 12, 5, 4, 30, tzinfo=timezone.utc))


def session():
    from bondcore.db.session import get_sessionmaker

    return get_sessionmaker()()


def window_ids(db, end: date) -> list[int]:
    from bondcore.services.curves import observations_in_window

    return sorted(o.id for o, _b in observations_in_window(db, end))


def providers(db) -> list[dict]:
    return [{c.key: getattr(p, c.key) for c in m.Provider.__table__.columns}
            for p in db.scalars(select(m.Provider).order_by(m.Provider.code)).all()]


def upload(client, admin, text, provider="MANUAL", category="SYNTHETIC", name="k.csv"):
    return client.post(f"{API}/market-data/import", headers=admin, files={"file": (name, text.encode(), "text/csv")},
                       data={"layout": "observations", "provider_code": provider, "data_category": category,
                             "rates_in_percent": "true", "source_reference": "synthetic isolation test", "currency": "INR"})


def test_k1_k8_seed_and_rbi_fingerprint(seeded_db):
    assert seeded_db["seed"] == SEED
    assert BASE["rbi_observations"] == RBI_OBS and [tuple(x) for x in BASE["market_valuations"]] == MARKET
    db = session()
    try:
        assert rbi_observations(db) == RBI_OBS
        assert_curves_match_base(model_curve_values(db))
    finally:
        db.close()


def test_k2_k3_k4_k5_k7_manual_imports_change_nothing_rbi(client, admin, seeded_db):
    from bondcore.marketdata.pipeline import ensure_reference_data
    from bondcore.services.curves import rebuild_model_curves

    db = session()
    try:
        rbi = db.scalar(select(m.Provider).where(m.Provider.code == "RBI"))
        target = db.scalar(select(m.MarketObservation).where(
            m.MarketObservation.provider_id == rbi.id, m.MarketObservation.observation_type == "AUCTION_CUTOFF_PRICE",
            m.MarketObservation.bond_id.is_not(None), m.MarketObservation.settlement_date.is_not(None))
            .order_by(m.MarketObservation.observation_date.desc()).limit(1))
        snap = {c.key: getattr(target, c.key) for c in m.MarketObservation.__table__.columns}
        end = target.observation_date
        win_before = window_ids(db, end)
        prov_before = providers(db)
        curves_before = model_curves(db)
        assert market_valuations(db) == MARKET
    finally:
        db.close()

    inst, d, sd = target.instrument_ref, target.observation_date, target.settlement_date
    hdr = "date,instrument,observation_type,value,unit,settlement_date\n"
    # K5: reserved auction types, for every importer provider
    for prov, cat in (("MANUAL", "SYNTHETIC"), ("FBIL", "BENCHMARK"), ("CCIL", "BENCHMARK")):
        r = upload(client, admin, hdr + f"{d},{inst},AUCTION_CUTOFF_PRICE,99.99,{PU},{sd}\n", prov, cat)
        assert r.status_code == 200, r.text
        assert [i["code"] for i in r.json()["issues"]] == ["reserved_observation_type"] and r.json()["job"]["inserted"] == 0
    # K4: same instrument, date and settlement as the RBI row, non-auction type: stored separately
    r = upload(client, admin, hdr + f"{d},{inst},CLOSE_PRICE,{target.normalized_value + 1},{PU},{sd}\n")
    assert r.status_code == 200 and r.json()["job"]["inserted"] == 1
    # a spread of other manual imports
    upload(client, admin, hdr + f"{d},{inst},CLOSE_YIELD,7.1,percent s.a.,{sd}\n")
    upload(client, admin, hdr + f"{d},TEST K OTHER,CLEAN_PRICE,99,{PU},{sd}\n", "FBIL", "BENCHMARK")
    client.post(f"{API}/market-data/import", headers=admin,
                files={"file": ("k.csv", f"date,beta0,beta1,beta2,beta3,tau1,tau2\n{d},7.3,-1.8,4.6,2.9,20,2.1\n".encode(), "text/csv")},
                data={"layout": "nss_params", "provider_code": "CCIL", "data_category": "SYNTHETIC",
                      "source_reference": "synthetic isolation test"})

    db = session()
    try:
        ensure_reference_data(db)
        db.commit()
        after = db.get(m.MarketObservation, snap["id"])
        assert {c.key: getattr(after, c.key) for c in m.MarketObservation.__table__.columns} == snap
        assert window_ids(db, end) == win_before
        assert rebuild_model_curves(db, force=False) == []
        db.rollback()
        assert rbi_observations(db) == RBI_OBS
        assert model_curves(db) == curves_before  # exact: same rows, same parameters
        assert_curves_match_base(model_curve_values(db))
        assert market_valuations(db) == MARKET
        assert providers(db) == prov_before
    finally:
        db.close()


def test_k6_rbi_code_untouched():
    try:
        out = subprocess.run(["git", "diff", "--name-only", BASE_COMMIT, "--", *RBI_FILES], cwd=PROJECT_ROOT,
                             capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        pytest.skip(f"git not available: {exc}")
    assert out.strip() == ""
