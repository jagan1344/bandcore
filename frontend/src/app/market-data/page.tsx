"use client";

import { FormEvent, Fragment, useState } from "react";
import { ApiError, api, post, qs, useApi } from "@/lib/api";
import { date, dateTime } from "@/lib/format";
import {
  Card, CategoryBadge, Empty, ErrorBox, FreshnessBadge, Loading, Notice, PageHead, Pager, SourceLink, StatusBadge, Tabs,
} from "@/components/ui";

type Tab = "sources" | "jobs" | "quality" | "observations" | "import";

export default function MarketData() {
  const [tab, setTab] = useState<Tab>("sources");
  return (
    <>
      <PageHead title="Market data centre"
                desc="Where every number comes from: data sources and their access terms, ingestion runs, data-quality checks and the stored observations with links to the original documents." />
      <Tabs value={tab} onChange={setTab} tabs={[{ id: "sources", label: "Sources" }, { id: "jobs", label: "Ingestion jobs" },
        { id: "quality", label: "Data quality" }, { id: "observations", label: "Observations" }, { id: "import", label: "Manual import" }]} />
      {tab === "sources" && <Sources />}
      {tab === "jobs" && <Jobs />}
      {tab === "quality" && <Quality />}
      {tab === "observations" && <Observations />}
      {tab === "import" && <Import />}
    </>
  );
}

function Sources() {
  const { data, error, reload } = useApi<any>("v1/market-data/providers");
  const fresh = useApi<any>("v1/market-data/freshness");
  const [msg, setMsg] = useState<any>(null);
  const [err, setErr] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const act = async (label: string, fn: () => Promise<any>) => {
    setBusy(label); setErr(null); setMsg(null);
    try { setMsg(await fn()); reload(); } catch (e) { setErr(e as ApiError); } finally { setBusy(null); }
  };
  return (
    <div className="stack">
      <Notice>{data?.intraday_note ?? "Checking providers…"}</Notice>
      <ErrorBox error={error || err} onRetry={reload} />
      {msg && <Notice>Done: <code>{JSON.stringify(msg.job ?? msg).slice(0, 300)}</code></Notice>}
      {!data && <Loading h={300} />}
      <div className="grid g2">
        {data?.providers.map((p: any) => (
          <Card key={p.code} title={<>{p.name} <span className="muted small">({p.code})</span></>}
                actions={<><StatusBadge status={p.access_mode} label={p.access_mode.replace(/_/g, " ").toLowerCase()} /><FreshnessBadge value={p.freshness} /></>}
                foot={p.terms_url ? <>Terms: <SourceLink url={p.terms_url} label="terms of use" /></> : undefined}>
            <dl className="kv">
              <dt>Connection</dt><dd><StatusBadge status={p.health.status} />{p.health.checked_at && <span className="small muted"> checked {dateTime(p.health.checked_at)}{p.health.latency_ms != null && ` · ${Math.round(p.health.latency_ms)} ms`}</span>}</dd>
              {p.health.message && <><dt>Message</dt><dd className="small">{p.health.message}</dd></>}
              <dt>Publishes</dt><dd className="small">{p.publication_frequency ?? "—"}</dd>
              <dt>Data categories</dt><dd>{(p.data_categories ?? []).map((c: string) => <span key={c} style={{ marginRight: 4 }}><CategoryBadge value={c} /></span>)}</dd>
              <dt>Latest data</dt><dd>{p.latest_observation_date ? date(p.latest_observation_date) : <span className="muted">none stored</span>}</dd>
              <dt>Last successful run</dt><dd>{p.last_successful_retrieval ? dateTime(p.last_successful_retrieval) : "—"}</dd>
              <dt>Observations</dt><dd>{p.observations.toLocaleString("en-IN")}</dd>
              <dt>Terms summary</dt><dd className="small">{p.terms_summary}</dd>
            </dl>
            {p.code === "RBI" && (
              <div className="row" style={{ marginTop: 12 }}>
                <button className="btn" disabled={!!busy} onClick={() => act("health", () => post("v1/market-data/providers/RBI/health-check", {}))}>
                  {busy === "health" ? "Checking…" : "Check connection"}</button>
                <button className="btn" disabled={!!busy} onClick={() => act("rss", () => post("v1/market-data/ingest/rbi", { mode: "rss" }))}>
                  {busy === "rss" ? "Fetching…" : "Fetch new releases (RSS)"}</button>
                <span className="small muted">Requires the admin role.</span>
              </div>
            )}
          </Card>
        ))}
      </div>
      {fresh.data && (
        <Card title="Freshness by source and category" flush>
          <table className="t">
            <thead><tr><th>Provider</th><th>Category</th><th>Latest</th><th className="right">Rows</th><th>Freshness</th></tr></thead>
            <tbody>{fresh.data.series.map((r: any, i: number) => (
              <tr key={i}><td>{r.provider}</td><td><CategoryBadge value={r.data_category} /></td><td className="num">{date(r.latest_observation_date ?? r.latest)}</td>
                <td className="right num">{(r.observations ?? r.count ?? 0).toLocaleString("en-IN")}</td><td><FreshnessBadge value={r.freshness} /></td></tr>))}</tbody>
          </table>
        </Card>
      )}
    </div>
  );
}

