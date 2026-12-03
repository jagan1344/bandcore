"use client";

import { useEffect, useMemo, useState } from "react";
import { api, useApi } from "@/lib/api";
import { bp, date, num, pct } from "@/lib/format";
import { BarsX, LineChartX, SERIES, ScatterX, Series } from "@/components/charts";
import { Card, CategoryBadge, Empty, ErrorBox, Loading, Notice, PageHead, StatusBadge, Tabs } from "@/components/ui";

const TENOR_TICKS = [0, 1, 2, 5, 10, 15, 20, 30, 40];
type View = "zero" | "par" | "df";

export default function Curves() {
  const list = useApi<any>("v1/curves?size=200");
  const [sel, setSel] = useState<number | null>(null);
  const [cmp, setCmp] = useState<number[]>([]);
  const [tab, setTab] = useState<"curve" | "fit" | "accuracy">("curve");
  useEffect(() => {
    if (list.data && sel === null && list.data.items.length) {
      const firstNonSynthetic = list.data.items.find((c: any) => c.data_category !== "SYNTHETIC") ?? list.data.items[0];
      setSel(firstNonSynthetic.id);
    }
  }, [list.data, sel]);
  const detail = useApi<any>(sel ? `v1/curves/${sel}` : null);

  return (
    <>
      <PageHead title="Yield curve analytics"
                desc="BondCore fits a Nelson–Siegel–Svensson zero curve to RBI auction cut-off prices from a trailing 28-day window. Imported official curves (CCIL/FBIL) appear with their own category." />
      <ErrorBox error={list.error} onRetry={list.reload} />
      {list.data && (
        <Card>
          <div className="form-grid">
            <label className="f">Curve
              <select value={sel ?? ""} onChange={(e) => setSel(Number(e.target.value))}>
                {list.data.items.map((c: any) => (
                  <option key={c.id} value={c.id}>{c.curve_date} · {c.provider} · {c.data_category}{c.fit_rmse_bp != null ? ` · RMSE ${c.fit_rmse_bp.toFixed(1)}bp` : ""}</option>
                ))}
              </select>
            </label>
            <label className="f">Compare with (up to 3)
              <select value="" onChange={(e) => { const v = Number(e.target.value); if (v && !cmp.includes(v) && cmp.length < 3) setCmp([...cmp, v]); }}>
                <option value="">Add a curve…</option>
                {list.data.items.filter((c: any) => c.id !== sel).map((c: any) => <option key={c.id} value={c.id}>{c.curve_date} · {c.provider} · {c.data_category}</option>)}
              </select>
            </label>
            <div className="row" style={{ gridColumn: "span 2" }}>
              {cmp.map((id) => {
                const c = list.data.items.find((x: any) => x.id === id);
                return <button key={id} className="btn" onClick={() => setCmp(cmp.filter((x) => x !== id))} title="Remove">{c?.curve_date} ✕</button>;
              })}
            </div>
          </div>
        </Card>
      )}
      <div style={{ height: 16 }} />
      <Tabs value={tab} onChange={setTab} tabs={[{ id: "curve", label: "Curve" }, { id: "fit", label: "Fit inputs & residuals" }, { id: "accuracy", label: "Model accuracy (out-of-sample)" }]} />
      {tab === "curve" && (detail.data ? <CurveView c={detail.data} cmp={cmp} /> : <Loading h={360} />)}
      {tab === "fit" && (detail.data ? <FitView c={detail.data} /> : <Loading h={360} />)}
      {tab === "accuracy" && <Accuracy />}
    </>
  );
}

