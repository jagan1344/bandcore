"use client";

import Link from "next/link";
import { use, useState } from "react";
import { useApi } from "@/lib/api";
import { date, num, pct } from "@/lib/format";
import { LineChartX, SERIES, Series } from "@/components/charts";
import { Card, CategoryBadge, Empty, ErrorBox, Loading, Notice, PageHead, SourceLink, StatusBadge, Tabs } from "@/components/ui";

const ts = (d: string) => new Date(`${d}T00:00:00Z`).getTime();
const fmtTs = (v: number) => new Date(v).toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "2-digit" });

export default function BondDetail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const hist = useApi<any>(`v1/bonds/${id}/history`);
  const sched = useApi<any>(`v1/bonds/${id}/schedule`);
  const obs = useApi<any>(`v1/bonds/${id}/observations?size=200`);
  const [tab, setTab] = useState<"history" | "schedule" | "observations">("history");
  const b = hist.data?.bond;

  return (
    <>
      <PageHead title={b ? b.security_code : "Security"}
                desc={b ? `${b.issuer ?? ""} · ${b.bond_type === "TBILL" ? "Treasury bill" : "Dated security"} · matures ${date(b.maturity_date)}` : undefined}
                actions={b && <Link className="btn primary" href={`/pricing?bond=${b.id}`}>Price this security</Link>} />
      <ErrorBox error={hist.error} onRetry={hist.reload} />
      {!b && hist.loading && <Loading h={200} />}
      {b && (
        <div className="stack">
          <div className="grid g-1-2">
            <Card title="Terms">
              <dl className="kv">
                <dt>Security</dt><dd>{b.security_code}</dd>
                <dt>ISIN</dt><dd><IsinCell b={b} src={hist.data?.bond?.isin_source} /></dd>
                <dt>Type</dt><dd>{b.bond_type}</dd>
                <dt>Coupon</dt><dd>{b.bond_type === "TBILL" ? "zero (discount)" : `${num(b.coupon_pct, 4)}% p.a., ${b.frequency}× per year`}</dd>
                <dt>Issue date</dt><dd>{b.issue_date ? date(b.issue_date) : <span className="muted">not in source — schedule assumes regular periods</span>}</dd>
                <dt>Maturity</dt><dd>{date(b.maturity_date)}</dd>
                <dt>Day count</dt><dd>{b.day_count}</dd>
                <dt>Yield convention</dt><dd>{b.yield_convention === "MONEY_MARKET" ? "Money-market yield (ACT/365)" : `Compounded, ${b.frequency}× per year`}</dd>
                <dt>Business days</dt><dd>{b.business_day_convention} · {b.calendar}</dd>
                <dt>Redemption</dt><dd>{b.redemption}</dd>
                <dt>Pricing</dt><dd>{b.priceable ? <StatusBadge status="OK" label="Supported" /> : <StatusBadge status="UNCONFIGURED" label="Not supported" />}</dd>
                {b.notes && <><dt>Notes</dt><dd className="small">{b.notes}</dd></>}
                <dt>Source</dt><dd><SourceLink url={b.source_url} label="RBI release" /></dd>
              </dl>
            </Card>
            <Card title="Latest observed" sub="Most recent RBI auction for this security">
              <LatestBlock hist={hist.data} />
            </Card>
          </div>

          <Tabs value={tab} onChange={setTab} tabs={[{ id: "history", label: "Yield history" }, { id: "schedule", label: "Cash-flow schedule" },
            { id: "observations", label: "Observations & provenance" }]} />
          {tab === "history" && <History d={hist.data} />}
          {tab === "schedule" && (
            <Card title="Remaining cash flows" sub={sched.data ? `Settlement ${date(sched.data.settlement_date)} · accrued ${num(sched.data.accrued_per_100, 6)} per 100` : undefined} flush>
              <ErrorBox error={sched.error} />
              {sched.data?.assumption && <div className="card-body"><Notice kind="warning">{sched.data.assumption}</Notice></div>}
              {sched.data && (
                <div className="table-wrap scroll-y">
                  <table className="t">
                    <thead><tr><th>#</th><th>Accrual start</th><th>Accrual end</th><th>Payment</th><th className="right">Coupon</th><th className="right">Principal</th><th>Period</th></tr></thead>
                    <tbody>
                      {sched.data.flows.map((f: any, i: number) => (
                        <tr key={i}><td className="muted">{i + 1}</td><td className="num">{date(f.accrual_start)}</td><td className="num">{date(f.accrual_end)}</td>
                          <td className="num">{date(f.payment_date)}</td><td className="right num">{num(f.coupon, 6)}</td><td className="right num">{num(f.principal, 2)}</td>
                          <td className="small">{f.regular ? "regular" : "stub"}</td></tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          )}
          {tab === "observations" && (
            <Card title="Stored observations" sub="Every value with its source document and validation status" flush>
              <ErrorBox error={obs.error} />
              {obs.data && (obs.data.items.length === 0 ? <Empty>No observations for this security.</Empty> : (
                <div className="table-wrap scroll-y">
                  <table className="t">
                    <thead><tr><th>Date</th><th>Type</th><th className="right">Value</th><th>As published</th><th>Category</th><th>Validation</th><th>Source</th></tr></thead>
                    <tbody>
                      {obs.data.items.map((o: any) => (
                        <tr key={o.id}>
                          <td className="num">{date(o.observation_date)}</td>
                          <td className="small">{o.observation_type.replace("AUCTION_", "").replace(/_/g, " ").toLowerCase()}</td>
                          <td className="right num">{o.normalized_value} <span className="muted small">{o.unit}</span></td>
                          <td className="small mono">{o.original_value}</td>
                          <td><CategoryBadge value={o.data_category} /></td>
                          <td><StatusBadge status={o.validation_status} /></td>
                          <td><SourceLink url={o.source_url} label={o.source_identifier} /></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ))}
            </Card>
          )}
        </div>
      )}
    </>
  );
}

function IsinCell({ b, src }: { b: any; src: any }) {
  if (b.identity_status === "COMPOSITE")
    return <span className="small"><StatusBadge status="COMPOSITE" /> <span className="muted">this record merges bills of different tenors, so no single ISIN applies</span></span>;
  if (!b.isin) return <span className="small"><StatusBadge status={b.identity_status ?? "UNVERIFIED"} /> <span className="muted">no verified ISIN yet</span></span>;
  return (
    <span>
      <span className="mono">{b.isin}</span> <StatusBadge status="VERIFIED" />
      {src && <div className="small muted">
        <SourceLink url={src.source_url} label={`RBI list as on ${date(src.source_as_of)}`} />
        {src.verified_by && <> · verified by {src.verified_by}{src.verified_at ? ` on ${date(src.verified_at.slice(0, 10))}` : ""}</>}
      </div>}
    </span>
  );
}

function LatestBlock({ hist }: { hist: any }) {
  const last = hist?.observed?.[hist.observed.length - 1];
  if (!last) return <Empty>This security has no observed auction price in the stored data.</Empty>;
  const btc = last.AUCTION_COMP_BIDS_RECEIVED_AMOUNT && last.AUCTION_NOTIFIED_AMOUNT ? last.AUCTION_COMP_BIDS_RECEIVED_AMOUNT / last.AUCTION_NOTIFIED_AMOUNT : null;
  return (
    <div className="grid g3">
      <div><div className="small muted">Cut-off yield</div><div style={{ fontSize: 22, fontWeight: 600 }} className="num">{last.AUCTION_CUTOFF_YIELD != null ? pct(last.AUCTION_CUTOFF_YIELD, 4) : "—"}</div></div>
      <div><div className="small muted">Cut-off price</div><div style={{ fontSize: 22, fontWeight: 600 }} className="num">{last.AUCTION_CUTOFF_PRICE != null ? num(last.AUCTION_CUTOFF_PRICE, 4) : "—"}</div></div>
      <div><div className="small muted">Bid-to-cover</div><div style={{ fontSize: 22, fontWeight: 600 }} className="num">{btc ? `${num(btc, 2)}×` : "—"}</div></div>
      <div className="small muted" style={{ gridColumn: "1 / -1" }}>
        Auction {date(last.date)} · {last.source_identifier} <CategoryBadge value="HISTORICAL_OBSERVED" />
      </div>
    </div>
  );
}

function History({ d }: { d: any }) {
  if (!d) return <Loading h={300} />;
  const observed = d.observed.filter((o: any) => o.AUCTION_CUTOFF_YIELD != null);
  const series: Series[] = [
    { key: "obs", name: "Observed cut-off yield (RBI)", color: SERIES[0], line: false,
      points: observed.map((o: any) => ({ x: ts(o.date), y: o.AUCTION_CUTOFF_YIELD, label: `${date(o.date)} · ${o.source_identifier}` })) },
    { key: "model", name: "Model-implied yield (BondCore curve)", color: SERIES[1], dashed: true,
      points: d.model.map((m: any) => ({ x: ts(m.date), y: m.model_yield })) },
  ];
  if (!observed.length && !d.model.length) return <Empty>No history available.</Empty>;
  return (
    <Card title="Observed vs model-implied yield"
          sub="Dots: RBI auction cut-off yields (observed). Dashed: yield implied by each BondCore model curve (model output, not a market price)."
          foot="Model yields use the curve fitted on each G-Sec auction date and the security's own yield convention.">
      <LineChartX series={series} height={300} xName="Date" yName="Yield" xFmt={fmtTs} yFmt={(v) => pct(v, 2)} />
    </Card>
  );
}
