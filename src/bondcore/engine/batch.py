"""Vectorised batch pricing for throughput.

Cash flows for N bonds are packed into padded (N x K) NumPy arrays once; a
batch of yields can then be priced (and solved) with array operations. This is
the path used by portfolio revaluation and the batch API.

The batch Newton solver is the same algorithm as the scalar solver applied
element-wise; bonds that fail to converge are re-solved with the scalar
(bracketed) solver so results are identical to single-bond pricing within
the documented tolerance.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Sequence

import numpy as np

from .cashflows import CashFlowSchedule, build_cashflows
from .instruments import Bond, YieldConvention
from .pricing import solve_yield


@dataclass
class PackedBatch:
    schedules: list[CashFlowSchedule]
    amounts: np.ndarray  # (N, K)
    times: np.ndarray  # (N, K) yield-convention times in years
    m: np.ndarray  # (N,) compounding frequency (0 for money market)
    accrued: np.ndarray  # (N,)


def pack(bonds: Sequence[Bond], settlements: Sequence[date]) -> PackedBatch:
    schedules = [build_cashflows(b, s) for b, s in zip(bonds, settlements)]
    k = max(len(c.flows) for c in schedules)
    n = len(schedules)
    amounts = np.zeros((n, k))
    times = np.zeros((n, k))
    m = np.zeros(n)
    acc = np.zeros(n)
    for i, c in enumerate(schedules):
        a = c.amounts
        t = c.yield_times
        amounts[i, : len(a)] = a
        times[i, : len(t)] = t
        m[i] = 0 if c.bond.yield_convention is YieldConvention.MONEY_MARKET else c.bond.compounding
        acc[i] = float(c.accrued)
    return PackedBatch(schedules, amounts, times, m, acc)


def batch_dirty_prices(pb: PackedBatch, yields: np.ndarray) -> np.ndarray:
    y = np.asarray(yields, dtype=float)
    mm = pb.m == 0
    mcomp = np.where(mm, 1.0, pb.m)
    base = 1.0 + y / mcomp
    disc = np.exp(-(mcomp[:, None] * pb.times) * np.log(base)[:, None])
    prices = np.sum(pb.amounts * disc, axis=1)
    if mm.any():
        prices[mm] = pb.amounts[mm, 0] / (1.0 + y[mm] * pb.times[mm, 0])
    return prices


def batch_yields(pb: PackedBatch, clean_prices: np.ndarray, tol: float = 1e-12, max_iter: int = 50) -> np.ndarray:
    target = np.asarray(clean_prices, dtype=float) + pb.accrued
    mm = pb.m == 0
    mcomp = np.where(mm, 1.0, pb.m)
    horizon = np.maximum(pb.times.max(axis=1), 1e-6)
    y = (pb.amounts.sum(axis=1) / target - 1.0) / horizon
    y = np.clip(y, -0.4, 1.0)
    done = np.zeros(len(y), dtype=bool)
    for _ in range(max_iter):
        base = 1.0 + y / mcomp
        logb = np.log(base)
        v = np.exp(-(mcomp[:, None] * pb.times) * logb[:, None])
        p = np.sum(pb.amounts * v, axis=1)
        d1 = -np.sum(pb.amounts * pb.times * v, axis=1) / base
        step = (p - target) / d1
        y_new = y - step
        y_new = np.where(1.0 + y_new / mcomp <= 0, y - step / 4, y_new)
        newly = np.abs(y_new - y) < tol
        y = np.where(done, y, y_new)
        done |= newly
        if done.all():
            break
    if mm.any():
        y[mm] = (pb.amounts[mm, 0] / target[mm] - 1.0) / pb.times[mm, 0]
    # fall back to the scalar bracketed solver where Newton did not converge
    for i in np.where(~done & ~mm)[0]:
        y[i], _ = solve_yield(pb.schedules[i], float(target[i]))
    return y