function Jobs() {
  const [page, setPage] = useState(1);
  const { data, error, reload } = useApi<any>(`v1/market-data/jobs?page=${page}&size=25`);
  return (
    <Card title="Ingestion jobs" flush actions={<button className="btn" onClick={reload}>Refresh</button>}>
      <ErrorBox error={error} />
      {!data ? <div className="card-body"><Loading h={200} /></div> : data.items.length === 0 ? <Empty>No ingestion jobs yet.</Empty> : (
        <>
          <div className="table-wrap"><table className="t">
            <thead><tr><th>#</th><th>Provider</th><th>Type</th><th>Status</th><th>Started</th><th className="right">Docs</th><th className="right">Parsed</th>
              <th className="right">Inserted</th><th className="right">Duplicates</th><th className="right">Rejected</th><th>By</th></tr></thead>
            <tbody>{data.items.map((j: any) => (
              <tr key={j.id}><td className="muted">{j.id}</td><td>{j.provider}</td><td className="small">{j.job_type}</td><td><StatusBadge status={j.status} /></td>
                <td className="num small">{dateTime(j.started_at)}</td><td className="right num">{j.documents ?? "—"}</td><td className="right num">{j.parsed ?? "—"}</td>
                <td className="right num">{j.inserted ?? "—"}</td><td className="right num">{j.duplicates ?? "—"}</td><td className="right num">{j.rejected ?? "—"}</td>
                <td className="small muted">{j.triggered_by}</td></tr>))}</tbody>
          </table></div>
          <Pager page={page} size={25} total={data.total} onPage={setPage} />
        </>
      )}
    </Card>
  );
}

function Quality() {
  const [passed, setPassed] = useState("false");
  const [severity, setSeverity] = useState("");
  const [page, setPage] = useState(1);
  const { data, error } = useApi<any>(`v1/market-data/quality${qs({ passed, severity, page, size: 50 })}`);
  return (
    <Card title="Data-quality results" sub="Checks run on every ingested value: presence, plausible range, settlement known, cross-check of published yield vs engine, jumps vs previous auction" flush>
      <div className="card-body row">
        <label className="f">Outcome<select value={passed} onChange={(e) => { setPassed(e.target.value); setPage(1); }}>
          <option value="false">Did not pass</option><option value="true">Passed</option><option value="">All</option></select></label>
        <label className="f">Severity<select value={severity} onChange={(e) => { setSeverity(e.target.value); setPage(1); }}>
          <option value="">All</option><option>ERROR</option><option>WARNING</option><option>INFO</option></select></label>
      </div>
      <ErrorBox error={error} />
      {!data ? <div className="card-body"><Loading h={200} /></div> : data.items.length === 0 ? <Empty>No results for this filter.</Empty> : (
        <>
          <div className="table-wrap"><table className="t">
            <thead><tr><th>Check</th><th>Severity</th><th>Result</th><th>Subject</th><th>Message</th><th>Job</th></tr></thead>
            <tbody>{data.items.map((r: any) => (
              <tr key={r.id}><td className="small mono">{r.check_name}</td><td><StatusBadge status={r.severity} /></td>
                <td>{r.passed ? <StatusBadge status="PASS" /> : <StatusBadge status={r.severity === "INFO" ? "INFO" : "FAIL"} label="Did not pass" />}</td>
                <td className="small">{r.subject}</td><td className="small">{r.message}</td><td className="muted small">{r.job_id}</td></tr>))}</tbody>
          </table></div>
          <Pager page={page} size={50} total={data.total} onPage={setPage} />
        </>
      )}
    </Card>
  );
}

const OBS_TYPES = ["AUCTION_CUTOFF_PRICE", "AUCTION_CUTOFF_YIELD", "AUCTION_WAP", "AUCTION_WAY", "AUCTION_NOTIFIED_AMOUNT",
  "AUCTION_COMP_BIDS_RECEIVED_AMOUNT", "AUCTION_COMP_BIDS_ACCEPTED_AMOUNT", "AUCTION_NONCOMP_BIDS_RECEIVED_AMOUNT", "AUCTION_NONCOMP_BIDS_ACCEPTED_AMOUNT"];

