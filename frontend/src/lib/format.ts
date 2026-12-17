/* Number formatting. Same rules as the classic UI:
   • money()           whole currency with grouping for headline figures ($1,234,568)
   • money(v,{compact}) $1.2M / $45.6K for axis ticks and dense labels
   • money(v,{precise}) exact, up to 2 decimals, no trailing zeros — tooltips and tables */
let currency = "USD";
export const setCurrency = (c?: string | null) => { currency = c || "USD"; };

const fmtCache = new Map<string, Intl.NumberFormat>();
function nf(key: string, make: () => Intl.NumberFormat) {
  let f = fmtCache.get(key);
  if (!f) { f = make(); fmtCache.set(key, f); }
  return f;
}

export type MoneyOpts = { compact?: boolean; precise?: boolean };
export function money(v: number | null | undefined, opts: MoneyOpts = {}): string {
  if (v == null || Number.isNaN(v)) return "—";
  const compact = !!opts.compact && Math.abs(v) >= 1000;
  const maxFrac = compact ? 1 : opts.precise ? 2 : 0;
  try {
    return nf(`${currency}|${compact}|${maxFrac}`, () => new Intl.NumberFormat("en-US", {
      style: "currency", currency, notation: compact ? "compact" : "standard",
      minimumFractionDigits: 0, maximumFractionDigits: maxFrac,
    })).format(v);
  } catch {
    return compact ? (v / 1000).toFixed(1) + "k" : Math.round(v).toLocaleString();
  }
}
export const moneyExact = (v: number | null | undefined) => money(v, { precise: true });
export const compact = (v: number | null | undefined) => money(v, { compact: true });
export const pct = (v: number | null | undefined) => (v == null || Number.isNaN(v) ? "—" : (v * 100).toFixed(1) + "%");
export const num = (v: number | null | undefined) => (v == null || Number.isNaN(v) ? "—" : Math.round(v).toLocaleString());
export function signedText(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  return (v > 0 ? "+" : v < 0 ? "−" : "") + money(Math.abs(v), { compact: true });
}
export const plural = (n: number, word: string) => `${num(n)} ${word}${n === 1 ? "" : "s"}`;

/* "2026-12" -> "Dec 2026" */
export function monthLabel(ym?: string | null): string {
  if (!ym) return "Month";
  const [y, m] = ym.split("-").map(Number);
  return new Date(Date.UTC(y, (m || 1) - 1, 1)).toLocaleString("en-US", { month: "short", year: "numeric", timeZone: "UTC" });
}
export function fmtWhen(iso?: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const s = Math.round((Date.now() - d.getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return d.toLocaleString();
}

/* Colour roles (validated categorical order + a severity ramp for aging buckets). */
export const C = {
  ar: "#257de0", pastdue: "#ec4647", collect: "#00b894", target: "#9aa0a6", day: "#d97706", navy: "#36507a",
  netnew: "#b5852a",
};
export const SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
export const BUCKET_ORDER = ["Current", "1-30", "31-60", "61-90", "91-120", "120+"];
const BUCKET_HEX: Record<string, string> = {
  Current: "#0aac23", "1-30": "#8ab000", "31-60": "#f2a600", "61-90": "#f18a59", "91-120": "#ec4647", "120+": "#9d1f20",
};
export function bucketColor(label: string): string {
  const s = String(label).trim();
  if (BUCKET_HEX[s]) return BUCKET_HEX[s];
  const l = s.toLowerCase();
  if (l.startsWith("current") || l.includes("future") || !l) return BUCKET_HEX.Current;
  if (l.includes("past")) return "#f18a59";
  return "#7a8699";
}
export function orderBuckets(labels: string[]): string[] {
  const idx = (x: string) => { const i = BUCKET_ORDER.indexOf(String(x).trim()); return i < 0 ? 90 : i; };
  return (labels || []).slice().sort((a, b) => idx(a) - idx(b));
}
