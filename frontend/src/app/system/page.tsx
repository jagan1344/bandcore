"use client";

import { useState } from "react";
import { qs, useApi } from "@/lib/api";
import { dateTime, num } from "@/lib/format";
import { Card, Empty, ErrorBox, FreshnessBadge, Loading, Notice, PageHead, Pager, StatusBadge } from "@/components/ui";

export default function SystemPage() {
  const { data, error, reload } = useApi<any>("v1/system/status");
  const health = useApi<any>("health/ready");
  return (
    <>
      <PageHead title="System & audit" desc="Engine and database state, calculation statistics, connector health and the audit trail of every write action."
                actions={<button className="btn" onClick={() => { reload(); health.reload(); }}>Refresh</button>} />
      <ErrorBox error={error} onRetry={reload} />
      {!data && !error && <Loading h={300} />}
      {data && (
        <div className="stack">
          <div className="grid g4">
            <div className="card stat"><div className="label">API / database</div><div className="value" style={{ fontSize: 18 }}>
              {health.data?.status === "ready" ? <StatusBadge status="UP" label="Ready" /> : <StatusBadge status="DOWN" label="Not ready" />}</div>
              <div className="foot">migration {data.database.revision}</div></div>
            <div className="card stat"><div className="label">Engine</div><div className="value" style={{ fontSize: 18 }}>v{data.engine_version}</div><div className="foot">environment: {data.environment}</div></div>
            <div className="card stat"><div className="label">Intraday feed</div><div className="value" style={{ fontSize: 18 }}><StatusBadge status={data.intraday.status} /></div>
              <div className="foot">no live prices are shown</div></div>
            <div className="card stat"><div className="label">Access</div><div className="value" style={{ fontSize: 18 }}>{data.auth.anonymous_read ? "Read open" : "Key required"}</div>
              <div className="foot">rate limit {data.auth.rate_limit_per_minute}/min per client</div></div>
          </div>
          <div className="grid g3">
            <Card title="Stored records" flush>
              <table className="t"><tbody>{Object.entries(data.counts).map(([k, v]) => (
                <tr key={k}><td>{k.replace(/_/g, " ")}</td><td className="right num">{(v as number).toLocaleString("en-IN")}</td></tr>))}</tbody></table>
            </Card>
            <Card title="Calculations" flush sub="Persisted valuations by outcome">
              {data.calculations.length === 0 ? <Empty>No valuations yet.</Empty> : (
                <table className="t"><thead><tr><th>Status</th><th className="right">Count</th><th className="right">Avg engine time</th></tr></thead>
                  <tbody>{data.calculations.map((c: any) => (
                    <tr key={c.status}><td><StatusBadge status={c.status} /></td><td className="right num">{c.count}</td><td className="right num">{c.avg_calc_ms != null ? `${num(c.avg_calc_ms, 2)} ms` : "—"}</td></tr>))}</tbody></table>)}
            </Card>
            <Card title="Data-quality checks" flush>
              <table className="t"><thead><tr><th>Severity</th><th>Outcome</th><th className="right">Count</th></tr></thead>
                <tbody>{data.data_quality.map((d: any, i: number) => (
                  <tr key={i}><td><StatusBadge status={d.severity} /></td><td>{d.passed ? "passed" : "did not pass"}</td><td className="right num">{d.count.toLocaleString("en-IN")}</td></tr>))}</tbody></table>
            </Card>
          </div>
          <Card title="Connectors" flush>
            <table className="t"><thead><tr><th>Provider</th><th>Access</th><th>Status</th><th>Checked</th><th>Last successful run</th><th>Freshness</th></tr></thead>
              <tbody>{data.providers.map((p: any) => (
                <tr key={p.code}><td><strong>{p.code}</strong> <span className="small muted">{p.name}</span></td><td className="small">{p.access_mode.replace(/_/g, " ").toLowerCase()}</td>
                  <td><StatusBadge status={p.health.status} /></td><td className="small">{dateTime(p.health.checked_at)}</td>
                  <td className="small">{dateTime(p.last_successful_retrieval)}</td><td><FreshnessBadge value={p.freshness} /></td></tr>))}</tbody></table>
          </Card>
          {data.auth.caller?.can_read_audit ? <Audit /> : (
            <Card title="Audit log">
              <Notice>The audit log needs the <span className="mono">read_audit</span> permission (admin role). This dashboard
                is signed in as <strong>{data.auth.caller?.name ?? "unknown"}</strong> with role <strong>{data.auth.caller?.role ?? "unknown"}</strong>,
                so the log is not requested. Use an admin key with <span className="mono">GET /api/v1/audit</span>.</Notice>
            </Card>
          )}
        </div>
      )}
    </>
  );
}

function Audit() {
  const [page, setPage] = useState(1);
  const [action, setAction] = useState("");
  const { data, error } = useApi<any>(`v1/audit${qs({ page, size: 50, action })}`);
  return (
    <Card title="Audit log" sub="Write actions: ingestion, imports, curve fits, scenario runs, bond and user changes. Valuations are stored in their own tables." flush>
      <div className="card-body row">
        <label className="f">Action<input placeholder="e.g. scenario.run" value={action} onChange={(e) => { setAction(e.target.value); setPage(1); }} /></label>
      </div>
      <ErrorBox error={error} />
      {data && (data.items.length === 0 ? <Empty>No audit events.</Empty> : (
        <>
          <div className="table-wrap"><table className="t">
            <thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Entity</th><th>Outcome</th><th>Details</th></tr></thead>
            <tbody>{data.items.map((a: any) => (
              <tr key={a.id}><td className="small num">{dateTime(a.ts)}</td><td>{a.actor}</td><td className="mono">{a.action}</td>
                <td className="small">{a.entity_type}{a.entity_id ? ` #${a.entity_id}` : ""}</td><td><StatusBadge status={(a.outcome ?? "OK").toUpperCase()} /></td>
                <td className="small mono" style={{ maxWidth: 420, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={JSON.stringify(a.details)}>{JSON.stringify(a.details)}</td></tr>))}</tbody>
          </table></div>
          <Pager page={page} size={50} total={data.total} onPage={setPage} />
        </>
      ))}
    </Card>
  );
}
