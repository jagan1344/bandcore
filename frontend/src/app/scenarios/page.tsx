"use client";

import { FormEvent, useState } from "react";
import { ApiError, post, useApi } from "@/lib/api";
import { date, num, pct, today } from "@/lib/format";
import { BarsX, LineChartX, SERIES, ScatterX } from "@/components/charts";
import { BondLite, BondPicker } from "@/components/BondPicker";
import { Card, CategoryBadge, ErrorBox, Loading, Notice, PageHead, Seg, StatusBadge, Tabs } from "@/components/ui";

type Shock = { kind: "PARALLEL" | "STEEPENER" | "FLATTENER" | "BUTTERFLY"; size_bp: number; pivot_years: number };

export default function Scenarios() {
  const [tab, setTab] = useState<"rates" | "elasticity">("rates");
  return (
    <>
      <PageHead title="Scenario lab"
                desc="Hypothetical what-if analysis. All shocked inputs here are synthetic by construction and are labelled as such; nothing on this page is a market observation." />
      <Tabs value={tab} onChange={setTab} tabs={[{ id: "rates", label: "Rate shocks" }, { id: "elasticity", label: "Price elasticity of demand" }]} />
      {tab === "rates" ? <RateShocks /> : <Elasticity />}
    </>
  );
}

function RateShocks() {
  const [bond, setBond] = useState<BondLite | null>(null);
  const [settle, setSettle] = useState(today());
  const [basis, setBasis] = useState<"curve" | "yield">("curve");
  const [baseY, setBaseY] = useState("7.00");
  const [useStd, setUseStd] = useState(true);
  const [shocks, setShocks] = useState<Shock[]>([{ kind: "PARALLEL", size_bp: 50, pivot_years: 5 }, { kind: "STEEPENER", size_bp: 25, pivot_years: 5 }]);
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!bond) { setErr(new ApiError(0, "invalid", "Choose a security")); return; }
    setBusy(true); setErr(null); setRes(null);
    try {
      setRes(await post("v1/risk/scenarios", { bond_id: bond.id, settlement_date: settle, basis, base_yield_pct: basis === "yield" ? baseY : null,
        shocks: useStd ? null : shocks }));
    } catch (e2) { setErr(e2 as ApiError); } finally { setBusy(false); }
  };
  return (
    <div className="grid g-1-2">
      <Card title="Scenario setup">
        <form className="stack" style={{ gap: 12 }} onSubmit={submit}>
          <label className="f">Security<BondPicker value={bond} onChange={setBond} /></label>
          <div className="form-grid" style={{ gridTemplateColumns: "1fr 1fr" }}>
            <label className="f">Settlement<input type="date" value={settle} onChange={(e) => setSettle(e.target.value)} /></label>
            {basis === "yield" && <label className="f">Base yield (%)<input value={baseY} onChange={(e) => setBaseY(e.target.value)} /></label>}
          </div>
          <div><div className="small muted" style={{ marginBottom: 4 }}>Base</div>
            <Seg value={basis} onChange={setBasis} options={[{ id: "curve", label: "Model curve" }, { id: "yield", label: "Flat yield" }]} /></div>
          <div><div className="small muted" style={{ marginBottom: 4 }}>Shocks</div>
            <Seg value={useStd ? "std" : "custom"} onChange={(v) => setUseStd(v === "std")} options={[{ id: "std", label: "Standard set" }, { id: "custom", label: "Custom" }]} /></div>
          {!useStd && (
            <div className="stack" style={{ gap: 8 }}>
              {shocks.map((s, i) => (
                <div className="row" key={i}>
                  <select value={s.kind} onChange={(e) => setShocks(shocks.map((x, j) => (j === i ? { ...x, kind: e.target.value as Shock["kind"] } : x)))}>
                    {["PARALLEL", "STEEPENER", "FLATTENER", "BUTTERFLY"].map((k) => <option key={k}>{k}</option>)}</select>
                  <input style={{ width: 80 }} value={s.size_bp} aria-label="Size (bp)" onChange={(e) => setShocks(shocks.map((x, j) => (j === i ? { ...x, size_bp: Number(e.target.value) } : x)))} /> bp
                  <input style={{ width: 64 }} value={s.pivot_years} aria-label="Pivot (years)" onChange={(e) => setShocks(shocks.map((x, j) => (j === i ? { ...x, pivot_years: Number(e.target.value) } : x)))} /> y pivot
                  <button type="button" className="btn" onClick={() => setShocks(shocks.filter((_, j) => j !== i))} aria-label="Remove shock">✕</button>
                </div>
              ))}
              <button type="button" className="btn" onClick={() => setShocks([...shocks, { kind: "PARALLEL", size_bp: -50, pivot_years: 5 }])}>Add shock</button>
            </div>
          )}
          <button className="btn primary" disabled={busy}>{busy ? "Running…" : "Run scenarios"}</button>
          <div className="small muted">Steepener/flattener shocks rotate the curve linearly around the pivot tenor; butterfly moves the wings against the belly.</div>
        </form>
      </Card>
      <div className="stack">
        <ErrorBox error={err} />
        {!res && !err && <Notice>Pick a security to see how its price responds to parallel and non-parallel curve moves.</Notice>}
        {res && (
          <>
            <Notice kind="synthetic">{res.label}</Notice>
            <div className="small muted">{res.security_code} · settlement {date(res.settlement_date)} · base: {res.base.basis === "curve"
              ? <>curve #{res.base.curve_id} of {date(res.base.curve_date)} <CategoryBadge value={res.base.curve_category} /></> : `flat yield ${res.base.base_yield_pct}%`}</div>
            <Card title="Price change by scenario" sub="Full revaluation, % of base dirty price">
              <BarsX signed name="Price change" xName="Scenario" yFmt={(v) => `${v.toFixed(2)}%`}
                     data={res.outcomes.map((o: any) => ({ label: o.name, value: o.pct_change * 100 }))} />
            </Card>
            <Card title="Results" flush>
              <table className="t">
                <thead><tr><th>Scenario</th><th className="right">Shock at maturity</th><th className="right">Base dirty</th><th className="right">Shocked dirty</th>
                  <th className="right">P&amp;L / 100</th><th className="right">Change</th><th className="right">Duration+convexity est.</th><th className="right">Shocked yield</th></tr></thead>
                <tbody>{res.outcomes.map((o: any) => (
                  <tr key={o.name}><td>{o.name}</td><td className="right num">{num(o.shock_bp_at_maturity, 1)} bp</td><td className="right num">{num(o.base_dirty, 4)}</td>
                    <td className="right num">{num(o.shocked_dirty, 4)}</td><td className="right num">{num(o.pnl_per_100, 4)}</td><td className="right num">{pct(o.pct_change, 3)}</td>
                    <td className="right num">{pct(o.approx_duration_convexity, 3)}</td><td className="right num">{pct(o.shocked_yield, 3)}</td></tr>))}</tbody>
              </table>
            </Card>
          </>
        )}
      </div>
    </div>
  );
}

