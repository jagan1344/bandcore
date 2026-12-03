export const num = (v: unknown, dp = 2): string => {
  const n = typeof v === "string" ? Number(v) : (v as number);
  if (v === null || v === undefined || Number.isNaN(n)) return "—";
  return n.toLocaleString("en-IN", { minimumFractionDigits: dp, maximumFractionDigits: dp });
};
/** decimal rate (0.0712) -> "7.1200%" */
export const pct = (v: unknown, dp = 4): string => {
  const n = typeof v === "string" ? Number(v) : (v as number);
  if (v === null || v === undefined || Number.isNaN(n)) return "—";
  return `${(n * 100).toFixed(dp)}%`;
};
export const bp = (v: unknown, dp = 1): string => {
  const n = v as number;
  if (v === null || v === undefined || Number.isNaN(n)) return "—";
  return `${n > 0 ? "+" : ""}${n.toFixed(dp)} bp`;
};
export const crore = (v: unknown): string => {
  const n = v as number;
  if (v === null || v === undefined || Number.isNaN(n)) return "—";
  return `₹${(n / 1e7).toLocaleString("en-IN", { maximumFractionDigits: 2 })} cr`;
};
export const date = (s: string | null | undefined): string => {
  if (!s) return "—";
  const d = new Date(s.length === 10 ? `${s}T00:00:00` : s);
  return d.toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric" });
};
export const dateTime = (s: string | null | undefined): string => {
  if (!s) return "—";
  return new Date(s).toLocaleString("en-GB", { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
};
export const today = (): string => new Date().toISOString().slice(0, 10);
