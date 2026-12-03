"use client";

import Link from "next/link";
import { useApi } from "@/lib/api";
import { bp, date, dateTime, num, pct } from "@/lib/format";
import { LineChartX, SERIES, Series } from "@/components/charts";
import {
  Card, CategoryBadge, Empty, ErrorBox, FreshnessBadge, Loading, Notice, PageHead, SourceLink, Stat, StatusBadge,
} from "@/components/ui";

const TENOR_TICKS = [0, 1, 2, 5, 10, 15, 20, 30, 40];

export default function Overview() {
  const { data, error, loading, reload } = useApi<any>("v1/analytics/overview");
  return (
    <>
      <PageHead
        title="Market overview"
        desc="Indian Government securities: RBI primary-auction results and the BondCore model curve fitted to them. Observed values and model outputs are labelled separately throughout."
      />
      <ErrorBox error={error} onRetry={reload} />
      {loading && !data && <div className="grid g4">{[0, 1, 2, 3].map((i) => <Loading key={i} h={92} />)}</div>}
      {data && <Body d={data} />}
    </>
  );
}

function Body({ d }: { d: any }) {
  const u = d.universe;
  const c = d.curve;
  const series: Series[] = [];
  if (c) {
    series.push({ key: "now", name: `Zero curve ${date(c.curve_date)}`, color: SERIES[0],
      points: c.grid.tenors.map((t: number, i: number) => ({ x: t, y: c.grid.zero[i] })) });
    if (c.compare_to) series.push({ key: "prev", name: `Zero curve ${date(c.compare_to.curve_date)}`, color: SERIES[1], dashed: true,
      points: c.compare_to.grid.tenors.map((t: number, i: number) => ({ x: t, y: c.compare_to.grid.zero[i] })) });
  }
  return (
    <div className="stack">
      {d.alerts.length > 0 && (
        <div className="stack" style={{ gap: 8 }}>
          {d.alerts.map((a: any, i: number) => (
            <Notice key={i} kind={a.severity === "ERROR" ? "error" : a.severity === "WARNING" ? "warning" : "info"}>
              <strong>{a.source}</strong> — {a.message}
            </Notice>
          ))}
        </div>
      )}

      <div className="grid g4">
        <Stat label="Securities in universe" value={u.live_securities}
              foot={`${u.gsec} G-Secs · ${u.tbill} T-Bills${u.unsupported ? ` · ${u.unsupported} not priceable` : ""}`} />
        <Stat label="Market observations" value={u.observations.toLocaleString("en-IN")}
              foot={`${date(u.observation_range[0])} → ${date(u.observation_range[1])}`} />
        <Stat label="Latest model curve" value={c ? date(c.curve_date) : "—"}
              foot={c ? `${c.n_inputs} auction prices · fit RMSE ${num(c.rmse_bp, 1)} bp` : "No curve"} />
        <Stat label="10-year zero rate (model)" value={c ? pct(c.key.find((k: any) => k.tenor === 10)?.zero, 2) : "—"}
              foot={c?.key.find((k: any) => k.tenor === 10)?.change_bp != null
                ? `${bp(c.key.find((k: any) => k.tenor === 10).change_bp)} vs ${date(c.compare_to?.curve_date)}` : "Continuously compounded"} />
      </div>

      <div className="grid g-2-1">
        <Card title="Yield curve" sub={c ? <>BondCore NSS fit to RBI auction cut-off prices <CategoryBadge value={c.category} /></> : null}
              foot="Zero rates, continuously compounded. Model output from observed auction prices, not an official benchmark curve."
              actions={<Link className="btn" href="/curves">Curve analytics</Link>}>
          {c ? <LineChartX series={series} height={290} xName="Tenor (y)" yName="Zero rate" xTicks={TENOR_TICKS} xDomain={[0, 40]}
                           xFmt={(v) => `${v}y`} yFmt={(v) => pct(v, 2)} />
             : <Empty>No curve has been fitted yet.</Empty>}
        </Card>
        <Card title="Key tenors" sub={c?.compare_to ? `Change vs ${date(c.compare_to.curve_date)}` : undefined} flush
              foot="Changes between model curves also reflect which securities were auctioned in each 28-day input window, not only market moves.">
          {c ? (
            <table className="t">
              <thead><tr><th>Tenor</th><th className="right">Zero</th><th className="right">Par (s.a.)</th><th className="right">Change</th></tr></thead>
              <tbody>
                {c.key.map((k: any) => (
                  <tr key={k.tenor}>
                    <td>{k.tenor < 1 ? `${k.tenor * 12}M` : `${k.tenor}Y`}</td>
                    <td className="right num">{pct(k.zero, 3)}</td>
                    <td className="right num">{k.par != null ? pct(k.par, 3) : "—"}</td>
                    <td className="right num">{k.change_bp != null ? bp(k.change_bp) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <Empty>—</Empty>}
        </Card>
      </div>

      <div className="grid g-2-1">
        <Card title="Latest RBI auctions" sub="Primary-auction cut-offs as published by the Reserve Bank of India" flush
              actions={<Link className="btn" href="/market-data">Market data</Link>}>
          {d.latest_auctions.length === 0 ? <Empty>No auction results ingested.</Empty> : (
            <div className="table-wrap scroll-y">
              <table className="t">
                <thead>
                  <tr><th>Auction</th><th>Security</th><th className="right">Cut-off yield</th><th className="right">Cut-off price</th>
                    <th className="right">Bid-to-cover</th><th>Data</th><th>Source</th></tr>
                </thead>
                <tbody>
                  {d.latest_auctions.map((a: any, i: number) => (
                    <tr key={i}>
                      <td className="num">{date(a.date)}</td>
                      <td>{a.bond_id ? <Link href={`/bonds/${a.bond_id}`}>{a.instrument}</Link> : a.instrument}</td>
                      <td className="right num">{a.AUCTION_CUTOFF_YIELD != null ? pct(a.AUCTION_CUTOFF_YIELD, 4) : "—"}</td>
                      <td className="right num">{a.AUCTION_CUTOFF_PRICE != null ? num(a.AUCTION_CUTOFF_PRICE, 4) : "—"}</td>
                      <td className="right num">{a.bid_to_cover != null ? `${num(a.bid_to_cover, 2)}×` : "—"}</td>
                      <td><CategoryBadge value="HISTORICAL_OBSERVED" /></td>
                      <td><SourceLink url={a.source_url} label={a.source_identifier} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
        <Card title="Data sources" flush actions={<Link className="btn" href="/market-data">Details</Link>}>
          <table className="t">
            <thead><tr><th>Provider</th><th>Access</th><th>Status</th><th>Freshness</th></tr></thead>
            <tbody>
              {d.providers.map((p: any) => (
                <tr key={p.code}>
                  <td><strong>{p.code}</strong><div className="small muted">{p.latest_observation_date ? `latest ${date(p.latest_observation_date)}` : "no data"}</div></td>
                  <td className="small">{p.access_mode.replace(/_/g, " ").toLowerCase()}</td>
                  <td><StatusBadge status={p.health.status} /></td>
                  <td><FreshnessBadge value={p.freshness} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      </div>

      <Card title="Recent valuations" flush actions={<Link className="btn primary" href="/pricing">New valuation</Link>}>
        {d.recent_valuations.length === 0 ? <Empty>No valuations yet. Run one from the Pricing Workbench.</Empty> : (
          <table className="t">
            <thead><tr><th>When</th><th>Security</th><th>Method</th><th>Settlement</th><th className="right">Clean price</th>
              <th className="right">Yield</th><th>Input</th><th>Status</th><th>By</th></tr></thead>
            <tbody>
              {d.recent_valuations.map((v: any) => (
                <tr key={v.valuation_id}>
                  <td className="num small">{dateTime(v.requested_at)}</td>
                  <td>{v.security_code ?? "inline"}</td>
                  <td>{v.method}</td>
                  <td className="num">{date(v.settlement_date)}</td>
                  <td className="right num">{v.clean_price ? num(v.clean_price, 4) : "—"}</td>
                  <td className="right num">{v.model_yield ? pct(v.model_yield, 4) : "—"}</td>
                  <td><CategoryBadge value={v.input_category} /></td>
                  <td><StatusBadge status={v.status} /></td>
                  <td className="small muted">{v.requested_by}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
      <div className="small muted">Engine v{d.engine_version} · generated {dateTime(d.as_of)}</div>
    </div>
  );
}