function CurveView({ c, cmp }: { c: any; cmp: number[] }) {
  const [view, setView] = useState<View>("zero");
  const [others, setOthers] = useState<any[]>([]);
  const [tenor, setTenor] = useState("10");
  const [interp, setInterp] = useState<any>(null);
  useEffect(() => {
    if (!cmp.length) { setOthers([]); return; }
    api<any>(`v1/curves/compare?ids=${cmp.join(",")}`).then((d) => setOthers(d.curves)).catch(() => setOthers([]));
  }, [cmp]);
  useEffect(() => {
    const t = Number(tenor);
    if (!(t > 0 && t <= 50)) { setInterp(null); return; }
    api<any>(`v1/curves/${c.id}/interpolate?tenor=${t}`).then(setInterp).catch(() => setInterp(null));
  }, [tenor, c.id]);
  const key = view === "zero" ? "zero" : view === "par" ? "par" : "df";
  const mk = (curve: any, i: number, dashed = false): Series => ({
    key: String(curve.id), name: `${date(curve.curve_date)} · ${curve.provider}`, color: SERIES[i], dashed,
    points: curve.grid.tenors.map((t: number, j: number) => ({ x: t, y: curve.grid[key][j] })).filter((p: any) => p.y !== null),
  });
  const series = [mk(c, 0), ...others.map((o, i) => mk(o, i + 1, true))];
  const yFmt = view === "df" ? (v: number) => v.toFixed(3) : (v: number) => pct(v, 2);
  return (
    <div className="grid g-2-1">
      <Card title={`Curve of ${date(c.curve_date)}`} sub={<>{c.method} <CategoryBadge value={c.data_category} /></>}
            actions={<div className="seg">{(["zero", "par", "df"] as View[]).map((v) => <button key={v} className={view === v ? "on" : ""} onClick={() => setView(v)}>{v === "zero" ? "Zero" : v === "par" ? "Par" : "Discount"}</button>)}</div>}
            foot={c.compounding_note}>
        <LineChartX series={series} height={340} xName="Tenor (y)" yName={view === "df" ? "Discount factor" : view === "zero" ? "Zero rate" : "Par yield"}
                    xTicks={TENOR_TICKS} xDomain={[0, 40]} xFmt={(v) => `${v}y`} yFmt={yFmt} />
      </Card>
      <div className="stack">
        <Card title="Curve metadata">
          <dl className="kv">
            <dt>Provider</dt><dd>{c.provider}</dd>
            <dt>Category</dt><dd><CategoryBadge value={c.data_category} /></dd>
            <dt>Validation</dt><dd><StatusBadge status={c.validation_status} /></dd>
            {c.fit_rmse_bp != null && <><dt>Fit RMSE</dt><dd>{num(c.fit_rmse_bp, 2)} bp (yield)</dd></>}
            {c.n_inputs != null && <><dt>Inputs</dt><dd>{c.n_inputs} securities</dd></>}
            {c.inputs_window[0] && <><dt>Input window</dt><dd>{date(c.inputs_window[0])} → {date(c.inputs_window[1])}</dd></>}
            <dt>Source</dt><dd className="small">{c.source_ref}</dd>
          </dl>
          {c.validation_messages?.length > 0 && <div style={{ marginTop: 10 }}><Notice kind="warning">{c.validation_messages.join("; ")}</Notice></div>}
        </Card>
        <Card title="Interpolate">
          <label className="f">Tenor (years)<input value={tenor} onChange={(e) => setTenor(e.target.value)} inputMode="decimal" /></label>
          {interp && (
            <dl className="kv" style={{ marginTop: 10 }}>
              <dt>Zero (cont.)</dt><dd>{pct(interp.zero_rate_cc, 4)}</dd>
              <dt>Zero (s.a.)</dt><dd>{pct(interp.zero_rate_sa, 4)}</dd>
              <dt>Discount factor</dt><dd>{interp.discount_factor.toFixed(8)}</dd>
              <dt>Par yield (s.a.)</dt><dd>{interp.par_yield_sa != null ? pct(interp.par_yield_sa, 4) : "—"}</dd>
              <dt>Extrapolated</dt><dd>{interp.extrapolated ? <StatusBadge status="WARNING" label="Yes — outside input maturities" /> : "No"}</dd>
            </dl>
          )}
        </Card>
        {c.params && c.curve_type === "NSS" && (
          <Card title="NSS parameters">
            <dl className="kv mono">
              {["beta0", "beta1", "beta2", "beta3", "tau1", "tau2"].map((k) => <span key={k} style={{ display: "contents" }}><dt>{k}</dt><dd>{Number(c.params[k]).toFixed(6)}</dd></span>)}
            </dl>
          </Card>
        )}
      </div>
    </div>
  );
}