function Elasticity() {
  const { data, error, loading } = useApi<any>("v1/analytics/elasticity");
  const [seg, setSeg] = useState<"GSEC" | "TBILL" | "ALL">("GSEC");
  const [p, setP] = useState({ reference_price: 100, reference_quantity: 3, elasticity: -2, price_min: 98, price_max: 102 });
  const [curve, setCurve] = useState<any>(null);
  const [err, setErr] = useState<ApiError | null>(null);
  const runCurve = async (e: FormEvent) => {
    e.preventDefault(); setErr(null);
    try { setCurve(await post("v1/analytics/elasticity/scenario", { ...p, steps: 21 })); } catch (e2) { setErr(e2 as ApiError); }
  };
  const est = data?.estimates?.[seg];
  return (
    <div className="stack">
      {data && <Notice><strong>Definition.</strong> {data.definition} {data.not_duration}</Notice>}
      <ErrorBox error={error} />
      {loading && !data && <Loading h={300} />}
      {data && (
        <div className="grid g-1-2">
          <Card title="Estimate from RBI auctions" actions={<Seg value={seg} onChange={setSeg} options={[{ id: "GSEC", label: "G-Secs" }, { id: "TBILL", label: "T-Bills" }, { id: "ALL", label: "All" }]} />}>
            {est ? (
              <>
                <dl className="kv">
                  <dt>Elasticity E</dt><dd><strong>{num(est.elasticity, 2)}</strong></dd>
                  <dt>Std. error (HC1)</dt><dd>{num(est.std_error, 2)}</dd>
                  <dt>95% interval</dt><dd>[{num(est.ci95[0], 2)}, {num(est.ci95[1], 2)}]</dd>
                  <dt>R²</dt><dd>{num(est.r_squared, 3)}</dd>
                  <dt>Observations</dt><dd>{est.n}</dd>
                  <dt>Data</dt><dd><CategoryBadge value={est.data_category} /></dd>
                  <dt>Reliability</dt><dd>{est.reliable ? <StatusBadge status="OK" label="Sample size adequate (n ≥ 30, observed data)" /> : <StatusBadge status="WARNING" label="Not reliable" />}</dd>
                  <dt>Method</dt><dd className="small">{est.method}</dd>
                </dl>
                <div style={{ marginTop: 12 }}><Notice kind="warning"><strong>Read with care</strong>
                  <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>{est.warnings.map((w: string, i: number) => <li key={i} className="small">{w}</li>)}</ul></Notice></div>
              </>
            ) : <div className="muted">No estimate for this segment.</div>}
          </Card>
          <Card title="Demand vs relative price" sub="Each dot is one auction: ln(bid-to-cover) against ln(cut-off price ÷ out-of-sample model price)">
            {est && <ScatterX xName="ln(P rel.)" yName="ln(bid-to-cover)" xFmt={(v) => v.toFixed(3)} yFmt={(v) => v.toFixed(2)}
                              series={[{ key: "p", name: "Auctions", color: SERIES[0], points: est.points.map((q: any) => ({ x: q.ln_price_rel, y: q.ln_bid_to_cover, label: q.label })) }]} />}
          </Card>
        </div>
      )}
      <div className="grid g-1-2">
        <Card title="What-if demand curve" sub="Constant-elasticity model with your parameters">
          <form className="form-grid" style={{ gridTemplateColumns: "1fr 1fr" }} onSubmit={runCurve}>
            {([["reference_price", "Reference price"], ["reference_quantity", "Reference quantity (bid-to-cover)"], ["elasticity", "Elasticity E"],
              ["price_min", "Price from"], ["price_max", "Price to"]] as [keyof typeof p, string][]).map(([k, l]) => (
              <label className="f" key={k}>{l}<input value={p[k]} onChange={(e) => setP({ ...p, [k]: Number(e.target.value) })} inputMode="decimal" /></label>
            ))}
            <button className="btn primary" style={{ alignSelf: "end" }}>Plot</button>
          </form>
          <ErrorBox error={err} />
        </Card>
        <Card title="Demand curve" sub={curve ? <>{curve.model} <CategoryBadge value={curve.data_category} /></> : "Synthetic illustration"}>
          {curve ? (
            <>
              <Notice kind="synthetic">{curve.label}</Notice>
              <LineChartX xName="Price" yName="Quantity" xFmt={(v) => v.toFixed(2)} yFmt={(v) => v.toFixed(3)} height={240}
                          series={[{ key: "q", name: "Quantity demanded", color: SERIES[6], points: curve.rows.map((r: any) => ({ x: r.price, y: r.quantity })) }]} />
            </>
          ) : <div className="muted small">Set parameters and plot.</div>}
        </Card>
      </div>
    </div>
  );
}
