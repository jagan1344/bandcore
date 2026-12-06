"use client";

import { ReactNode, useState } from "react";
import { ApiError } from "@/lib/api";

export function PageHead({ title, desc, actions }: { title: string; desc?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {desc && <p>{desc}</p>}
      </div>
      {actions && <div className="row">{actions}</div>}
    </div>
  );
}

export function Card({ title, sub, actions, children, foot, flush, className }: {
  title?: ReactNode; sub?: ReactNode; actions?: ReactNode; children?: ReactNode; foot?: ReactNode; flush?: boolean; className?: string;
}) {
  return (
    <section className={`card ${className ?? ""}`}>
      {(title || actions) && (
        <div className="card-head">
          <div>
            {title && <h2>{title}</h2>}
            {sub && <div className="sub">{sub}</div>}
          </div>
          {actions && <div className="row">{actions}</div>}
        </div>
      )}
      <div className={`card-body ${flush ? "flush" : ""}`}>{children}</div>
      {foot && <div className="card-foot">{foot}</div>}
    </section>
  );
}

export function Stat({ label, value, foot }: { label: string; value: ReactNode; foot?: ReactNode }) {
  return (
    <div className="card stat">
      <div className="label">{label}</div>
      <div className="value">{value}</div>
      {foot && <div className="foot">{foot}</div>}
    </div>
  );
}

const CATEGORY: Record<string, { cls: string; label: string; title: string }> = {
  HISTORICAL_OBSERVED: { cls: "b-observed", label: "Observed", title: "Historical observed market data (published by the source)" },
  BENCHMARK: { cls: "b-benchmark", label: "Benchmark", title: "Official benchmark published by an administrator" },
  DAILY_CURVE: { cls: "b-benchmark", label: "Daily curve", title: "Officially published daily curve" },
  INTRADAY: { cls: "b-observed", label: "Intraday", title: "Intraday market data from an authorised provider" },
  MODEL_DERIVED: { cls: "b-model", label: "Model", title: "Computed by BondCore from observed inputs; not a market observation" },
  SYNTHETIC: { cls: "b-synthetic", label: "Synthetic", title: "Hypothetical / user-supplied value; not market data" },
  USER_INPUT: { cls: "b-neutral", label: "User input", title: "Value supplied by the user" },
  OBSERVED: { cls: "b-observed", label: "Observed", title: "Estimated from observed data" },
};

export function CategoryBadge({ value }: { value?: string | null }) {
  if (!value) return null;
  const c = CATEGORY[value] ?? { cls: "b-neutral", label: value, title: value };
  return <span className={`badge ${c.cls}`} title={c.title}>{c.label}</span>;
}

const FRESH: Record<string, { cls: string; ico: string; title: string }> = {
  LIVE: { cls: "b-good", ico: "●", title: "Real-time data from an authorised feed" },
  DELAYED: { cls: "b-warning", ico: "◔", title: "Delayed intraday data" },
  CURRENT: { cls: "b-good", ico: "✓", title: "Latest scheduled publication is within the expected cadence" },
  HISTORICAL: { cls: "b-neutral", ico: "◷", title: "Historical data" },
  STALE: { cls: "b-serious", ico: "!", title: "Older than the source's expected publication cadence" },
  SIMULATED: { cls: "b-synthetic", ico: "~", title: "Simulated / synthetic" },
  UNAVAILABLE: { cls: "b-neutral", ico: "–", title: "No data available" },
};

export function FreshnessBadge({ value }: { value?: string | null }) {
  const v = value ?? "UNAVAILABLE";
  const f = FRESH[v] ?? FRESH.UNAVAILABLE;
  return <span className={`badge ${f.cls}`} title={f.title}><span className="ico" aria-hidden>{f.ico}</span>{v}</span>;
}