function Observations() {
  const [f, setF] = useState({ observation_type: "AUCTION_CUTOFF_YIELD", validation_status: "", date_from: "", date_to: "", data_category: "" });
  const [page, setPage] = useState(1);
  const { data, error } = useApi<any>(`v1/market-data/observations${qs({ ...f, page, size: 50 })}`);
  const set = (k: string, v: string) => { setF({ ...f, [k]: v }); setPage(1); };
  return (
    <Card title="Observations" flush sub="As stored, with the value exactly as published and the normalised value">
      <div className="card-body form-grid">
        <label className="f">Type<select value={f.observation_type} onChange={(e) => set("observation_type", e.target.value)}><option value="">All</option>
          {OBS_TYPES.map((t) => <option key={t} value={t}>{t.replace("AUCTION_", "").replace(/_/g, " ").toLowerCase()}</option>)}</select></label>
        <label className="f">Category<select value={f.data_category} onChange={(e) => set("data_category", e.target.value)}><option value="">All</option>
          {["HISTORICAL_OBSERVED", "BENCHMARK", "DAILY_CURVE", "SYNTHETIC"].map((t) => <option key={t}>{t}</option>)}</select></label>
        <label className="f">Validation<select value={f.validation_status} onChange={(e) => set("validation_status", e.target.value)}><option value="">All</option>
          {["VALID", "WARNING", "REJECTED"].map((t) => <option key={t}>{t}</option>)}</select></label>
        <label className="f">From<input type="date" value={f.date_from} onChange={(e) => set("date_from", e.target.value)} /></label>
        <label className="f">To<input type="date" value={f.date_to} onChange={(e) => set("date_to", e.target.value)} /></label>
      </div>
      <ErrorBox error={error} />
      {!data ? <div className="card-body"><Loading h={200} /></div> : data.items.length === 0 ? <Empty>No observations match.</Empty> : (
        <>
          <div className="table-wrap"><table className="t">
            <thead><tr><th>Date</th><th>Instrument</th><th>Type</th><th className="right">Normalised</th><th>As published</th><th>Category</th>
              <th>Validation</th><th>Retrieved</th><th>Source</th></tr></thead>
            <tbody>{data.items.map((o: any) => (
              <tr key={o.id}><td className="num">{date(o.observation_date)}</td><td>{o.instrument_ref}</td>
                <td className="small">{o.observation_type.replace("AUCTION_", "").replace(/_/g, " ").toLowerCase()}</td>
                <td className="right num">{o.normalized_value} <span className="muted small">{o.unit}</span></td><td className="small mono">{o.original_value}</td>
                <td><CategoryBadge value={o.data_category} /></td>
                <td title={(o.validation_messages ?? []).join("; ")}><StatusBadge status={o.validation_status} /></td>
                <td className="small muted">{dateTime(o.retrieved_at)}</td><td><SourceLink url={o.source_url} label={o.source_identifier} /></td></tr>))}</tbody>
          </table></div>
          <Pager page={page} size={50} total={data.total} onPage={setPage} />
        </>
      )}
    </Card>
  );
}

