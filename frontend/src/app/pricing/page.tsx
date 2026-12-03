"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { FormEvent, Suspense, useState } from "react";
import { ApiError, post } from "@/lib/api";
import { date, num, pct, today } from "@/lib/format";
import { BarsX } from "@/components/charts";
import { BondLite, BondPicker } from "@/components/BondPicker";
import { Card, CategoryBadge, ErrorBox, Notice, PageHead, RawJson, Seg, SourceLink, Stat, StatusBadge } from "@/components/ui";

type Method = "yield" | "price" | "market" | "curve";

export default function PricingPage() {
  return <Suspense><Workbench /></Suspense>;
}

function Workbench() {
  const params = useSearchParams();
  const initialId = params.get("bond") ? Number(params.get("bond")) : undefined;
  const [mode, setMode] = useState<"stored" | "inline">("stored");
  const [bond, setBond] = useState<BondLite | null>(null);
  const [method, setMethod] = useState<Method>("yield");
  const [settlement, setSettlement] = useState(today());
  const [value, setValue] = useState("7.00");
  const [synthetic, setSynthetic] = useState(false);
  const [inline, setInline] = useState({ bond_type: "FIXED", coupon_pct: "7.10", issue_date: "", maturity_date: "2034-04-08", day_count: "30E/360", frequency: "2" });
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);

  const useLatestObservation = () => {
    const l = bond?.latest;
    if (!l) return;
    if (l.settlement_date) setSettlement(l.settlement_date);
    if (method === "yield" && l.yield) setValue((Number(l.yield) * 100).toFixed(4));
    if (method === "price" && l.price) setValue(Number(l.price).toFixed(4));
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true); setErr(null); setRes(null);
    const body: any = { settlement_date: settlement, method, synthetic };
    if (mode === "stored") {
      if (!bond) { setErr(new ApiError(0, "invalid", "Choose a security")); setBusy(false); return; }
      body.bond_id = bond.id;
    } else {
      body.bond = { bond_type: inline.bond_type, coupon_pct: inline.bond_type === "TBILL" ? "0" : inline.coupon_pct, maturity_date: inline.maturity_date,
        issue_date: inline.issue_date || null, day_count: inline.day_count, frequency: Number(inline.frequency) };
      if (method === "market") { setErr(new ApiError(0, "invalid", "Market method needs a stored security with observations")); setBusy(false); return; }
    }
    if (method === "yield" || method === "price") body.value = value;
    try { setRes(await post("v1/pricing/value", body)); } catch (e2) { setErr(e2 as ApiError); } finally { setBusy(false); }
  };

  return (
    <>
      <PageHead title="Pricing workbench"
                desc="Price from a yield, solve yield from a price, value off the latest observed RBI auction price, or discount on the BondCore curve. Every result shows where its input came from." />
      <div className="grid g-1-2">
        <Card title="Inputs">
          <form onSubmit={submit} className="stack" style={{ gap: 12 }}>
            <Seg value={mode} onChange={setMode} options={[{ id: "stored", label: "Stored security" }, { id: "inline", label: "Custom term sheet" }]} />
            {mode === "stored" ? (
              <label className="f">Security<BondPicker value={bond} onChange={setBond} initialId={initialId} /></label>
            ) : (
              <div className="form-grid" style={{ gridTemplateColumns: "1fr 1fr" }}>
                <label className="f">Type<select value={inline.bond_type} onChange={(e) => setInline({ ...inline, bond_type: e.target.value })}>
                  <option value="FIXED">Fixed coupon</option><option value="ZERO">Zero coupon</option><option value="TBILL">T-Bill</option></select></label>
                <label className="f">Coupon % p.a.<input value={inline.coupon_pct} disabled={inline.bond_type !== "FIXED"} onChange={(e) => setInline({ ...inline, coupon_pct: e.target.value })} inputMode="decimal" /></label>
                <label className="f">Issue date (optional)<input type="date" value={inline.issue_date} onChange={(e) => setInline({ ...inline, issue_date: e.target.value })} /></label>
                <label className="f">Maturity<input type="date" value={inline.maturity_date} onChange={(e) => setInline({ ...inline, maturity_date: e.target.value })} required /></label>
                <label className="f">Day count<select value={inline.day_count} onChange={(e) => setInline({ ...inline, day_count: e.target.value })} disabled={inline.bond_type === "TBILL"}>
                  {["30E/360", "30/360", "ACT/365F", "ACT/360", "ACT/ACT-ISDA", "ACT/ACT-ICMA"].map((d) => <option key={d}>{d}</option>)}</select></label>
                <label className="f">Coupons / year<select value={inline.frequency} onChange={(e) => setInline({ ...inline, frequency: e.target.value })} disabled={inline.bond_type !== "FIXED"}>
                  {["1", "2", "4", "12"].map((d) => <option key={d}>{d}</option>)}</select></label>
              </div>
            )}
            <label className="f">Method
              <select value={method} onChange={(e) => setMethod(e.target.value as Method)}>
                <option value="yield">Price from yield</option>
                <option value="price">Yield from clean price</option>
                <option value="market" disabled={mode === "inline"}>Latest observed auction price (RBI)</option>
                <option value="curve">Discount on BondCore model curve</option>
              </select>
            </label>
            <div className="form-grid" style={{ gridTemplateColumns: "1fr 1fr" }}>
              <label className="f">Settlement date<input type="date" value={settlement} onChange={(e) => setSettlement(e.target.value)} required /></label>
              {(method === "yield" || method === "price") && (
                <label className="f">{method === "yield" ? "Yield (% p.a.)" : "Clean price (per 100)"}
                  <input value={value} onChange={(e) => setValue(e.target.value)} inputMode="decimal" required /></label>
              )}
            </div>
            {mode === "stored" && bond?.latest && (method === "yield" || method === "price") && (
              <button type="button" className="btn" onClick={useLatestObservation}>
                Use last RBI auction ({date(bond.latest.observation_date)}) as input
              </button>
            )}
            {(method === "yield" || method === "price") && (
              <label className="row small"><input type="checkbox" checked={synthetic} onChange={(e) => setSynthetic(e.target.checked)} />
                Mark this input as hypothetical (synthetic)</label>
            )}
            <button className="btn primary" disabled={busy} type="submit">{busy ? "Calculating…" : "Calculate"}</button>
            <div className="small muted">Conventions are taken from the term sheet: Indian G-Secs use 30E/360 with semi-annual compounding; T-Bills use the money-market yield on ACT/365.</div>
          </form>
        </Card>
        <div className="stack">
          <ErrorBox error={err} />
          {!res && !err && <Notice>Choose a security and method, then calculate. Results are stored with full input provenance and appear on the Overview.</Notice>}
          {res && <Result r={res} />}
        </div>
      </div>
    </>
  );
}

