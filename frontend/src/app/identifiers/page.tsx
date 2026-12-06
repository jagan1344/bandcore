"use client";

import Link from "next/link";
import { ReactNode, useMemo, useState } from "react";
import { ApiError, post, useApi } from "@/lib/api";
import { date, dateTime } from "@/lib/format";
import { Card, Empty, ErrorBox, Loading, Notice, PageHead, SourceLink, StatusBadge, Tabs } from "@/components/ui";

type Cmp = { source: any; bond: any; equal: boolean };
type Claim = {
  id: number; value: string; normalized_value: string; status: string; match_method: string; confidence: string;
  bond: { id: number; security_code: string; isin: string | null; identity_status: string; issue_date: string | null; maturity_date: string } | null;
  source: { document_id: number | null; url: string | null; title: string | null; sha256: string | null; as_of: string | null;
            locator: string | null; attributes: Record<string, any> };
  comparison: Record<string, Cmp>;
  verified_at: string | null; verified_by: string | null; verification_note: string | null; superseded_by_id: number | null;
};
type Me = { name: string; role: string; permissions: string[] };
type TabId = "candidates" | "conflicts" | "verified" | "closed" | "reviews";

const MIN_NOTE = 5;
const FIELDS: [string, string][] = [["name", "Name"], ["coupon", "Coupon"], ["maturity_date", "Maturity"], ["issue_date", "Issue date"]];

function allEqual(c: Claim) {
  const vals = Object.values(c.comparison ?? {});
  return vals.length > 0 && vals.every((v) => v.equal);
}

function Problems({ error }: { error: ApiError | null }) {
  if (!error) return null;
  const probs = (error.details as any)?.problems as Record<string, string[]> | undefined;
  return (
    <Notice kind="error">
      <div>{error.message}</div>
      {probs && Object.keys(probs).length > 0 && (
        <ul className="small" style={{ margin: "6px 0 0", paddingLeft: 18 }}>
          {Object.entries(probs).map(([id, list]) => <li key={id}>Claim {id}: {list.join("; ")}</li>)}
        </ul>
      )}
    </Notice>
  );
}

