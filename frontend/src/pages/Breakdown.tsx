import { useApp, exportXlsx } from "../lib/store";
import { getJSON, qs } from "../lib/api";
import { useFetch, dimDrill } from "../lib/drills";
import { money, compact, signedText } from "../lib/format";
import { HBars, DivBars } from "../charts/charts";
import { Card, Kpi, Kpis, Grid2, Loading, ErrorNote, SubH, TableCard, Seg, LinkBtn, openDrill } from "../components/ui";
import { DataGrid, col, type Col } from "../components/DataGrid";

const BD_METRICS: [string, string][] = [["open", "Total AR"], ["past_due", "Past due"], ["collected", "Collected"],
  ["collected_pastdue", "Collected past due"], ["deductions", "Deductions open"], ["deductions_resolved", "Deductions resolved"]];

/* Any dimension on the selected day, each figure against the last uploaded day, the first uploaded day
   of the month, and any earlier day the user picks — plus month to date. */
export function BreakdownPage() {
  const { ws, asOf, filters, rev, bdDim, bdCompare, bdMetric, report } = useApp();
  const set = useApp((s) => s.set);
  const { data: B, error, loading } = useFetch(() => getJSON(`/api/workspaces/${ws.id}/breakdown${qs({
    dimension: bdDim || "credit_analyst", as_of: asOf, compare: bdCompare, filters: filters.length ? filters : null })}`),
  [ws.id, rev, bdDim, bdCompare]);
  if (error && !B) return <ErrorNote msg={error} />;
  if (!B) return <Loading what="the breakdown" />;
  const labels = (report && report.period_labels) || {};
  const lbl = (d: string) => labels[d] || d;
  const metric = BD_METRICS.some(([k]) => k === bdMetric) ? bdMetric : "open";
  const mLabel = BD_METRICS.find(([k]) => k === metric)![1];
  const rows = B.rows.slice().sort((a: any, b: any) => (b[metric] || 0) - (a[metric] || 0));
  const earlier: string[] = B.periods.filter((d: string) => d < B.as_of).reverse();
  const sum = (k: string) => rows.reduce((t: number, r: any) => t + (r[k] || 0), 0);
  const sumD = (k: string) => (rows.some((r: any) => r[k] != null) ? sum(k) : null);
  const cmpLabel = B.compare ? `vs ${lbl(B.compare)}` : "";

  const full: Col[] = [];
  for (const [k, l] of BD_METRICS) {
    full.push(col(k, l), col(`${k}_vs_prior`, "vs last day", "delta"), col(`${k}_vs_start`, "vs month start", "delta"));
    if (B.compare) full.push(col(`${k}_vs_compare`, cmpLabel, "delta"));
  }
  full.push(col("collected_mtd", "Collected (MTD)"), col("collected_pastdue_mtd", "Collected past due (MTD)"),
    col("deductions_resolved_mtd", "Deductions resolved (MTD)"), col("pastdue_collected_pct_mtd", "% of portfolio collected from past due (MTD)", "pct"),
    col("deductions_resolved_pct_mtd", "% of deductions resolved (MTD)", "pct"), col("customers", "Customers", "int"));
  const short: Col[] = [col(metric, mLabel), col(`${metric}_vs_prior`, "vs last day", "delta"), col(`${metric}_vs_start`, "vs month start", "delta")];
  if (B.compare) short.push(col(`${metric}_vs_compare`, cmpLabel, "delta"));
  short.push(col("collected_mtd", "Collected (MTD)"), col("collected_pastdue_mtd", "Collected past due (MTD)"), col("deductions_resolved_mtd", "Deductions resolved (MTD)"));

  const goodDown = ["open", "past_due", "deductions"].includes(metric);
  const moves = (suffix: string, title: string) => {
    const key = `${metric}_${suffix}`;
    const mv = rows.filter((r: any) => r[key]).sort((a: any, b: any) => Math.abs(b[key]) - Math.abs(a[key]));
    return <div key={suffix}><SubH>{title}</SubH><DivBars rows={mv} value={key} goodDown={goodDown} top={10} /></div>;
  };
  const moveCharts = [B.prior && moves("vs_prior", "Biggest moves vs last day"), B.month_start && moves("vs_start", "Biggest moves vs month start"),
    B.compare && moves("vs_compare", `Biggest moves ${cmpLabel}`)].filter(Boolean);

  return (
    <div className={`page${loading ? " is-updating" : ""}`} aria-busy={loading}>
      <Card>
        <div className="flex flex-wrap items-center gap-3">
          <label className="field inline"><span>Break down by</span>
            <select id="bd-dim" value={bdDim || B.dimension} onChange={(e) => set({ bdDim: e.target.value })}>
              {(B.dimensions || []).map((d: any) => <option key={d.key} value={d.key}>{d.label}</option>)}
            </select></label>
          <label className="field inline"><span>Compare with</span>
            <select id="bd-cmp" value={bdCompare ?? B.compare ?? ""} onChange={(e) => set({ bdCompare: e.target.value || null })}>
              <option value="">— none —</option>
              {earlier.map((d) => <option key={d} value={d}>{lbl(d)}</option>)}
            </select></label>
          <Seg options={BD_METRICS} value={metric} onChange={(v) => set({ bdMetric: v })} />
          {loading && <span className="updating-pill" role="status">Updating…</span>}
          <LinkBtn className="ml-auto" onClick={exportXlsx}>Export ›</LinkBtn>
        </div>
        <p className="mt-2 text-[13px] text-[var(--muted)]">{B.dim_label} on <b>{lbl(B.as_of)}</b> · last day {B.prior ? lbl(B.prior) : "—"} ·
          month start {B.month_start ? lbl(B.month_start) : "— (this is the month's first upload)"}{B.compare && <> · compared with <b>{lbl(B.compare)}</b></>}</p>
      </Card>
      <Kpis>
        <Kpi label={mLabel} value={money(sum(metric))} foot={`${signedText(sumD(`${metric}_vs_prior`))} vs last day · ${signedText(sumD(`${metric}_vs_start`))} vs month start`} />
        {B.compare && <Kpi label={`${mLabel} ${cmpLabel}`} value={signedText(sumD(`${metric}_vs_compare`))} />}
        <Kpi label="Collected (MTD)" value={money(sum("collected_mtd"))} foot={`${compact(sum("collected_pastdue_mtd"))} from past due`} />
        <Kpi label="Deductions resolved (MTD)" value={money(sum("deductions_resolved_mtd"))} />
      </Kpis>
      <TableCard title={`${B.dim_label} · ${mLabel}`}
        sub={`Click for the full table: every figure against the last day, the month start${B.compare ? " and the chosen day" : ""}, plus month to date.`}
        table={{ rows, label: B.dim_label, columns: full }}>
        <div className="space-y-4">
          <Grid2>
            <div><SubH>{mLabel} on the day</SubH><HBars rows={rows} value={metric} top={12} onPick={(row) => openDrill(dimDrill(row, B.dimension))} /></div>
            {moveCharts[0] || <div />}
          </Grid2>
          {moveCharts.length > 1 && <Grid2>{moveCharts.slice(1)}</Grid2>}
        </div>
      </TableCard>
      <Card title={`${mLabel} by ${B.dim_label.toLowerCase()}`}
        sub={`The chosen figure against the last day, the month start${B.compare ? " and " + lbl(B.compare) : ""}, plus month to date.`}>
        <DataGrid rows={rows} columns={short} label={B.dim_label} testId="bd-grid" height={rows.length > 14 ? 560 : "auto"} />
      </Card>
    </div>
  );
}
