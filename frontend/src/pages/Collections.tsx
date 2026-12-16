import { AlertTriangle } from "lucide-react";
import { useLeaders, dimDrill } from "../lib/drills";
import { exportXlsx } from "../lib/store";
import { money, compact, pct, num, monthLabel, C } from "../lib/format";
import { HBars, LineChart, Empty } from "../charts/charts";
import { Card, Kpi, Kpis, Grid2, Loading, ErrorNote, PageHead, SectLabel, SubH, TableCard, openDrill } from "../components/ui";
import { col } from "../components/DataGrid";
import { COLS_COLLECT } from "../lib/columns";
import { PtpBucketBlock, ptpAnalystCols } from "../components/Ptp";

export function CollectionsPage() {
  const { data: L, error } = useLeaders();
  if (error) return <ErrorNote msg={error} />;
  if (!L) return <Loading what="collections" />;
  const Cn = L.collections || {}, k = Cn.kpis || {}, p = L.ptp || {};
  const days: any[] = Cn.days || [];
  const last = days[days.length - 1] || {};
  const multi = (d: any) => d && d.gap_days > 1;
  const span = (d: any) => `covers ${d.gap_days} days of collections (${(d.since || "").slice(5)} → ${(d.date || "").slice(5)}), no uploads in between`;
  const gaps = days.filter(multi);
  const op = Cn.opening_pastdue || {};
  const timing: any[] = Cn.timing || [];
  const mon = monthLabel((L.month || {}).month || (L.as_of || "").slice(0, 7));
  const buckets = (Cn.by_bucket || []).map((b: any) => ({ ...b, name: b.bucket }));
  const customers: any[] = Cn.customers || [];
  const dims: any[] = Cn.dims || [];
  return (
    <div className="page">
      <PageHead onExport={exportXlsx} exportLabel="Export the collections report ›">
        Collections in <b>{mon}</b> · {num(k.days || 0)} day(s) uploaded · as of <b>{(L.period_labels || {})[L.as_of] || L.as_of}</b>
      </PageHead>
      <Kpis>
        <Kpi label="Collected this month" value={money(k.collected_mtd || 0)} foot={`${compact(k.collected_pastdue_mtd || 0)} from past due${k.pastdue_share_mtd != null ? ` (${pct(k.pastdue_share_mtd)})` : ""}`} />
        <Kpi label={multi(last) ? `Collected since ${(last.since || "").slice(5)} (${last.gap_days} days)` : "Collected today"} value={money(k.collected || 0)}
          foot={`${compact(k.collected_pastdue || 0)} from past due${multi(last) ? ` · ${last.gap_days} days of collections in one upload` : ""}`} />
        <Kpi label="Month-start past due cleared" value={op.pct == null ? "—" : pct(op.pct)}
          foot={op.pct == null ? "needs an earlier upload this month" : `${compact(op.cleared || 0)} of the ${compact(op.opening_past_due || 0)} past due at month start`} />
        <Kpi label="Past due still open" value={money(k.past_due || 0)} foot={`of ${compact(k.open || 0)} Total AR`} />
        {L.has_ptp && <Kpi label="Promised to pay" value={money(p.total || 0)} foot={`${compact(p.current || 0)} not yet due · ${compact(p.past_due || 0)} past due`} />}
        <Kpi label="Customers who paid" value={num(k.paying_customers || 0)} foot="this month" />
      </Kpis>
      <Card title="Collected per upload and month to date" sub="Each point is the cash collected since the previous upload, placed on its real date.">
        <LineChart points={days} dated height={270} series={[{ key: "collected_mtd", label: "Collected (MTD)", color: C.collect },
          { key: "collected", label: "Collected since previous upload", color: C.day, dash: true, note: (d) => (multi(d) ? span(d) : "") }]} />
        {gaps.length > 0 && <p className="gap-note"><AlertTriangle size={13} className="mr-1 inline" />{gaps.map((d, i) => <span key={d.date}>{i > 0 && "; "}<b>{d.date.slice(5)}</b> {span(d)}</span>)}. Upload every working day to see true daily figures.</p>}
        {days.length > 0 && days[0].baseline && <p className="gap-note">{days[0].date.slice(5)} is the first upload, so there is nothing to compare it with yet.</p>}
      </Card>
      <Grid2>
        <TableCard title="How the cash came in — against the due date" sub="Paid from past due, paid as it fell due, or paid early. Click for the table."
          table={{ rows: timing, label: "How it was paid", columns: [col("amount", "Collected (MTD)"), col("share", "Share", "pct"), col("note", "Meaning", "text", { flex: 2.5 })] }}>
          <HBars rows={timing} value="amount" top={6} color={C.collect} />
          <ul className="mt-2 space-y-1 text-[12.5px] text-[var(--muted)]">{timing.map((t) => <li key={t.name}><b className="text-[var(--ink-2)]">{t.name}</b> — {t.note}</li>)}</ul>
        </TableCard>
        <TableCard title="Aging bucket on the previous upload"
          sub="The bucket each collected item sat in on the upload before it was paid. After a gap in uploads, “Future” here can include invoices that fell due and were paid on time."
          table={{ rows: buckets, label: "Aging bucket", columns: [col("amount", "Collected (MTD)"), col("share", "Share", "pct")] }}>
          <HBars rows={buckets} value="amount" top={10} color={C.collect} />
        </TableCard>
      </Grid2>
      {Array.from({ length: Math.ceil(dims.length / 2) }).map((_, i) => (
        <Grid2 key={i}>{dims.slice(i * 2, i * 2 + 2).map((d) => (
          <TableCard key={d.key} title={`Collected by ${d.label.toLowerCase()}`} sub="Who brought in this month's cash. Click for the full table."
            table={{ rows: d.rows, label: d.label, columns: COLS_COLLECT, rank: true }}>
            <HBars rows={d.rows} value="collected_mtd" top={12} color={C.collect} onPick={(row) => openDrill(dimDrill(row, d.key))} />
          </TableCard>))}
        </Grid2>
      ))}
      <TableCard title="Customers who paid the most this month" sub="Top 15 by collected month to date. Click for the table."
        table={{ rows: customers, label: "Customer", columns: COLS_COLLECT, rank: true }}>
        <Grid2>
          <div><SubH>Collected this month</SubH><HBars rows={customers} value="collected_mtd" top={10} color={C.collect} onPick={(row) => openDrill(dimDrill(row, "customer"))} /></div>
          <div><SubH>Of which from past due</SubH><HBars rows={customers.slice().sort((a, b) => b.collected_pastdue_mtd - a.collected_pastdue_mtd)} value="collected_pastdue_mtd" top={10} color={C.ar} onPick={(row) => openDrill(dimDrill(row, "customer"))} /></div>
        </Grid2>
      </TableCard>
      {L.has_ptp && <>
        <SectLabel>What's promised next</SectLabel>
        <TableCard className="ptp-bucket-card" plain="Promise to pay" title={<>Promise to pay <span className="ml-2 chip good">{money(p.total || 0)}</span></>}
          sub="Split by aging bucket, so you can see when it should turn into cash. Click for each credit analyst's promises by bucket."
          table={{ rows: p.by_analyst || [], label: "Credit analyst", columns: ptpAnalystCols(p) }}>
          {p.total > 0 ? <PtpBucketBlock p={p} title="By aging bucket" /> : <Empty>No open promises to pay right now.</Empty>}
        </TableCard>
      </>}
    </div>
  );
}
