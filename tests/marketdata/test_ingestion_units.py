"""Market-data layer unit tests: RBI parsers (on real archived RBI pages), freshness
classification, intraday processing, provider failures and file import parsing."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from bondcore.marketdata import rbi
from bondcore.marketdata.files import parse_file
from bondcore.marketdata.freshness import Freshness, classify, input_is_stale
from bondcore.marketdata.http import PoliteClient, ProviderUnavailable
from bondcore.marketdata.intraday import (
    ConnectionSupervisor, IntradayProcessor, IntradayQuote, RestPollingProvider, UnconfiguredProvider,
)
from bondcore.marketdata.pipeline import canonical_new_issue, normalize_security_name

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "rbi"


def _page(prid):
    return (FIX / f"pr{prid}.html").read_text(encoding="utf8", errors="ignore")


class TestRBIParsers:
    def test_gsec_full_result(self):
        meta = rbi.release_meta(_page(64056), 64056, "u")
        assert meta.pr_date == date(2026, 11, 27) and meta.pr_number == "2026-2027/1578"
        r = rbi.parse_full_result(_page(64056), meta, "GSEC")
        by = {s.name: s for s in r.securities}
        s = by["6.57% GS 2033"]
        assert s.cutoff_price == Decimal("96.30") and s.cutoff_ytm_pct == Decimal("7.2736")
        assert s.wap == Decimal("96.35") and s.way_pct == Decimal("7.2638")
        assert s.values["comp_bids_received_amount_cr"] == Decimal("22948.200")
        assert s.values["notified_amount_cr"] == Decimal("12000")
        # non-competitive rows must not overwrite competitive fields
        assert s.values["noncomp_bids_received_amount_cr"] == Decimal("3.924")
        assert s.raw["cutoff_ytm_pct"] == "(YTM: 7.2736%)"

    def test_tbill_full_result(self):
        meta = rbi.release_meta(_page(64103), 64103, "u")
        r = rbi.parse_full_result(_page(64103), meta, "TBILL")
        assert [s.name for s in r.securities] == ["91-Day", "182-Day", "364-Day"]
        assert r.securities[2].cutoff_price == Decimal("93.6974")
        assert r.securities[0].values["comp_bids_received_amount_cr"] == Decimal("31814.000")

    def test_notices(self):
        n = rbi.parse_gsec_notice(_page(64083), rbi.release_meta(_page(64083), 64083, "u"))
        assert n.auction_date == date(2026, 12, 4) and n.settlement_date == date(2026, 12, 7)
        assert [(s.name, s.maturity_date) for s in n.securities] == [
            ("7.06% GS 2041", date(2041, 7, 27)), ("7.43% GS 2076", date(2076, 1, 19))]
        t = rbi.parse_tbill_notice(_page(64058), rbi.release_meta(_page(64058), 64058, "u"))
        assert t.auction_date == date(2026, 12, 2) and t.settlement_date == date(2026, 12, 3)
        assert [s.tenor_days for s in t.securities] == [91, 182, 364]

    def test_listing_classification(self):
        items = rbi.RBIClient.parse_listing((FIX / "listing_current.html").read_text(encoding="utf8", errors="ignore"))
        cats = {i.prid: i.category for i in items if i.category}
        assert cats[64056] == "GSEC_RESULT" and cats[64103] == "TBILL_RESULT"
        # "Auction Results: Cut-off" summary and state government results are not ingested
        assert all(i.category is None for i in items if "State Government" in i.title or "Cut-off" in i.title)

    def test_security_names(self):
        assert normalize_security_name("6.20% GS 2029*") == ("6.20% GS 2029", True)
        assert canonical_new_issue("New GS 2056", Decimal("7.6300")) == "7.63% GS 2056"
        assert canonical_new_issue("6.57% GS 2033", Decimal("7.2")) is None
        assert rbi.parse_security_name("GOI FRB 2034").kind == "FRB"
        assert rbi.parse_security_name("7.50% GOI SGrB 2056").green


class TestProviderFailures:
    def test_http_503_raises_after_retries(self, monkeypatch):
        monkeypatch.setattr("time.sleep", lambda s: None)
        calls = {"n": 0}

        def handler(req):
            calls["n"] += 1
            return httpx.Response(503)

        c = PoliteClient("test", 0, 5, max_retries=2, transport=httpx.MockTransport(handler))
        with pytest.raises(ProviderUnavailable):
            c.get("https://example.invalid/x")
        assert calls["n"] == 3

    def test_transport_error_and_health(self, monkeypatch):
        monkeypatch.setattr("time.sleep", lambda s: None)

        def handler(req):
            raise httpx.ConnectError("down")

        client = rbi.RBIClient("https://www.rbi.org.in", "t", 0,
                               client=PoliteClient("t", 0, 5, 1, transport=httpx.MockTransport(handler)))
        status, latency, msg = client.health_check()
        assert status == "DOWN" and latency is None and "ConnectError" in msg

    def test_404_not_retried(self):
        calls = {"n": 0}

        def handler(req):
            calls["n"] += 1
            return httpx.Response(404)

        c = PoliteClient("t", 0, 5, 3, transport=httpx.MockTransport(handler))
        with pytest.raises(ProviderUnavailable):
            c.get("https://example.invalid/x")
        assert calls["n"] == 1


class TestFreshness:
    NOW = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)

    def test_scheduled_publication_never_live(self):
        f = classify(data_category="HISTORICAL_OBSERVED", observed_at=self.NOW, provider_realtime=False,
                     expected_max_age_hours=192, now=self.NOW)
        assert f is Freshness.CURRENT

    def test_stale_when_older_than_cadence(self):
        f = classify(data_category="HISTORICAL_OBSERVED", observed_at=date(2026, 11, 1), provider_realtime=False,
                     expected_max_age_hours=192, now=self.NOW)
        assert f is Freshness.STALE

    def test_intraday_live_delayed_stale(self):
        kw = dict(data_category="INTRADAY", provider_realtime=True, expected_max_age_hours=1, now=self.NOW)
        assert classify(observed_at=self.NOW - timedelta(seconds=3), **kw) is Freshness.LIVE
        assert classify(observed_at=self.NOW - timedelta(minutes=5), **kw) is Freshness.DELAYED
        assert classify(observed_at=self.NOW - timedelta(hours=2), **kw) is Freshness.STALE
        # a non-realtime provider can never be LIVE, however recent
        assert classify(observed_at=self.NOW, data_category="INTRADAY", provider_realtime=False,
                        expected_max_age_hours=1, now=self.NOW) is not Freshness.LIVE

    def test_other_labels(self):
        assert classify(data_category="SYNTHETIC", observed_at=self.NOW, provider_realtime=True,
                        expected_max_age_hours=1, now=self.NOW) is Freshness.SIMULATED
        assert classify(data_category="BENCHMARK", observed_at=None, provider_realtime=False,
                        expected_max_age_hours=1) is Freshness.UNAVAILABLE
        assert input_is_stale(date(2026, 11, 1), date(2026, 12, 3), 10)
        assert not input_is_stale(date(2026, 11, 30), date(2026, 12, 3), 10)


def q(eid, ts, price="99.5", inst="X"):
    return IntradayQuote("TEST", inst, eid, ts, price=Decimal(price))


class TestIntraday:
    NOW = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)

    def test_missing_and_malformed_quotes_rejected(self):
        p = IntradayProcessor(True, now=lambda: self.NOW)
        t = self.NOW - timedelta(seconds=1)
        bad = [IntradayQuote("TEST", "X", "a", t),  # no price and no yield
               IntradayQuote("TEST", "X", "b", t, price=Decimal("99"), bid=Decimal("99.2"), ask=Decimal("99.1")),  # crossed
               IntradayQuote("TEST", "X", "c", t.replace(tzinfo=None), price=Decimal("99")),  # naive timestamp
               IntradayQuote("TEST", "X", "d", t, yield_=Decimal("0.75"))]  # yield out of range
        out = p.process(bad)
        assert sorted((o.quote.event_id, o.status) for o in out) == [(e, "INVALID") for e in "abcd"]
        assert p.stats.accepted == 0
        # found in the audit: one naive timestamp in a batch used to raise TypeError for the whole batch
        mixed = p.process([q("e", t), bad[2]])
        assert {(o.quote.event_id, o.status) for o in mixed} == {("e", "ACCEPTED"), ("c", "INVALID")}

    def test_duplicates_ordering_validation(self):
        stored, revalued = [], []
        p = IntradayProcessor(True, persist=lambda qq, f: stored.append((qq.event_id, f)), revalue=lambda qq: revalued.append(qq.event_id),
                              now=lambda: self.NOW)
        t = self.NOW - timedelta(seconds=2)
        out = p.process([q("1", t), q("1", t), q("2", t + timedelta(seconds=1)), q("3", t - timedelta(seconds=30)),
                         q("4", t, price="-1"), q("5", self.NOW + timedelta(hours=1))])
        # a batch is processed in event-time order; duplicates and invalid quotes are not stored
        assert [(o.quote.event_id, o.status) for o in out] == [
            ("3", "ACCEPTED"), ("1", "ACCEPTED"), ("1", "DUPLICATE"), ("4", "INVALID"), ("2", "ACCEPTED"), ("5", "INVALID")]
        assert [e for e, _ in stored] == ["3", "1", "2"]
        assert p.stats.duplicates == 1 and p.stats.invalid == 2 and p.stats.accepted == 3
        # replaying the same batch creates no new observations
        p.process([q("1", t), q("2", t + timedelta(seconds=1))])
        assert p.stats.accepted == 3 and len(stored) == 3
        # a quote older than the last accepted one for the instrument, arriving in a later batch, is out of order
        late = p.process([q("6", t - timedelta(seconds=10))])
        assert late[0].status == "OUT_OF_ORDER" and p.stats.out_of_order == 1 and len(stored) == 3

    def test_stale_quotes_not_revalued_or_live(self):
        revalued = []
        p = IntradayProcessor(True, revalue=lambda qq: revalued.append(qq), now=lambda: self.NOW)
        out = p.process([q("a", self.NOW - timedelta(hours=3))])
        assert out[0].freshness is Freshness.STALE and not revalued

    def test_unconfigured_provider(self):
        sup = ConnectionSupervisor(UnconfiguredProvider(), IntradayProcessor(False))
        assert sup.tick() == [] and sup.state.status == "UNCONFIGURED"
        assert UnconfiguredProvider().health()[0] == "UNCONFIGURED"

    def test_supervisor_backoff_down_and_recovery(self):
        fail = {"on": True}

        def handler(req):
            if fail["on"]:
                return httpx.Response(500)
            ts = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
            return httpx.Response(200, json=[{"instrument": "X", "event_id": "e1", "ts": ts, "price": 99.1}])

        prov = RestPollingProvider("TEST", "https://provider.invalid/q", "k", True, transport=httpx.MockTransport(handler))
        clock = {"t": 0.0}
        notes = []
        sup = ConnectionSupervisor(prov, IntradayProcessor(True), min_interval_s=1, clock=lambda: clock["t"], notify=notes.append)
        for _ in range(3):
            sup.tick()
            clock["t"] += 1000
        assert sup.state.status == "DOWN" and notes and "DOWN" in notes[0]
        fail["on"] = False
        out = sup.tick()
        assert sup.state.status == "UP" and out[0].status == "ACCEPTED" and "recovered" in notes[-1]

    def test_rate_limit_respected(self):
        def handler(req):
            return httpx.Response(429, headers={"Retry-After": "30"})

        prov = RestPollingProvider("TEST", "https://provider.invalid/q", "k", True, transport=httpx.MockTransport(handler))
        clock = {"t": 100.0}
        sup = ConnectionSupervisor(prov, IntradayProcessor(True), clock=lambda: clock["t"])
        sup.tick()
        assert sup.state.next_attempt_at == 130.0
        assert sup.tick() == []  # still waiting


class TestFileImport:
    def test_nss_params_csv_ccil_layout(self):
        csv = "Date,ß0,ß1,ß2,ß3,tau1,tau2\n2026-12-02,7.3539,-1.8362,4.6605,2.9226,20.0,2.1324\n2026-12-01,7.35,abc,1,1,1,1\n"
        rep = parse_file(csv.encode("utf-8"), "zcyc.csv", "nss_params", rates_in_percent=True)
        assert rep.rows_valid == 1 and len(rep.errors) == 1 and "not a number" in rep.errors[0]
        rec = rep.records[0]
        assert abs(rec["beta0"] - 0.073539) < 1e-12 and rec["tau1"] == 20.0

    def test_observations_csv_requires_unit(self):
        # matrix L2: PRICE is no longer a registered type, so the second row is CLOSE_PRICE (unit still missing)
        csv = "date,instrument,observation_type,value,unit\n2026-12-01,7.06% GS 2041,CLOSE_YIELD,7.12,decimal\n2026-12-01,X,CLOSE_PRICE,99,\n"
        rep = parse_file(csv.encode(), "o.csv", "observations", rates_in_percent=True)
        assert rep.rows_valid == 1 and rep.records[0]["value"] == Decimal("0.0712")
        assert len(rep.errors) == 1 and "unit missing" in rep.errors[0]
        # a 'decimal' unit on a yield declared in percent is stored, with a warning
        assert [i.code for i in rep.rows[0].issues if i.severity == "WARNING"] == ["unit_family_mismatch"]

    def test_unsupported_type(self):
        with pytest.raises(ValueError):
            parse_file(b"x", "a.pdf", "observations", True)