function Result({ r }: { r: any }) {
  const inp = r.input ?? {};
  const krd = r.risk?.key_rate_dv01 ? Object.entries(r.risk.key_rate_dv01).map(([k, v]) => ({ label: `${k}y`, value: (v as number) * 1 })) : null;
  return (
    <>
      {r.status === "OK_STALE_INPUT" && <Notice kind="warning"><strong>Stale input.</strong> The market input is older than 10 days before settlement: {inp.note}</Notice>}
      {r.synthetic_inputs && <Notice kind="synthetic">Calculated from a hypothetical input; not a market valuation.</Notice>}
      <div className="grid g4">
        <Stat label="Clean price" value={num(r.clean_price, 4)} foot="per 100 face" />
        <Stat label="Dirty price" value={num(r.dirty_price, 4)} foot={`accrued ${num(r.accrued_interest, 6)}`} />
        <Stat label={r.yield_convention === "MONEY_MARKET" ? "Yield (money-market)" : "Yield to maturity"} value={pct(r.ytm, 4)}
              foot={r.compounding ? `compounded ${r.compounding}× p.a.` : "simple, ACT/365"} />
        <Stat label="DV01" value={num(r.risk.dv01, 6)} foot="price change per 1 bp, per 100" />
      </div>
      <div className="grid g2">
        <Card title="Risk">
          <dl className="kv">
            <dt>Macaulay duration</dt><dd>{num(r.risk.macaulay_duration, 6)} y</dd>
            <dt>Modified duration</dt><dd>{num(r.risk.modified_duration, 6)}</dd>
            <dt>Convexity</dt><dd>{num(r.risk.convexity, 6)}</dd>
            {r.risk.effective_duration != null && <><dt>Effective duration (curve)</dt><dd>{num(r.risk.effective_duration, 6)}</dd></>}
            {r.risk.curve_dv01 != null && <><dt>Curve DV01 (parallel)</dt><dd>{num(r.risk.curve_dv01, 6)}</dd></>}
            <dt>Previous / next coupon</dt><dd>{date(r.previous_coupon)} / {date(r.next_coupon)}</dd>
            <dt>Accrued days</dt><dd>{r.accrual_days}</dd>
            <dt>Days to maturity</dt><dd>{r.days_to_maturity}</dd>
            {r.solver && <><dt>Solver</dt><dd className="small">{r.solver.method}, {r.solver.iterations} iterations, residual {Number(r.solver.residual).toExponential(1)}</dd></>}
          </dl>
        </Card>
        <Card title="Input provenance">
          <dl className="kv">
            <dt>Input</dt><dd>{inp.source ? <CategoryBadge value={inp.source} /> : r.input?.curve ? <CategoryBadge value={r.input.curve.category} /> : <CategoryBadge value={r.synthetic_inputs ? "SYNTHETIC" : "USER_INPUT"} />}</dd>
            {inp.note && <><dt>Detail</dt><dd className="small">{inp.note}</dd></>}
            {inp.observation && <><dt>Observation</dt><dd className="small">{date(inp.observation.date)} · value {inp.observation.value} · <SourceLink url={inp.observation.source_url} label={inp.observation.source_identifier} /></dd></>}
            {inp.curve && <><dt>Curve</dt><dd className="small">#{inp.curve.id} of {date(inp.curve.date)} {inp.curve.rmse_bp != null && `· fit RMSE ${num(inp.curve.rmse_bp, 1)} bp`}</dd></>}
            <dt>Status</dt><dd><StatusBadge status={r.status} /></dd>
            {r.valuation_id && <><dt>Valuation id</dt><dd>#{r.valuation_id}</dd></>}
            <dt>Engine</dt><dd className="small">v{r.engine_version ?? "—"} {r.calc_ms != null && `· ${num(r.calc_ms, 2)} ms`}</dd>
          </dl>
          {r.observed_comparison && (
            <div style={{ marginTop: 12 }}>
              <Notice>
                Observed RBI cut-off for the same settlement: <strong>{num(r.observed_comparison.observed_clean, 4)}</strong>.
                Model − observed: <strong>{num(r.observed_comparison.model_minus_observed, 4)}</strong>
                {r.observed_comparison.z_spread_bp != null && <> · Z-spread {num(r.observed_comparison.z_spread_bp, 1)} bp</>}
                {" "}(<SourceLink url={r.observed_comparison.source_url} label={r.observed_comparison.source_identifier} />)
              </Notice>
            </div>
          )}
        </Card>
      </div>
      {krd && krd.length > 0 && (
        <Card title="Key-rate DV01" sub="Price change per 100 face for a 1 bp bump at each key tenor (triangular bumps; sums to the parallel curve DV01)">
          <BarsX data={krd} name="KRD" xName="Key tenor" yFmt={(v) => v.toFixed(4)} height={220} />
        </Card>
      )}
      <Card title="Cash flows" flush sub={`${r.cashflows.length} remaining flows`}>
        <div className="table-wrap scroll-y" style={{ maxHeight: 360 }}>
          <table className="t">
            <thead><tr><th>Payment</th><th className="right">Coupon</th><th className="right">Principal</th><th className="right">Time (y)</th>
              <th className="right">Discount factor</th><th className="right">PV</th></tr></thead>
            <tbody>
              {r.cashflows.map((f: any, i: number) => (
                <tr key={i}><td className="num">{date(f.payment_date)}</td><td className="right num">{num(f.coupon, 6)}</td><td className="right num">{num(f.principal, 2)}</td>
                  <td className="right num">{num(f.yield_time, 6)}</td><td className="right num">{num(f.discount_factor, 8)}</td><td className="right num">{num(f.present_value, 6)}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
      {r.bond_id && <div className="small"><Link href={`/bonds/${r.bond_id}`}>Open security →</Link></div>}
      <RawJson data={r} />
    </>
  );
}