export default function IdentifierReview() {
  const me = useApi<Me>("v1/auth/me");
  const claims = useApi<{ items: Claim[]; total: number }>("v1/identifiers/claims?scheme=ISIN");
  const reviews = useApi<{ items: any[]; total: number }>("v1/identifiers/reviews?state=OPEN");
  const [tab, setTab] = useState<TabId>("candidates");
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [note, setNote] = useState("");
  const [fillIssue, setFillIssue] = useState(true);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<ApiError | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [deferring, setDeferring] = useState<number | null>(null);
  const [deferNote, setDeferNote] = useState("");

  const canAct = !!me.data?.permissions?.includes("verify_identifier");
  const items = claims.data?.items ?? [];
  const by = useMemo(() => ({
    candidates: items.filter((c) => c.status === "CANDIDATE"),
    conflicts: items.filter((c) => c.status === "CONFLICT"),
    verified: items.filter((c) => c.status === "VERIFIED"),
    closed: items.filter((c) => c.status === "REJECTED" || c.status === "SUPERSEDED"),
  }), [items]);
  const selectable = by.candidates.filter((c) => c.confidence === "HIGH" && allEqual(c) && !!c.bond && !c.bond.isin
                                                && c.bond.identity_status !== "COMPOSITE");
  // two documents can carry the same ISIN for the same bond: one claim per bond is verified, the newest
  const newestPerBond = useMemo(() => {
    const best = new Map<number, Claim>();
    for (const c of selectable) {
      const cur = best.get(c.bond!.id);
      if (!cur || (c.source.as_of ?? "") > (cur.source.as_of ?? "") || ((c.source.as_of ?? "") === (cur.source.as_of ?? "") && c.id > cur.id))
        best.set(c.bond!.id, c);
    }
    return [...best.values()];
  }, [selectable]);
  const chosen = by.candidates.filter((c) => selected.has(c.id));

  function reloadAll() {
    claims.reload();
    reviews.reload();
  }

  function toggle(c: Claim) {
    setConfirming(false);
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(c.id)) n.delete(c.id);
      else {
        // only one claim per bond in a request
        for (const o of by.candidates) if (o.id !== c.id && o.bond?.id === c.bond?.id) n.delete(o.id);
        n.add(c.id);
      }
      return n;
    });
  }

  async function run(fn: () => Promise<string>) {
    setBusy(true);
    setErr(null);
    setDone(null);
    try {
      setDone(await fn());
      reloadAll();
    } catch (e) {
      setErr(e instanceof ApiError ? e : new ApiError(0, "error", String(e)));
    } finally {
      setBusy(false);
    }
  }

  const verify = () => run(async () => {
    const r = await post<{ verified: any[] }>("v1/identifiers/claims/verify",
      { claim_ids: chosen.map((c) => c.id), note: note.trim(), fill_issue_date: fillIssue });
    setSelected(new Set());
    setConfirming(false);
    setNote("");
    const filled = r.verified.filter((v) => v.issue_date_filled).length;
    return `Verified ${r.verified.length} ISIN${r.verified.length === 1 ? "" : "s"}` + (filled ? `; issue date filled from the source for ${filled}.` : ".");
  });

  const reject = (id: number, why: string) => run(async () => {
    await post(`v1/identifiers/claims/${id}/reject`, { note: why.trim() });
    setSelected((s) => { const n = new Set(s); n.delete(id); return n; });
    return `Claim ${id} rejected.`;
  });

  const defer = (id: number) => run(async () => {
    await post(`v1/identifiers/reviews/${id}/defer`, { note: deferNote.trim() });
    setDeferring(null);
    setDeferNote("");
    return `Review ${id} deferred.`;
  });

  return (
    <>
      <PageHead title="Identifier review"
                desc="ISIN claims imported from official sources. An ISIN reaches a bond only after a person verifies the claim here or with the CLI." />
      <div className="stack">
        <ErrorBox error={claims.error} onRetry={claims.reload} />
        {me.data && !canAct && (
          <Notice>You are signed in as {me.data.name} ({me.data.role}). Reading is open to every role; verifying, rejecting and
            deferring need the verify_identifier permission, which only admins have.</Notice>
        )}
        <Problems error={err} />
        {done && <Notice>{done}</Notice>}

        <Tabs value={tab} onChange={setTab} tabs={[
          { id: "candidates", label: `Candidates (${by.candidates.length})` },
          { id: "conflicts", label: `Conflicts (${by.conflicts.length})` },
          { id: "verified", label: `Verified (${by.verified.length})` },
          { id: "closed", label: `Rejected and superseded (${by.closed.length})` },
          { id: "reviews", label: `Open reviews (${reviews.data?.total ?? 0})` },
        ]} />

        {!claims.data && claims.loading && <Loading h={240} />}

        {claims.data && tab === "candidates" && (
          <Card title="Candidate ISINs"
                sub="Each row compares the source's row with the stored bond. Only HIGH-confidence rows where every field matches can be selected, one per bond; select all takes the newest source for each bond."
                flush>
            {by.candidates.length === 0 ? <Empty>No candidate claims are waiting.</Empty> : (
              <div className="table-wrap scroll-y">
                <table className="t" aria-label="Candidate claims">
                  <thead><tr>
                    {canAct && <th><input type="checkbox" aria-label="Select all selectable claims"
                                          checked={newestPerBond.length > 0 && newestPerBond.every((c) => selected.has(c.id))}
                                          onChange={(e) => { setConfirming(false); setSelected(e.target.checked ? new Set(newestPerBond.map((c) => c.id)) : new Set()); }} /></th>}
                    <th>Bond</th><th>ISIN</th>{FIELDS.map(([k, l]) => <th key={k}>{l} (source / bond)</th>)}
                    <th>Confidence</th><th>Source</th>{canAct && <th></th>}
                  </tr></thead>
                  <tbody>
                    {by.candidates.map((c) => {
                      const ok = selectable.includes(c);
                      return (
                        <tr key={c.id} data-claim={c.id}>
                          {canAct && <td><input type="checkbox" aria-label={`Select claim ${c.id}`} disabled={!ok}
                                                checked={selected.has(c.id)} onChange={() => toggle(c)} /></td>}
                          <td>{c.bond ? <Link href={`/bonds/${c.bond.id}`}>{c.bond.security_code}</Link> : <span className="muted">none</span>}</td>
                          <td className="mono">{c.normalized_value}
                            {c.bond?.isin && <div className="small muted">{c.bond.isin === c.normalized_value
                              ? "already verified from another source" : `bond has ${c.bond.isin}`}</div>}</td>
                          {FIELDS.map(([k]) => <CmpCell key={k} c={c.comparison[k]} />)}
                          <td>{c.confidence} <span className="muted small">{c.match_method.replace(/_/g, " ").toLowerCase()}</span></td>
                          <td className="small"><SourceLink url={c.source.url} label={`RBI list as on ${date(c.source.as_of)}`} />
                            {c.source.locator && <div className="muted">{c.source.locator}</div>}</td>
                          {canAct && <td><RejectControl id={c.id} busy={busy} onReject={reject} /></td>}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        )}

        {claims.data && tab === "candidates" && canAct && by.candidates.length > 0 && (
          <Card title="Verify selected claims"
                sub="All selected claims are verified together or none are. Each verification sets the bond's ISIN, marks it VERIFIED and is written to the audit log with your note.">
            <div className="stack">
              <label className="f">Review note (required, at least {MIN_NOTE} characters)
                <textarea aria-label="Review note" rows={3} value={note} onChange={(e) => { setNote(e.target.value); setConfirming(false); }}
                          placeholder="What you checked, for example: compared each row with the RBI list as on 30 Nov 2026" />
              </label>
              <label className="small" style={{ display: "flex", gap: 6, alignItems: "center" }}>
                <input type="checkbox" checked={fillIssue} onChange={(e) => { setFillIssue(e.target.checked); setConfirming(false); }} />
                Fill a missing issue date from the source (an existing issue date is never changed)
              </label>
              {!confirming ? (
                <div>
                  <button type="button" className="btn primary" disabled={busy || chosen.length === 0 || note.trim().length < MIN_NOTE}
                          onClick={() => setConfirming(true)}>Review {chosen.length} selected</button>
                </div>
              ) : (
                <Notice kind="warning">
                  <div>You are about to verify {chosen.length} ISIN{chosen.length === 1 ? "" : "s"} as {me.data?.name}:</div>
                  <ul className="small mono" style={{ margin: "6px 0", paddingLeft: 18 }}>
                    {chosen.map((c) => <li key={c.id}>{c.bond?.security_code} → {c.normalized_value}</li>)}
                  </ul>
                  <button type="button" className="btn primary" disabled={busy} onClick={verify}>
                    {busy ? "Verifying…" : `Confirm verification of ${chosen.length}`}</button>{" "}
                  <button type="button" className="btn ghost" disabled={busy} onClick={() => setConfirming(false)}>Cancel</button>
                </Notice>
              )}
            </div>
          </Card>
        )}

        {claims.data && tab === "conflicts" && (
          <ClaimTable title="Conflicting claims" empty="No conflicting claims." rows={by.conflicts}
                      action={canAct ? (c) => <RejectControl id={c.id} busy={busy} onReject={reject} /> : undefined}
                      sub="The source and the stored bond disagree, or the ISIN is claimed elsewhere. These cannot be verified as they are." />
        )}
        {claims.data && tab === "verified" && (
          <ClaimTable title="Verified ISINs" empty="No ISIN has been verified yet." rows={by.verified} showVerification />
        )}
        {claims.data && tab === "closed" && (
          <ClaimTable title="Rejected and superseded claims" empty="No claim has been rejected or superseded." rows={by.closed} showVerification />
        )}

        {tab === "reviews" && (
          <Card title="Open reviews" sub="Questions raised by imports that need a person to look at them." flush>
            <ErrorBox error={reviews.error} onRetry={reviews.reload} />
            {reviews.data && (reviews.data.items.length === 0 ? <Empty>No open reviews.</Empty> : (
              <div className="table-wrap scroll-y">
                <table className="t" aria-label="Open reviews">
                  <thead><tr><th>#</th><th>Raised</th><th>Reason</th><th>Claims</th><th>Bonds</th><th>Details</th>{canAct && <th></th>}</tr></thead>
                  <tbody>
                    {reviews.data.items.map((r) => (
                      <tr key={r.id}>
                        <td className="muted">{r.id}</td><td className="small">{dateTime(r.created_at)}</td>
                        <td><StatusBadge status="OPEN" label={r.reason.replace(/_/g, " ").toLowerCase()} /></td>
                        <td className="small mono">{(r.identifier_ids ?? []).join(", ")}</td>
                        <td className="small mono">{(r.candidate_bond_ids ?? []).join(", ")}</td>
                        <td className="small mono" style={{ maxWidth: 360, whiteSpace: "normal" }}>{JSON.stringify(r.details)}</td>
                        {canAct && <td>
                          {deferring === r.id ? (
                            <div className="stack" style={{ minWidth: 220 }}>
                              <textarea aria-label={`Reason for deferring review ${r.id}`} rows={2} value={deferNote}
                                        onChange={(e) => setDeferNote(e.target.value)} />
                              <div>
                                <button type="button" className="btn" disabled={busy || deferNote.trim().length < MIN_NOTE}
                                        onClick={() => defer(r.id)}>Confirm defer</button>{" "}
                                <button type="button" className="btn ghost" onClick={() => setDeferring(null)}>Cancel</button>
                              </div>
                            </div>
                          ) : <button type="button" className="btn ghost" onClick={() => { setDeferring(r.id); setDeferNote(""); }}>Defer</button>}
                        </td>}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ))}
          </Card>
        )}
      </div>
    </>
  );
}

function CmpCell({ c }: { c?: Cmp }) {
  if (!c) return <td className="muted">–</td>;
  const show = (v: any) => (v === null || v === undefined ? "none" : String(v));
  return (
    <td className="small" title={c.equal ? "matches" : "differs"}>
      <span aria-hidden>{c.equal ? "✓ " : "✕ "}</span>
      <span className="mono">{show(c.source)}</span>
      {String(c.source) !== String(c.bond) && <> / <span className="mono">{show(c.bond)}</span></>}
      <span className="sr-only">{c.equal ? " (matches)" : " (differs)"}</span>
    </td>
  );
}

function RejectControl({ id, busy, onReject }: { id: number; busy: boolean; onReject: (id: number, note: string) => void }) {
  const [open, setOpen] = useState(false);
  const [why, setWhy] = useState("");
  if (!open) return <button type="button" className="btn ghost" onClick={() => { setOpen(true); setWhy(""); }}>Reject</button>;
  return (
    <div className="stack" style={{ minWidth: 220 }}>
      <textarea aria-label={`Reason for rejecting claim ${id}`} rows={2} value={why}
                onChange={(e) => setWhy(e.target.value)} placeholder="Why is this claim wrong?" />
      <div>
        <button type="button" className="btn" disabled={busy || why.trim().length < MIN_NOTE}
                onClick={() => onReject(id, why)}>Confirm reject</button>{" "}
        <button type="button" className="btn ghost" onClick={() => setOpen(false)}>Cancel</button>
      </div>
    </div>
  );
}

function ClaimTable({ title, sub, rows, empty, showVerification, action }: {
  title: string; sub?: string; rows: Claim[]; empty: string; showVerification?: boolean; action?: (c: Claim) => ReactNode;
}) {
  return (
    <Card title={title} sub={sub} flush>
      {rows.length === 0 ? <Empty>{empty}</Empty> : (
        <div className="table-wrap scroll-y">
          <table className="t" aria-label={title}>
            <thead><tr><th>Bond</th><th>ISIN</th><th>Status</th><th>Method</th><th>Source</th>
              {showVerification && <><th>By</th><th>When</th><th>Note</th></>}{action && <th></th>}</tr></thead>
            <tbody>
              {rows.map((c) => (
                <tr key={c.id} data-claim={c.id}>
                  <td>{c.bond ? <Link href={`/bonds/${c.bond.id}`}>{c.bond.security_code}</Link> : <span className="muted">none</span>}</td>
                  <td className="mono">{c.normalized_value}</td>
                  <td><StatusBadge status={c.status} />{c.superseded_by_id && <span className="small muted"> by claim {c.superseded_by_id}</span>}</td>
                  <td className="small">{c.match_method.replace(/_/g, " ").toLowerCase()} · {c.confidence}</td>
                  <td className="small"><SourceLink url={c.source.url} label={`RBI list as on ${date(c.source.as_of)}`} /></td>
                  {showVerification && <>
                    <td className="small">{c.verified_by ?? "–"}</td>
                    <td className="small">{c.verified_at ? dateTime(c.verified_at) : "–"}</td>
                    <td className="small" style={{ maxWidth: 320, whiteSpace: "normal" }}>{c.verification_note ?? "–"}</td>
                  </>}
                  {action && <td>{action(c)}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
