"""Valuation orchestration: resolves inputs (explicit, market observation or
curve), calls the engine, attaches provenance/freshness, persists results."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from bondcore import __version__
from bondcore.db import models as m
from bondcore.engine.cashflows import build_cashflows
from bondcore.engine.curves import key_rate_dv01, price_on_curve, solve_z_spread
from bondcore.engine.errors import EngineError
from bondcore.engine.pricing import PricingResult, price_from_yield, yield_from_price
from bondcore.marketdata.freshness import input_is_stale
from bondcore.services.bonds import to_engine
from bondcore.services.curves import curve_from_row, latest_curve

MAX_INPUT_GAP_DAYS = 10  # an observed input older than this relative to settlement is STALE


class InputError(Exception):
    """Required market input is missing or unusable."""

    code = "missing_market_data"


@dataclass
class ResolvedInput:
    method: str  # yield / price / curve
    value: Decimal | None
    category: str
    observation: m.MarketObservation | None = None
    curve: m.YieldCurve | None = None
    stale: bool = False
    note: str = ""


def latest_observation(session: Session, bond_id: int, obs_type: str, on_or_before: date) -> m.MarketObservation | None:
    return session.scalar(
        select(m.MarketObservation)
        .where(m.MarketObservation.bond_id == bond_id, m.MarketObservation.observation_type == obs_type,
               m.MarketObservation.observation_date <= on_or_before,
               m.MarketObservation.validation_status != m.ValidationStatus.REJECTED)
        .order_by(m.MarketObservation.observation_date.desc(), m.MarketObservation.id.desc()).limit(1)
    )


def resolve_input(session: Session, bond: m.Bond, settlement: date, method: str, value: Decimal | None,
                  curve_id: int | None, synthetic: bool) -> ResolvedInput:
    if method in ("yield", "price"):
        if value is None:
            raise InputError(f"method '{method}' requires an explicit value")
        return ResolvedInput(method, value, "SYNTHETIC" if synthetic else "USER_INPUT")
    if method == "market":
        obs = latest_observation(session, bond.id, "AUCTION_CUTOFF_PRICE", settlement)
        if obs is None:
            raise InputError(f"No observed market price for {bond.security_code} on or before {settlement}")
        stale = input_is_stale(obs.observation_date, settlement, MAX_INPUT_GAP_DAYS)
        return ResolvedInput("price", obs.normalized_value, obs.data_category.value, observation=obs, stale=stale,
                             note=f"Observed {obs.observation_type} {obs.observation_date} ({obs.source_identifier})")
    if method == "curve":
        row = session.get(m.YieldCurve, curve_id) if curve_id else latest_curve(session, settlement)
        if row is None:
            raise InputError("No yield curve available on or before the settlement date")
        stale = input_is_stale(row.curve_date, settlement, MAX_INPUT_GAP_DAYS)
        return ResolvedInput("curve", None, row.data_category.value, curve=row, stale=stale,
                             note=f"Curve #{row.id} {row.curve_date} ({row.data_category.value})")
    raise InputError(f"Unknown method '{method}'")


def run_engine(bond_row: m.Bond, settlement: date, inp: ResolvedInput) -> tuple[PricingResult, dict]:
    eng = to_engine(bond_row)
    extra: dict = {}
    if inp.method == "yield":
        res = price_from_yield(eng, settlement, inp.value)
    elif inp.method == "price":
        res = yield_from_price(eng, settlement, inp.value)
    else:
        curve = curve_from_row(inp.curve)
        res = price_on_curve(eng, settlement, curve)
        cfs = res.cashflows
        extra["key_rate_dv01"] = {str(k): v for k, v in key_rate_dv01(cfs, curve).items()}
        extra["discount_factors"] = [curve.discount_factor(f.curve_time) for f in cfs.flows]
    return res, extra


def serialize_result(res: PricingResult, extra: dict | None = None) -> dict:
    extra = extra or {}
    cfs = res.cashflows
    dfs = extra.get("discount_factors")
    y = float(res.ytm)
    m_ = res.compounding or 1
    flows = []
    for i, f in enumerate(cfs.flows):
        if dfs:
            df = dfs[i]
        elif res.compounding:
            df = (1 + y / m_) ** (-m_ * float(f.yield_time))
        else:
            df = 1 / (1 + y * float(f.yield_time))
        flows.append({
            "accrual_start": f.accrual_start.isoformat(), "accrual_end": f.accrual_end.isoformat(),
            "payment_date": f.payment_date.isoformat(), "coupon": str(f.coupon.quantize(Decimal("1e-10"))),
            "principal": str(f.principal), "amount": str(f.amount.quantize(Decimal("1e-10"))), "kind": f.kind,
            "regular": f.regular, "yield_time": float(f.yield_time), "curve_time": f.curve_time,
            "discount_factor": df, "present_value": float(f.amount) * df,
        })
    diag = dict(res.diagnostics)
    return {
        "bond_id": res.bond_id,
        "settlement_date": res.settlement.isoformat(),
        "method": res.method,
        "clean_price": str(res.clean_price),
        "dirty_price": str(res.dirty_price),
        "accrued_interest": str(res.accrued_interest),
        "ytm": str(res.ytm),
        "ytm_pct": float(res.ytm) * 100,
        "yield_convention": res.yield_convention,
        "compounding": res.compounding,
        "previous_coupon": cfs.previous_coupon.isoformat() if cfs.previous_coupon else None,
        "next_coupon": cfs.next_coupon.isoformat() if cfs.next_coupon else None,
        "accrual_days": cfs.accrual_days,
        "days_to_maturity": cfs.days_to_maturity,
        "risk": {
            "macaulay_duration": str(res.risk.macaulay_duration),
            "modified_duration": str(res.risk.modified_duration),
            "convexity": str(res.risk.convexity),
            "dv01": str(res.risk.dv01),
            "effective_duration": diag.get("effective_duration"),
            "effective_convexity": diag.get("effective_convexity"),
            "curve_dv01": diag.get("curve_dv01"),
            "key_rate_dv01": extra.get("key_rate_dv01"),
        },
        "solver": {"method": res.solver.method, "iterations": res.solver.iterations, "residual": res.solver.residual}
        if res.solver else None,
        "cashflows": flows,
    }


def value_bond(session: Session, bond_row: m.Bond, settlement: date, method: str, value: Decimal | None = None,
               curve_id: int | None = None, actor: str = "anonymous", synthetic: bool = False,
               persist: bool = True) -> dict:
    inp = resolve_input(session, bond_row, settlement, method, value, curve_id, synthetic)
    t0 = time.perf_counter()
    error = None
    try:
        res, extra = run_engine(bond_row, settlement, inp)
    except EngineError as exc:
        error = exc
    calc_ms = (time.perf_counter() - t0) * 1000

    category = inp.category if inp.category in m.DataCategory.__members__ else (
        "SYNTHETIC" if synthetic else "HISTORICAL_OBSERVED")
    if inp.category == "USER_INPUT":
        category = "SYNTHETIC" if synthetic else "HISTORICAL_OBSERVED"
    req = m.ValuationRequest(
        bond_id=bond_row.id, settlement_date=settlement, method=method,
        inputs={"value": str(value) if value is not None else None, "curve_id": inp.curve.id if inp.curve else None,
                "resolved_method": inp.method, "input_source": inp.category, "note": inp.note},
        input_category=m.DataCategory(category), input_observation_id=inp.observation.id if inp.observation else None,
        curve_id=inp.curve.id if inp.curve else None, requested_by=actor,
    )
    if error is not None:
        if persist:
            session.add(req)
            session.flush()
            session.add(m.ValuationResult(request_id=req.id, status="ERROR", error_code=error.code,
                                          error_message=str(error), calc_ms=calc_ms, engine_version=__version__))
        raise error

    out = serialize_result(res, extra)
    # comparison with an independently observed market price (only when comparable: same settlement)
    observed = None
    if inp.method == "curve":
        obs = session.scalar(select(m.MarketObservation).where(
            m.MarketObservation.bond_id == bond_row.id, m.MarketObservation.observation_type == "AUCTION_CUTOFF_PRICE",
            m.MarketObservation.settlement_date == settlement).limit(1))
        if obs is not None:
            cfs = build_cashflows(to_engine(bond_row), settlement)
            observed = {"observed_clean": str(obs.normalized_value), "observation_id": obs.id,
                        "source_identifier": obs.source_identifier, "source_url": obs.source_url,
                        "model_minus_observed": float(Decimal(out["clean_price"]) - obs.normalized_value)}
            try:
                curve = curve_from_row(inp.curve)
                observed["z_spread_bp"] = solve_z_spread(cfs, curve, float(obs.normalized_value + cfs.accrued)) * 1e4
            except EngineError:
                pass
    out.update({
        "input": {
            "source": inp.category, "note": inp.note, "stale": inp.stale,
            "observation": {"id": inp.observation.id, "date": inp.observation.observation_date.isoformat(),
                            "settlement": inp.observation.settlement_date.isoformat() if inp.observation.settlement_date else None,
                            "source_url": inp.observation.source_url, "source_identifier": inp.observation.source_identifier,
                            "value": str(inp.observation.normalized_value)} if inp.observation else None,
            "curve": {"id": inp.curve.id, "date": inp.curve.curve_date.isoformat(), "category": inp.curve.data_category.value,
                      "method": inp.curve.method, "rmse_bp": inp.curve.fit_rmse_bp} if inp.curve else None,
        },
        "synthetic_inputs": synthetic,
        "observed_comparison": observed,
        "calc_ms": calc_ms,
        "engine_version": __version__,
        "status": "OK_STALE_INPUT" if inp.stale else "OK",
    })
    if persist:
        session.add(req)
        session.flush()
        vr = m.ValuationResult(
            request_id=req.id, status=out["status"], clean_price=res.clean_price, dirty_price=res.dirty_price,
            accrued_interest=res.accrued_interest, model_yield=res.ytm,
            observed_price=Decimal(observed["observed_clean"]) if observed else (inp.value if inp.method == "price" else None),
            calc_ms=calc_ms, engine_version=__version__,
            diagnostics={"input": out["input"], "solver": out["solver"]},
        )
        for f in out["cashflows"]:
            vr.cash_flows.append(m.CashFlowRow(
                accrual_start=date.fromisoformat(f["accrual_start"]), accrual_end=date.fromisoformat(f["accrual_end"]),
                payment_date=date.fromisoformat(f["payment_date"]), coupon=Decimal(f["coupon"]), principal=Decimal(f["principal"]),
                time_years=f["curve_time"], discount_factor=f["discount_factor"], present_value=f["present_value"]))
        vr.risk = m.RiskMetricRow(macaulay_duration=res.risk.macaulay_duration, modified_duration=res.risk.modified_duration,
                                  convexity=res.risk.convexity, dv01=res.risk.dv01,
                                  effective_duration=out["risk"]["effective_duration"],
                                  key_rate_dv01=out["risk"]["key_rate_dv01"])
        session.add(vr)
        session.flush()
        out["valuation_id"] = vr.id
    return out
