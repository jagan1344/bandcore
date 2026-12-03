"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { ApiError, post } from "@/lib/api";
import { crore, date, num, pct, today } from "@/lib/format";
import { BarsX, SERIES, ScatterX } from "@/components/charts";
import { Card, CategoryBadge, ErrorBox, Loading, Notice, PageHead, Stat } from "@/components/ui";

const BUCKETS = ["0-1y", "1-5y", "5-10y", "10-20y", "20y+"];
const bucket = (y: number) => (y <= 1 ? "0-1y" : y <= 5 ? "1-5y" : y <= 10 ? "5-10y" : y <= 20 ? "10-20y" : "20y+");

export default function Risk() {
  const [settle, setSettle] = useState(today());
  const [data, setData] = useState<any>(null);
  const [err, setErr] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const run = async (s: string) => {
    setBusy(true); setErr(null);
    try { setData(await post("v1/risk/portfolio", { settlement_date: s })); } catch (e) { setErr(e as ApiError); } finally { setBusy(false); }
  };
  useEffect(() => { run(settle); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  const lines = data?.lines ?? [];
  const years = (l: any) => (new Date(l.maturity_date).getTime() - new Date(data.settlement_date).getTime()) / (365 * 864e5);
  const byBucket = useMemo(() => {
    const m = Object.fromEntries(BUCKETS.map((b) => [b, 0]));
    for (const l of lines) m[bucket(years(l))] += l.position_dv01;
    return BUCKETS.map((b) => ({ label: b, value: m[b] }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);

  return (
    <>
      <PageHead title="Risk analytics"
                desc="Curve-based revaluation of a portfolio: market value, duration, convexity and DV01 using the latest BondCore model curve. Without user holdings, an illustrative equal-face portfolio of every priceable security is used and labelled as such."
                actions={<>
                  <label className="f" style={{ flexDirection: "row", alignItems: "center" }}>Settlement <input type="date" value={settle} onChange={(e) => setSettle(e.target.value)} /></label>
                  <button className="btn primary" onClick={() => run(settle)} disabled={busy}>{busy ? "Revaluing…" : "Revalue"}</button>
                </>} />
      <ErrorBox error={err} />
      {!data && busy && <Loading h={300} />}
      {data && (
        <div className="stack">
          {data.hypothetical_portfolio && <Notice kind="synthetic"><strong>Illustrative portfolio.</strong> {data.label}. Positions are hypothetical; prices come from the model curve.</Notice>}
          <div className="grid g4">
            <Stat label="Market value (dirty)" value={crore(data.totals.market_value)} foot={`${data.totals.positions} positions`} />
            <Stat label="Portfolio DV01" value={`₹${num(data.totals.dv01, 0)}`} foot="value change for a 1 bp parallel fall in rates" />
            <Stat label="Modified duration" value={num(data.totals.modified_duration, 3)} foot="market-value weighted" />
            <Stat label="Convexity" value={num(data.totals.convexity, 2)} foot="market-value weighted" />
          </div>
          <div className="small muted">Curve #{data.curve.id} of {date(data.curve.date)} <CategoryBadge value={data.curve.category} /> · fit RMSE {num(data.curve.rmse_bp, 1)} bp · settlement {date(data.settlement_date)}</div>
          <div className="grid g2">
            <Card title="DV01 by residual maturity" sub="Sum of position DV01 (₹ per bp) in each bucket">
              <BarsX data={byBucket} name="DV01 (₹/bp)" xName="Bucket" yFmt={(v) => `₹${Math.round(v).toLocaleString("en-IN")}`} />
            </Card>
            <Card title="Duration vs maturity" sub="Modified duration of each security (model curve)">
              <ScatterX xName="Residual maturity (y)" yName="Modified duration" xFmt={(v) => `${v.toFixed(0)}y`} yFmt={(v) => v.toFixed(2)}
                        series={[
                          { key: "g", name: "G-Secs", color: SERIES[0], points: lines.filter((l: any) => l.bond_type !== "TBILL").map((l: any) => ({ x: years(l), y: l.modified_duration, label: l.security_code })) },
                          { key: "t", name: "T-Bills", color: SERIES[1], points: lines.filter((l: any) => l.bond_type === "TBILL").map((l: any) => ({ x: years(l), y: l.modified_duration, label: l.security_code })) },
                        ]} />
            </Card>
          </div>
          {data.errors.length > 0 && <Notice kind="warning">{data.errors.length} securities could not be valued: {data.errors.map((e: any) => `${e.security_code} (${e.error})`).join("; ")}</Notice>}
          <Card title="Positions" flush>
            <div className="table-wrap scroll-y">
              <table className="t">
                <thead><tr><th>Security</th><th>Maturity</th><th className="right">Face</th><th className="right">Clean</th><th className="right">Model yield</th>
                  <th className="right">Mod. dur.</th><th className="right">Convexity</th><th className="right">Market value</th><th className="right">DV01 (₹/bp)</th></tr></thead>
                <tbody>{lines.map((l: any) => (
                  <tr key={l.bond_id}><td><Link href={`/bonds/${l.bond_id}`}>{l.security_code}</Link></td><td className="num">{date(l.maturity_date)}</td>
                    <td className="right num">{crore(l.face_amount)}</td><td className="right num">{num(l.clean_price, 4)}</td><td className="right num">{pct(l.model_yield_pct / 100, 3)}</td>
                    <td className="right num">{num(l.modified_duration, 3)}</td><td className="right num">{num(l.convexity, 2)}</td>
                    <td className="right num">{crore(l.market_value)}</td><td className="right num">{num(l.position_dv01, 0)}</td></tr>))}</tbody>
              </table>
            </div>
          </Card>
        </div>
      )}
    </>
  );
}
