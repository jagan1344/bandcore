"""Fingerprints of the RBI archive data, model curves and market valuations in the test database.

Used by test_rbi_isolation.py to prove that manual imports leave the RBI workflow unchanged. The expected
values in that test were recorded from commit b2e271e, before the importer remediation."""

from __future__ import annotations

import hashlib
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from bondcore.db import models as m


def _h(rows) -> str:
    d = hashlib.sha256()
    for r in rows:
        d.update(("|".join("" if v is None else str(v) for v in r) + "\n").encode())
    return d.hexdigest()


def rbi_observations(db: Session) -> dict:
    rbi = db.scalar(select(m.Provider).where(m.Provider.code == "RBI"))
    rows = db.execute(
        select(m.MarketObservation.instrument_ref, m.MarketObservation.observation_type, m.MarketObservation.observation_date,
               m.MarketObservation.settlement_date, m.MarketObservation.normalized_value, m.MarketObservation.currency,
               m.MarketObservation.validation_status, m.MarketObservation.original_value)
        .where(m.MarketObservation.provider_id == rbi.id)
        .order_by(m.MarketObservation.instrument_ref, m.MarketObservation.observation_type,
                  m.MarketObservation.observation_date, m.MarketObservation.settlement_date)).all()
    rows = [(a, b, c, d, f"{e:.12f}", f, g.value, h) for a, b, c, d, e, f, g, h in rows]
    return {"count": len(rows), "sha256": _h(rows)}


def model_curves(db: Session) -> dict:
    prov = db.scalar(select(m.Provider).where(m.Provider.code == "BONDCORE_MODEL"))
    rows = db.execute(select(m.YieldCurve.curve_date, m.YieldCurve.params, m.YieldCurve.validation_status)
                      .where(m.YieldCurve.provider_id == prov.id)
                      .order_by(m.YieldCurve.curve_date, m.YieldCurve.id)).all()
    norm = []
    for d, p, s in rows:
        p = {k: (round(v, 12) if isinstance(v, float) else v) for k, v in sorted((p or {}).items())
             if k in ("beta0", "beta1", "beta2", "beta3", "tau1", "tau2")}
        norm.append((d, p, s.value))
    return {"count": len(norm), "sha256": _h(norm)}


CURVE_TENORS = (0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 30.0)


def model_curve_values(db: Session) -> list:
    """BONDCORE_MODEL curves as (curve_date, validation_status, zero rates on CURVE_TENORS).

    The fitted NSS parameters are not bit-for-bit repeatable between two fits of the same data (measured:
    parameters of 3 of 47 curves differed by up to 1e-3 between two fresh seeds, zero rates by under 0.01 bp),
    so comparisons with a recorded baseline use zero rates and a tolerance, not a parameter hash."""
    from bondcore.services.curves import curve_from_row

    prov = db.scalar(select(m.Provider).where(m.Provider.code == "BONDCORE_MODEL"))
    out = []
    for row in db.scalars(select(m.YieldCurve).where(m.YieldCurve.provider_id == prov.id)
                          .order_by(m.YieldCurve.curve_date, m.YieldCurve.id)).all():
        c = curve_from_row(row)
        out.append((str(row.curve_date), row.validation_status.value, [round(c.zero_rate(t), 12) for t in CURVE_TENORS]))
    return out


def market_valuations(db: Session, settlement: date = date(2026, 12, 4), n: int = 3) -> list:
    """Input observation, clean price and yield of the first n priceable fixed-coupon bonds from the RBI bond
    master, valued with method 'market' (read-only: resolve_input + run_engine, nothing is persisted)."""
    from bondcore.services.valuation import resolve_input, run_engine

    rbi = db.scalar(select(m.Provider).where(m.Provider.code == "RBI"))
    bonds = db.scalars(select(m.Bond).where(m.Bond.bond_type == "FIXED", m.Bond.priceable.is_(True),
                                            m.Bond.source_provider_id == rbi.id)
                       .order_by(m.Bond.maturity_date).limit(n)).all()
    out = []
    for b in bonds:
        inp = resolve_input(db, b, settlement, "market", None, None, False)
        res, _ = run_engine(b, settlement, inp)
        out.append((b.security_code, inp.observation.instrument_ref, str(inp.observation.observation_date),
                    f"{res.clean_price:.10f}", f"{res.ytm:.12f}"))
    return out
