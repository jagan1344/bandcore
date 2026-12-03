"use client";

import { useEffect, useState } from "react";
import { api, qs } from "@/lib/api";
import { date } from "@/lib/format";

export type BondLite = { id: number; security_code: string; bond_type: string; maturity_date: string; coupon_pct: number;
  priceable: boolean; latest?: any };

/** Searchable security selector (priceable, outstanding securities). */
export function BondPicker({ value, onChange, initialId }: { value: BondLite | null; onChange: (b: BondLite | null) => void; initialId?: number }) {
  const [q, setQ] = useState("");
  const [items, setItems] = useState<BondLite[]>([]);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (initialId && !value) api<BondLite>(`v1/bonds/${initialId}`).then(onChange).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialId]);

  useEffect(() => {
    const t = setTimeout(() => {
      api<any>(`v1/bonds${qs({ q, size: 30, sort: "maturity" })}`).then((d) => setItems(d.items.filter((b: BondLite) => b.priceable))).catch(() => setItems([]));
    }, 200);
    return () => clearTimeout(t);
  }, [q]);

  return (
    <div style={{ position: "relative" }}>
      <input
        aria-label="Security"
        placeholder="Search security…"
        value={open ? q : value ? value.security_code : q}
        onFocus={() => { setOpen(true); setQ(""); }}
        onBlur={() => setTimeout(() => setOpen(false), 150)}
        onChange={(e) => setQ(e.target.value)}
        style={{ width: "100%" }}
      />
      {open && (
        <div className="card" role="listbox" style={{ position: "absolute", zIndex: 20, top: 36, left: 0, right: 0, maxHeight: 300, overflowY: "auto",
          boxShadow: "0 6px 20px rgba(0,0,0,0.08)" }}>
          {items.length === 0 && <div className="empty">No matching priceable securities</div>}
          {items.map((b) => (
            <div key={b.id} role="option" aria-selected={value?.id === b.id}
                 onMouseDown={() => { onChange(b); setOpen(false); }}
                 style={{ padding: "7px 12px", cursor: "pointer", borderBottom: "1px solid var(--grid)", display: "flex", justifyContent: "space-between", gap: 8 }}
                 onMouseEnter={(e) => (e.currentTarget.style.background = "#f5f8fc")} onMouseLeave={(e) => (e.currentTarget.style.background = "")}>
              <strong style={{ fontWeight: 600 }}>{b.security_code}</strong>
              <span className="small muted num">matures {date(b.maturity_date)}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
