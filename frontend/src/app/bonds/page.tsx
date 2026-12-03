"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { qs, useApi } from "@/lib/api";
import { date, num, pct } from "@/lib/format";
import { BarsX } from "@/components/charts";
import { Card, CategoryBadge, Empty, ErrorBox, Loading, PageHead, Pager, Stat, StatusBadge } from "@/components/ui";

export default function BondExplorer() {
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [type, setType] = useState("");
  const [matFrom, setMatFrom] = useState("");
  const [matTo, setMatTo] = useState("");
  const [sort, setSort] = useState("maturity");
  const [matured, setMatured] = useState(false);
  const [page, setPage] = useState(1);
  const size = 25;
  useEffect(() => {
    const t = setTimeout(() => setDebounced(q), 250);
    return () => clearTimeout(t);
  }, [q]);
  useEffect(() => setPage(1), [debounced, type, matFrom, matTo, sort, matured]);
  const path = `v1/bonds${qs({ q: debounced, bond_type: type, maturity_from: matFrom, maturity_to: matTo, sort, include_matured: matured, page, size })}`;
  const { data, error, loading, reload } = useApi<any>(path);
  const summary = useApi<any>("v1/bonds/summary");

  return (
    <>
      <PageHead title="Bond explorer"
                desc="Securities discovered from RBI auction notices and results. Terms (coupon, maturity) come from the security name and RBI notices; the original issue date is often not published in these releases and is marked when assumed." />
      {summary.data && (
        <div className="grid g-1-2" style={{ marginBottom: 16 }}>
          <div className="grid g2">
            {summary.data.by_type.map((r: any) => (
              <Stat key={`${r.bond_type}${r.priceable}`} label={`${r.bond_type === "FIXED" ? "G-Secs" : r.bond_type === "TBILL" ? "T-Bills" : r.bond_type}${r.priceable ? "" : " (not priceable)"}`}
                    value={r.count} foot="outstanding in universe" />
            ))}
            <Stat label="Matured (kept for history)" value={summary.data.matured} />
          </div>
          <Card title="G-Sec maturity profile" sub="Count of outstanding dated securities by residual maturity">
            <BarsX name="Securities" xName="Residual maturity" height={150}
                   data={Object.entries(summary.data.gsec_maturity_buckets).map(([k, v]) => ({ label: k, value: v as number }))} />
          </Card>
        </div>
      )}
      <Card flush title="Securities" sub={data ? `${data.total} matching` : undefined}>
        <div className="card-body">
          <div className="form-grid">
            <label className="f">Search
              <input placeholder="Security, ISIN, name…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search securities" />
            </label>
            <label className="f">Type
              <select value={type} onChange={(e) => setType(e.target.value)}>
                <option value="">All</option><option value="FIXED">G-Sec (fixed coupon)</option><option value="TBILL">Treasury bill</option>
                <option value="ZERO">Zero coupon</option><option value="FRB">Floating rate</option>
              </select>
            </label>
            <label className="f">Maturity from<input type="date" value={matFrom} onChange={(e) => setMatFrom(e.target.value)} /></label>
            <label className="f">Maturity to<input type="date" value={matTo} onChange={(e) => setMatTo(e.target.value)} /></label>
            <label className="f">Sort
              <select value={sort} onChange={(e) => setSort(e.target.value)}>
                <option value="maturity">Maturity</option><option value="code">Security</option><option value="coupon">Coupon</option>
              </select>
            </label>
            <label className="f" style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
              <input type="checkbox" checked={matured} onChange={(e) => setMatured(e.target.checked)} /> Include matured
            </label>
          </div>
        </div>
        <ErrorBox error={error} onRetry={reload} />
        {loading && !data ? <div className="card-body"><Loading h={300} /></div> : data && (
          data.items.length === 0 ? <Empty>No securities match these filters.</Empty> : (
            <>
              <div className="table-wrap">
                <table className="t">
                  <thead>
                    <tr><th>Security</th><th>Type</th><th className="right">Coupon</th><th>Maturity</th><th>Day count</th>
                      <th className="right">Last cut-off yield</th><th className="right">Last cut-off price</th><th>Observed</th><th>Pricing</th></tr>
                  </thead>
                  <tbody>
                    {data.items.map((b: any) => (
                      <tr key={b.id}>
                        <td><Link href={`/bonds/${b.id}`}><strong>{b.security_code}</strong></Link>{b.isin && <div className="small muted mono">{b.isin}</div>}</td>
                        <td>{b.bond_type === "FIXED" ? "G-Sec" : b.bond_type === "TBILL" ? "T-Bill" : b.bond_type}</td>
                        <td className="right num">{b.bond_type === "TBILL" ? "—" : `${num(b.coupon_pct, 2)}%`}</td>
                        <td className="num">{date(b.maturity_date)}</td>
                        <td className="small">{b.day_count}</td>
                        <td className="right num">{b.latest?.yield ? pct(b.latest.yield, 4) : "—"}</td>
                        <td className="right num">{b.latest?.price ? num(b.latest.price, 4) : "—"}</td>
                        <td>{b.latest ? <><span className="num small">{date(b.latest.observation_date)}</span> <CategoryBadge value={b.latest.data_category} /></> : <span className="muted small">none</span>}</td>
                        <td>{b.priceable ? <StatusBadge status="OK" label="Supported" /> : <StatusBadge status="UNCONFIGURED" label="Not supported" />}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <Pager page={page} size={size} total={data.total} onPage={setPage} />
            </>
          ))}
      </Card>
    </>
  );
}
