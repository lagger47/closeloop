import { useLeaders, dayDrill } from "../lib/drills";
import { exportXlsx } from "../lib/store";
import { money, num, monthLabel, signedText, compact, C } from "../lib/format";
import { LineChart } from "../charts/charts";
import { Card, Kpi, Kpis, Grid2, Loading, ErrorNote, PageHead, openDrill } from "../components/ui";
import { DataGrid, col } from "../components/DataGrid";

const DAY_COLS = [
  col("date_label", "Date", "text", { pinned: true }), col("open", "Total AR"), col("open_vs_prior", "vs last day", "delta"),
  col("open_vs_start", "vs month start", "delta"), col("past_due", "Past due"), col("collected", "Collected (day)"),
  col("collected_vs_prior", "vs last day", "delta"), col("collected_vs_start", "vs month start", "delta"),
  col("collected_mtd", "Collected (MTD)"), col("collected_pastdue_mtd", "Collected past due (MTD)"),
  col("deductions_resolved_mtd", "Deductions resolved (MTD)"),
];
const vs = (a: any, b: any) => `${signedText(a)} vs last day · ${signedText(b)} vs month start`;

export function MonthPage() {
  const { data: L, error } = useLeaders();
  if (error) return <ErrorNote msg={error} />;
  if (!L) return <Loading what="the month" />;
  const m = L.month || {}, days = m.days || [], c = m.compare || {};
  const cur = days[days.length - 1] || {};
  const pick = (p: any, i: number) => openDrill(dayDrill(p, i, days));
  const rows = days.slice().reverse().map((d: any) => ({ ...d, date_label: (L.period_labels || {})[d.date] || d.date }));
  return (
    <div className="page">
      <PageHead onExport={exportXlsx} exportLabel="Export this month ›">
        {monthLabel(m.month)} so far · <b>{num(m.days_uploaded || 0)}</b> day(s) uploaded, first upload {m.first_day || "—"}
      </PageHead>
      <Kpis>
        <Kpi label="Days uploaded" value={num(m.days_uploaded || 0)} foot={monthLabel(m.month)} />
        <Kpi label="Total AR" value={money(c.open ? c.open.value : 0)} foot={vs(c.open && c.open.vs_prior, c.open && c.open.vs_start)} />
        <Kpi label="Past due" value={money(cur.past_due || 0)} foot={vs(cur.past_due_vs_prior, cur.past_due_vs_start)} />
        <Kpi label="Collected (MTD)" value={money(c.collected_mtd ? c.collected_mtd.value : 0)} foot={`${compact(c.collected_pastdue_mtd ? c.collected_pastdue_mtd.value : 0)} past due`} />
        <Kpi label="Collected (day)" value={money(cur.collected || 0)} foot={vs(cur.collected_vs_prior, cur.collected_vs_start)} />
        <Kpi label="Deductions resolved (MTD)" value={money(cur.deductions_resolved_mtd || 0)} />
      </Kpis>
      <Grid2>
        <Card title="Total AR & past due by day"><LineChart points={days} dated onPick={pick}
          series={[{ key: "open", label: "Total AR", color: C.ar }, { key: "past_due", label: "Past due", color: C.pastdue }]} /></Card>
        <Card title="Collected by day and month-to-date"><LineChart points={days} dated onPick={pick}
          series={[{ key: "collected_mtd", label: "Collected (MTD)", color: C.collect }, { key: "collected", label: "Collected (day)", color: C.ar }]} /></Card>
      </Grid2>
      <Card title="Day by day" sub="Each day against the day before, and against the first day of the month.">
        <DataGrid rows={rows} columns={DAY_COLS} testId="month-grid" />
      </Card>
    </div>
  );
}
