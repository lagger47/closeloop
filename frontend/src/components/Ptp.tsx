import { HBars } from "../charts/charts";
import { DataGrid, col, type Col } from "./DataGrid";
import { SubH, Grid2 } from "./ui";
import { money, num, pct, C } from "../lib/format";

export const PTP_BUCKET_COLS: Col[] = [
  col("amount", "Promised"), col("share", "Share", "pct"), col("accounts", "Items", "int"), col("customers", "Customers", "int"),
  col("when", "When it should be collected", "text", { render: (r) => <span className={`when ${r.is_current ? "ok" : "late"}`}>{r.when}</span>, flex: 2 }),
];

/* Promise to pay split by aging bucket: a promise in "Current" should land by its due date; one 90+
   days late is at risk. Tells a leader when the cash should actually arrive. */
export function PtpBucketBlock({ p, title = "Promise to pay by aging bucket — when it should be collected" }: { p: any; title?: string }) {
  if (!p || !(p.total > 0)) return null;
  const rows = (p.by_bucket || []).map((b: any) => ({ ...b, name: b.bucket }));
  return (
    <div className="space-y-3">
      <SubH>{title}</SubH>
      <Grid2>
        <HBars rows={rows} value="amount" top={10} color={C.collect} />
        <div className="grid grid-cols-3 gap-3 self-center">
          <Stat label="Not yet due" value={money(p.current)} />
          <Stat label="Already past due" value={money(p.past_due)} />
          <Stat label="Items · customers" value={`${num(p.accounts)} · ${num(p.customers)}`} />
        </div>
      </Grid2>
      <div onClick={(e) => e.stopPropagation()}>
        <DataGrid rows={rows} columns={PTP_BUCKET_COLS} label="Aging bucket" testId="ptp-bucket-grid" />
      </div>
    </div>
  );
}
function Stat({ label, value }: { label: string; value: string }) {
  return <div className="rounded-xl bg-[var(--sunken)] p-3"><div className="text-xs text-[var(--muted)]">{label}</div><b className="text-base">{value}</b></div>;
}

export function ptpAnalystCols(p: any): Col[] {
  const bks: string[] = p.buckets || [];
  return [col("amount", "Promised"), col("current", "Not yet due"), col("past_due", "Past due"), col("accounts", "Items", "int"),
    ...bks.map((b) => col(`b_${b}`, b, "money", { render: (r: any) => (r.by_bucket[b] ? money(r.by_bucket[b]) : "—") }))];
}
export const pctOrDash = (v: number | null | undefined) => (v == null ? "—" : pct(v));