const STATUS: Record<string, { cls: string; ico: string }> = {
  UP: { cls: "b-good", ico: "✓" }, OK: { cls: "b-good", ico: "✓" }, VALID: { cls: "b-good", ico: "✓" },
  SUCCEEDED: { cls: "b-good", ico: "✓" }, AUTOMATED: { cls: "b-good", ico: "✓" }, PASS: { cls: "b-good", ico: "✓" },
  DEGRADED: { cls: "b-warning", ico: "!" }, WARNING: { cls: "b-warning", ico: "!" }, PARTIAL: { cls: "b-warning", ico: "!" },
  OK_STALE_INPUT: { cls: "b-warning", ico: "!" }, MANUAL: { cls: "b-neutral", ico: "↥" }, MANUAL_IMPORT: { cls: "b-neutral", ico: "↥" },
  DOWN: { cls: "b-critical", ico: "✕" }, ERROR: { cls: "b-critical", ico: "✕" }, FAILED: { cls: "b-critical", ico: "✕" },
  REJECTED: { cls: "b-critical", ico: "✕" }, FAIL: { cls: "b-critical", ico: "✕" },
  UNCONFIGURED: { cls: "b-neutral", ico: "–" }, UNKNOWN: { cls: "b-neutral", ico: "?" }, RUNNING: { cls: "b-neutral", ico: "…" },
  INFO: { cls: "b-neutral", ico: "i" }, CONFIGURED_NOT_VERIFIED: { cls: "b-warning", ico: "?" },
  VERIFIED: { cls: "b-good", ico: "✓" }, CANDIDATE: { cls: "b-warning", ico: "?" }, CONFLICT: { cls: "b-serious", ico: "!" },
  SUPERSEDED: { cls: "b-neutral", ico: "↷" }, UNVERIFIED: { cls: "b-neutral", ico: "–" }, NEEDS_REVIEW: { cls: "b-warning", ico: "!" },
  COMPOSITE: { cls: "b-serious", ico: "!" }, OPEN: { cls: "b-warning", ico: "!" }, RESOLVED: { cls: "b-good", ico: "✓" },
  DISMISSED: { cls: "b-neutral", ico: "–" },
};

export function StatusBadge({ status, label }: { status: string; label?: string }) {
  const s = STATUS[status] ?? { cls: "b-neutral", ico: "•" };
  return <span className={`badge ${s.cls}`}><span className="ico" aria-hidden>{s.ico}</span>{label ?? status.replace(/_/g, " ")}</span>;
}

export function Notice({ kind = "info", children }: { kind?: "info" | "warning" | "error" | "synthetic"; children: ReactNode }) {
  const ico = { info: "i", warning: "!", error: "✕", synthetic: "~" }[kind];
  return <div className={`notice ${kind}`} role={kind === "error" ? "alert" : undefined}><span className="ico" aria-hidden>{ico}</span><div>{children}</div></div>;
}

export function ErrorBox({ error, onRetry }: { error: ApiError | Error | null; onRetry?: () => void }) {
  if (!error) return null;
  const e = error as ApiError;
  const forbidden = e.status === 403;
  return (
    <Notice kind={forbidden ? "warning" : "error"}>
      <div><strong>{forbidden ? "Not permitted" : "Request failed"}</strong> — {e.message}</div>
      {forbidden && <div className="small muted">The dashboard calls the API with its own server-side key; this action needs a role with more permissions (see SECURITY.md).</div>}
      {e.code && <div className="small muted">code <code>{e.code}</code>{e.requestId ? <> · request <code>{e.requestId}</code></> : null}</div>}
      {onRetry && <button className="btn" style={{ marginTop: 6 }} onClick={onRetry}>Retry</button>}
    </Notice>
  );
}

export function Loading({ h = 120 }: { h?: number }) {
  return <div className="skeleton" style={{ height: h }} aria-label="Loading" />;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function Pager({ page, size, total, onPage }: { page: number; size: number; total: number; onPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / size));
  return (
    <div className="pager">
      <span>{total.toLocaleString("en-IN")} rows · page {page} of {pages}</span>
      <button className="btn" disabled={page <= 1} onClick={() => onPage(page - 1)}>Previous</button>
      <button className="btn" disabled={page >= pages} onClick={() => onPage(page + 1)}>Next</button>
    </div>
  );
}

export function Tabs<T extends string>({ tabs, value, onChange }: { tabs: { id: T; label: string }[]; value: T; onChange: (t: T) => void }) {
  return (
    <div className="tabs" role="tablist">
      {tabs.map((t) => (
        <button key={t.id} role="tab" aria-selected={value === t.id} className={value === t.id ? "on" : ""} onClick={() => onChange(t.id)}>
          {t.label}
        </button>
      ))}
    </div>
  );
}

export function Seg<T extends string>({ options, value, onChange }: { options: { id: T; label: string }[]; value: T; onChange: (v: T) => void }) {
  return (
    <div className="seg">
      {options.map((o) => (
        <button key={o.id} type="button" className={value === o.id ? "on" : ""} aria-pressed={value === o.id} onClick={() => onChange(o.id)}>{o.label}</button>
      ))}
    </div>
  );
}

export function SourceLink({ url, label }: { url?: string | null; label?: string | null }) {
  if (!url) return <span className="muted">—</span>;
  if (!url.startsWith("http")) return <span className="muted small">{label ?? url}</span>;
  return <a href={url} target="_blank" rel="noopener noreferrer" title={url}>{label ?? "source"} ↗</a>;
}

export function RawJson({ data, label = "Raw response" }: { data: unknown; label?: string }) {
  const [open, setOpen] = useState(false);
  return (
    <details className="raw" open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary>{label}</summary>
      {open && <pre className="json">{JSON.stringify(data, null, 2)}</pre>}
    </details>
  );
}
