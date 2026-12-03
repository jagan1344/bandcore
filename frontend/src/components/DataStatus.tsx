"use client";

import { useApi } from "@/lib/api";
import { date } from "@/lib/format";
import { FreshnessBadge, StatusBadge } from "./ui";

/** Header strip: what data the dashboard is showing and how fresh it is. Never claims "live". */
export function DataStatus() {
  const { data, error } = useApi<any>("v1/market-data/providers");
  if (error) return <StatusBadge status="DOWN" label={`API: ${error.message}`} />;
  if (!data) return <span className="muted small">Checking data sources…</span>;
  const rbi = data.providers.find((p: any) => p.code === "RBI");
  const intraday = data.providers.find((p: any) => p.code === "INTRADAY");
  return (
    <div className="row small">
      <span className="muted">Market data</span>
      {rbi && (
        <>
          <strong>RBI auctions</strong>
          <span className="muted">latest {date(rbi.latest_observation_date)}</span>
          <FreshnessBadge value={rbi.freshness} />
        </>
      )}
      <span className="muted" style={{ marginLeft: 12 }}>Intraday</span>
      <StatusBadge status={intraday?.health?.status ?? "UNCONFIGURED"} />
      <span className="muted" style={{ marginLeft: 12 }}>Prices shown are historical or model-derived, not live quotes.</span>
    </div>
  );
}