function FitView({ c }: { c: any }) {
  const rows = c.inputs ?? [];
  if (!rows.length) return <Empty>This curve has no stored fit inputs (imported curve).</Empty>;
  const yrs = (r: any) => (new Date(r.maturity).getTime() - new Date(r.settlement).getTime()) / (365 * 864e5);
  const fitted: Series[] = [
    { key: "obs", name: "Observed auction yield (RBI)", color: SERIES[0], line: false, points: rows.map((r: any) => ({ x: yrs(r), y: r.observed_yield, label: r.label })) },
    { key: "mod", name: "Curve-implied yield (model)", color: SERIES[1], line: false, points: rows.map((r: any) => ({ x: yrs(r), y: r.model_yield, label: r.label })) },
  ];
  const resid: Series[] = [{ key: "e", name: "Residual (model − observed)", color: SERIES[6], points: rows.map((r: any) => ({ x: yrs(r), y: r.error_bp, label: r.label })) }];
  return (
    <div className="stack">
      <div className="grid g2">
        <Card title="Observed vs fitted yields" sub="Each auction in the input window, by residual maturity">
          <ScatterX series={fitted} xName="Maturity (y)" yName="Yield" xFmt={(v) => `${v.toFixed(1)}y`} yFmt={(v) => pct(v, 2)} />
        </Card>
        <Card title="Fit residuals" sub="Yield error in basis points (in-sample)">
          <ScatterX series={resid} xName="Maturity (y)" yName="Residual" xFmt={(v) => `${v.toFixed(1)}y`} yFmt={(v) => `${v.toFixed(1)} bp`} refY={0} />
        </Card>
      </div>
      <Card title="Inputs" flush>
        <div className="table-wrap scroll-y">
          <table className="t">
            <thead><tr><th>Security</th><th>Settlement</th><th>Maturity</th><th className="right">Observed clean</th><th className="right">Model clean</th>
              <th className="right">Observed yield</th><th className="right">Model yield</th><th className="right">Error</th></tr></thead>
            <tbody>
              {rows.map((r: any, i: number) => (
                <tr key={i}><td>{r.label}</td><td className="num">{date(r.settlement)}</td><td className="num">{date(r.maturity)}</td>
                  <td className="right num">{num(r.observed_clean, 4)}</td><td className="right num">{num(r.model_clean, 4)}</td>
                  <td className="right num">{pct(r.observed_yield, 4)}</td><td className="right num">{pct(r.model_yield, 4)}</td><td className="right num">{bp(r.error_bp, 2)}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}

const STAT_COLS: [string, string][] = [["n", "n"], ["mean", "Mean"], ["mae", "MAE"], ["rmse", "RMSE"], ["median_abs", "Median |e|"], ["p95_abs", "P95 |e|"], ["max_abs", "Max |e|"]];

function StatsTable({ groups, unit, dp }: { groups: [string, any][]; unit: string; dp: number }) {
  return (
    <table className="t">
      <thead><tr><th>Group</th>{STAT_COLS.map(([, l]) => <th key={l} className="right">{l}</th>)}</tr></thead>
      <tbody>
        {groups.map(([g, s]) => (
          <tr key={g}><td>{g}</td>{STAT_COLS.map(([k]) => <td key={k} className="right num">{k === "n" ? s?.n ?? 0 : s?.[k] != null ? `${num(s[k], dp)}${unit}` : "—"}</td>)}</tr>
        ))}
      </tbody>
    </table>
  );
}

function Accuracy() {
  const oos = useApi<any>("v1/analytics/validation/out-of-sample");
  const conv = useApi<any>("v1/analytics/validation/convention");
  const hist = useMemo(() => {
    const h = oos.data?.histogram_bp;
    if (!h) return [];
    return h.counts.map((n: number, i: number) => ({ label: `${h.edges[i]}…${h.edges[i + 1]}`, value: n }));
  }, [oos.data]);
  const typeName = (t: string) => (t === "FIXED" ? "G-Secs" : t === "TBILL" ? "T-Bills" : t);
  return (
    <div className="stack">
      <Notice>
        Two separate checks. <strong>Convention reproduction</strong> recomputes RBI&apos;s published cut-off yield from its published cut-off price with
        BondCore&apos;s day-count and compounding (tests the engine). <strong>Out-of-sample</strong> prices each auction with a curve fitted only on earlier
        auctions (tests the curve model). Both use observed RBI data only.
      </Notice>
      <ErrorBox error={conv.error || oos.error} />
      <Card title="Convention reproduction — engine vs RBI published yields" sub={conv.data ? `${conv.data.overall.n} auctions` : undefined} flush>
        {conv.data ? <StatsTable unit=" bp" dp={4} groups={[["All", conv.data.overall], ...Object.entries(conv.data.by_type).map(([k, v]) => [typeName(k), v] as [string, any])]} /> : <Loading h={100} />}
      </Card>
      {oos.loading && !oos.data && <Card title="Out-of-sample backtest"><div className="muted small" style={{ marginBottom: 8 }}>Running walk-forward fits (computed once, then cached)…</div><Loading h={200} /></Card>}
      {oos.data && (
        <>
          <div className="grid g4">
            <div className="card stat"><div className="label">Predictions</div><div className="value">{oos.data.overall.yield_bp.n}</div><div className="foot">{oos.data.skipped.length} dates skipped (too few prior inputs)</div></div>
            <div className="card stat"><div className="label">Yield RMSE</div><div className="value">{num(oos.data.overall.yield_bp.rmse, 1)} bp</div><div className="foot">MAE {num(oos.data.overall.yield_bp.mae, 1)} bp</div></div>
            <div className="card stat"><div className="label">Price RMSE</div><div className="value">{num(oos.data.overall.price.rmse, 3)}</div><div className="foot">per 100 face · MAPE {num(oos.data.overall.pct.mae, 3)}%</div></div>
            <div className="card stat"><div className="label">Worst yield error</div><div className="value">{num(oos.data.overall.yield_bp.max_abs, 0)} bp</div><div className="foot">P95 {num(oos.data.overall.yield_bp.p95_abs, 1)} bp</div></div>
          </div>
          <div className="grid g2">
            <Card title="Yield error by type" flush foot={oos.data.description}>
              <StatsTable unit=" bp" dp={2} groups={Object.entries(oos.data.by_type).map(([k, v]: any) => [typeName(k), v.yield_bp])} />
            </Card>
            <Card title="Distribution of yield errors" sub="Count of predictions by error band (bp); tails clipped at ±100 bp">
              <BarsX data={hist} name="Predictions" xName="Error band (bp)" height={230} />
            </Card>
          </div>
          <Card title="Yield error by residual maturity" flush>
            <StatsTable unit=" bp" dp={2} groups={["0-1y", "1-5y", "5-10y", "10-20y", "20y+"].filter((b) => oos.data.by_bucket[b]).map((b) => [b, oos.data.by_bucket[b].yield_bp])} />
          </Card>
        </>
      )}
    </div>
  );
}
