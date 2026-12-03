"""API load test (Locust).

Run against a BondCore API instance started for benchmarking (rate limit raised so the
limiter does not dominate the measurement), e.g. via benchmarks/run_api_bench.sh.

Key: BONDCORE_BENCH_API_KEY (an analyst key created with `bondcore create-user`).

Traffic mix (weights): single valuation from yield (persisted, writes to DB) 5, YTM from
price (not persisted) 3, bond list with latest observations 2, latest curve 1,
vectorised batch of 100 valuations 1.
"""

from __future__ import annotations

import os
import random

from locust import HttpUser, between, task

KEY = os.environ.get("BONDCORE_BENCH_API_KEY", "")
SETTLE = "2026-12-04"


class AnalystUser(HttpUser):
    wait_time = between(0.0, 0.05)

    def on_start(self):
        self.client.headers.update({"X-API-Key": KEY})
        r = self.client.get("/api/v1/bonds?bond_type=FIXED&size=100", name="setup: bonds")
        items = r.json()["items"] if r.ok else []
        self.bond_ids = [b["id"] for b in items if b["priceable"] and b["maturity_date"] > SETTLE] or [1]

    @task(5)
    def value_from_yield(self):
        self.client.post("/api/v1/pricing/value", name="POST /pricing/value (yield)", json={
            "bond_id": random.choice(self.bond_ids), "settlement_date": SETTLE, "method": "yield",
            "value": f"{random.uniform(6.0, 8.0):.4f}"})

    @task(3)
    def ytm(self):
        self.client.post("/api/v1/pricing/ytm", name="POST /pricing/ytm", json={
            "bond_id": random.choice(self.bond_ids), "settlement_date": SETTLE, "clean_price": f"{random.uniform(92, 104):.4f}"})

    @task(2)
    def bonds(self):
        self.client.get("/api/v1/bonds?size=50", name="GET /bonds")

    @task(1)
    def curve(self):
        self.client.get("/api/v1/curves/latest", name="GET /curves/latest")

    @task(1)
    def batch(self):
        items = [{"bond_id": random.choice(self.bond_ids), "settlement_date": SETTLE, "method": "yield",
                  "value": f"{random.uniform(6.0, 8.0):.4f}"} for _ in range(100)]
        self.client.post("/api/v1/pricing/batch", name="POST /pricing/batch (100)", json={"items": items})