function Import() {
  const [layout, setLayout] = useState("nss_params");
  const [provider, setProvider] = useState("CCIL");
  const [category, setCategory] = useState("DAILY_CURVE");
  const [pctUnits, setPctUnits] = useState(true);
  const [comp, setComp] = useState("0");
  const [ref, setRef] = useState("");
  const [dateFormat, setDateFormat] = useState("auto");
  const [currency, setCurrency] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!file) return;
    const fd = new FormData();
    fd.set("file", file); fd.set("layout", layout); fd.set("provider_code", provider); fd.set("data_category", category);
    fd.set("rates_in_percent", String(pctUnits)); fd.set("compounding", comp); fd.set("source_reference", ref);
    fd.set("date_format", dateFormat);
    if (currency.trim()) fd.set("currency", currency.trim().toUpperCase());
    setBusy(true); setErr(null); setRes(null);
    try { setRes(await api("v1/market-data/import", { method: "POST", body: fd })); } catch (e2) { setErr(e2 as ApiError); } finally { setBusy(false); }
  };
  return (
    <div className="grid g-1-2">
      <Card title="Import a file" sub="CSV or XLSX, max 5 MB">
        <form className="stack" style={{ gap: 12 }} onSubmit={submit}>
          <label className="f">Layout<select value={layout} onChange={(e) => setLayout(e.target.value)}>
            <option value="nss_params">NSS parameters (CCIL ZCYC parameters page)</option>
            <option value="curve_points">Curve points (tenor, rate)</option>
            <option value="observations">Observations (date, instrument, type, value, unit)</option></select></label>
          <div className="form-grid" style={{ gridTemplateColumns: "1fr 1fr" }}>
            <label className="f">Provider<select value={provider} onChange={(e) => setProvider(e.target.value)}><option>CCIL</option><option>FBIL</option><option>MANUAL</option></select></label>
            <label className="f">Data category<select value={category} onChange={(e) => setCategory(e.target.value)}>
              <option value="DAILY_CURVE">Daily curve (official)</option><option value="BENCHMARK">Benchmark</option>
              <option value="HISTORICAL_OBSERVED">Historical observed</option><option value="SYNTHETIC">Synthetic / test</option></select></label>
            <label className="f">Rate compounding<select value={comp} onChange={(e) => setComp(e.target.value)}>
              <option value="0">Continuous</option><option value="1">Annual</option><option value="2">Semi-annual</option><option value="4">Quarterly</option><option value="12">Monthly</option></select></label>
            <label className="f">Date format<select value={dateFormat} onChange={(e) => setDateFormat(e.target.value)}>
              <option value="auto">Automatic (YYYY-MM-DD or DD-Mon-YYYY only)</option><option value="YYYY-MM-DD">YYYY-MM-DD</option>
              <option value="DD-MM-YYYY">DD-MM-YYYY</option><option value="DD/MM/YYYY">DD/MM/YYYY</option><option value="DD-Mon-YYYY">DD-Mon-YYYY</option></select></label>
            <label className="f">Currency of prices (optional)<input value={currency} onChange={(e) => setCurrency(e.target.value)} maxLength={3}
              placeholder="e.g. INR" pattern="[A-Za-z]{3}" /></label>
            <label className="f" style={{ flexDirection: "row", gap: 8, alignItems: "center" }}><input type="checkbox" checked={pctUnits} onChange={(e) => setPctUnits(e.target.checked)} />Rates in percent</label>
          </div>
          <label className="f">Source reference (where the file came from)<input value={ref} onChange={(e) => setRef(e.target.value)} required minLength={5}
            placeholder="e.g. CCIL ZCYC parameters page, downloaded 03-Dec-2026" /></label>
          <label className="f">File<input type="file" accept=".csv,.xlsx" onChange={(e) => setFile(e.target.files?.[0] ?? null)} required /></label>
          <button className="btn primary" disabled={busy || !file}>{busy ? "Importing…" : "Validate & import"}</button>
        </form>
      </Card>
      <div className="stack">
        <Notice>
          CCIL and FBIL terms do not permit automated collection, so their published curves are imported manually here by a user who has
          downloaded them. Each import is stored with the file&apos;s SHA-256, the declared source and the uploader, and rows that fail validation are reported, not stored.
          A row that conflicts with a stored value, or with another row of the same file, is not stored either; stored values are never overwritten.
          Numeric day-month dates (05-12-2026) need an explicit date format.
        </Notice>
        <ErrorBox error={err} />
        {res && <ImportResult res={res} />}
      </div>
    </div>
  );
}

type ImportIssue = { row: number | null; column: string | null; code: string; tier: string; severity: string; message: string };

function ImportResult({ res }: { res: any }) {
  const sm = res.job.parameters?.summary ?? {};
  const issues: ImportIssue[] = res.issues ?? [];
  const errors = issues.filter((i) => i.severity === "ERROR");
  const warnings = issues.filter((i) => i.severity === "WARNING");
  const rows: [string, number | undefined][] = [
    ["Data rows", sm.data_rows], ["Stored without warnings", sm.inserted_valid], ["Stored with warnings", sm.inserted_warning],
    ["Rejected", sm.rejected], ["Conflicts (not stored)", sm.conflict], ["Duplicates in the file", sm.duplicate_in_file],
    ["Already stored", sm.duplicate_stored],
  ];
  const list = (items: ImportIssue[]) => (
    <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>
      {items.slice(0, 20).map((i, k) => <li key={k} className="small">{i.row != null ? `row ${i.row}: ` : ""}{i.message} <span className="muted">({i.code})</span></li>)}
    </ul>
  );
  return (
    <Card title="Import result" actions={<StatusBadge status={res.job.status} />}>
      <dl className="kv">
        {rows.map(([k, v]) => <Fragment key={k}><dt>{k}</dt><dd>{v ?? "-"}</dd></Fragment>)}
        {sm.blank_lines > 0 && <><dt>Blank lines skipped</dt><dd>{sm.blank_lines}</dd></>}
        {res.curves.length > 0 && <><dt>Curves created</dt><dd>{res.curves.map((c: number) => `#${c}`).join(", ")}</dd></>}
      </dl>
      {errors.length > 0 && <div style={{ marginTop: 10 }}><Notice kind="warning"><strong>Not stored ({sm.issues?.error ?? errors.length} errors)</strong>{list(errors)}</Notice></div>}
      {warnings.length > 0 && <div style={{ marginTop: 10 }}><Notice><strong>Warnings ({sm.issues?.warning ?? warnings.length})</strong>{list(warnings)}</Notice></div>}
      {issues.length >= 200 && <p className="small muted">The first 200 issues are shown; every issue is recorded under Data quality for job #{res.job.id}.</p>}
    </Card>
  );
}
