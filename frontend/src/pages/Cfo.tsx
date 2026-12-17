import { useEffect, useMemo, useState } from "react";
import { useApp, exportXlsx } from "../lib/store";
import { getJSON, qs } from "../lib/api";
import { useFetch, dimDrill } from "../lib/drills";
import { money, compact, pct, num, signedText, orderBuckets, bucketColor } from "../lib/format";
import { HBars, DivBars, LineChart, SplitBar, StackedHBars, Empty, type Series, type Part } from "../charts/charts";
import { useUI } from "../lib/theme";
import { Card, Kpi, Kpis, Grid2, Loading, ErrorNote, SubH, TableCard, Seg, LinkBtn, SectLabel, TopNPicker, Btn, openDrill } from "../components/ui";
import { DataGrid, col, type Col } from "../components/DataGrid";

/* "Country" → "Countries", "Business unit" → "Business units" */
const plural = (w: string) => (/[^aeiou]y$/i.test(w) ? w.slice(0, -1) + "ies" : /(s|x|ch|sh)$/i.test(w) ? w + "es" : w + "s");

type Measure = "open" | "past_due" | "deductions" | "ptp" | "collected_mtd" | "deductions_resolved_mtd";
const MEASURES: [Measure, string][] = [["open", "Total AR"], ["past_due", "Past due"], ["deductions", "Disputes open"],
  ["ptp", "Promised to pay"], ["collected_mtd", "Collected (MTD)"], ["deductions_resolved_mtd", "Disputes resolved (MTD)"]];
type TrendKey = "open" | "past_due" | "deductions" | "ptp";
const TREND: [TrendKey, string][] = [["open", "Total AR"], ["past_due", "Past due"], ["deductions", "Disputes open"], ["ptp", "Promised to pay"]];

/* every figure for a group or a customer, as the full tables show it */
const FULL: Col[] = [
  col("open", "Total AR"), col("past_due", "Past due"), col("pastdue_pct", "Past due %", "pct"),
  col("deductions", "Disputes open"), col("deductions_items", "Open disputes", "int"),
  col("deductions_resolved_mtd", "Disputes resolved (MTD)"), col("deductions_resolved_pct_mtd", "% disputes resolved (MTD)", "pct"),
  col("ptp", "Promised to pay"), col("ptp_current", "PTP · not yet due"), col("ptp_past_due", "PTP · past due"), col("ptp_items", "Promises", "int"),
  col("promised_open", "Promised at month start"), col("promised_kept", "…paid since"), col("promise_kept_pct", "Promises kept %", "pct"),
  col("collected_mtd", "Collected (MTD)"), col("collected_pastdue_mtd", "Collected past due (MTD)"),
  col("collected_on_promise_mtd", "Collected on a promise (MTD)"), col("items", "Open items", "int"),
];
const SHORT: Col[] = [col("open", "Total AR"), col("past_due", "Past due"), col("deductions", "Disputes open"),
  col("deductions_resolved_mtd", "Resolved (MTD)"), col("ptp", "Promised to pay"), col("promise_kept_pct", "Kept %", "pct"),
  col("collected_mtd", "Collected (MTD)")];
const VS: Col[] = [col("open_vs_start", "AR vs month start", "delta"), col("past_due_vs_start", "Past due vs month start", "delta"),
  col("deductions_vs_start", "Disputes vs month start", "delta"), col("ptp_vs_start", "PTP vs month start", "delta")];

/* The Summary tab: one business dimension (plant by default) broken down customer by customer — AR, past
   due, disputes and promises to pay — with the month's flows, customer trends, movers and promises kept. */
export function CfoPage() {
  const { ws, asOf, filters, rev, report } = useApp();
  // remembered between visits; the dropdown shows your choice at once while the figures load
  const [group, setGroupState] = useState(() => localStorage.getItem("cl-sum-group") || "plant");
  const setGroup = (g: string) => { localStorage.setItem("cl-sum-group", g); setGroupState(g); };
  const [measure, setMeasure] = useState<Measure>("open");
  const [trendKey, setTrendKey] = useState<TrendKey>("past_due");
  const [picked, setPicked] = useState<string | null>(null);
  const topN = useUI((s) => s.topN) ?? 10;
  const { data: D, error, loading } = useFetch(() => getJSON(`/api/workspaces/${ws.id}/cfo${qs({
    group, as_of: asOf, filters: filters.length ? filters : null })}`), [ws.id, rev, group]);

  const trend = useMemo(() => {
    if (!D) return { points: [], series: [] as Series[] };
    const names: string[] = D.trend.customers.slice(0, 6).map((c: any) => c.name);
    const points = D.trend.dates.map((d: string, i: number) => {
      const p: any = { date: d };
      for (const c of D.trend.customers.slice(0, 6)) p[c.name] = c[trendKey][i];
      return p;
    });
    return { points, series: names.map((n) => ({ key: n, label: n })) };
  }, [D, trendKey]);

  // the server falls back when a breakdown isn't in this report (e.g. no plant column): follow it
  useEffect(() => { if (D && !loading && D.group !== group) setGroupState(D.group); }, [D, loading]); // eslint-disable-line react-hooks/exhaustive-deps

  if (error && !D) return <div className="page"><Card><ErrorNote msg={`Couldn't load the summary: ${error}`} />
    <Btn onClick={() => setGroup("plant")}>Try again</Btn></Card></div>;
  if (!D) return <Loading what="the summary" />;
  const labels = (report && report.period_labels) || {};
  const lbl = (d: string) => labels[d] || d;
  const G: string = D.group_label;
  const Gs = plural(G).toLowerCase();
  const T = D.total;
  const mLabel = MEASURES.find(([k]) => k === measure)![1];
  const groups: any[] = D.groups.slice().sort((a: any, b: any) => (b[measure] || 0) - (a[measure] || 0));
  const sel = groups.find((g) => g.name === picked) || groups.find((g) => (g[measure] || 0) > 0) || groups[0];
  const selCust: any[] = sel ? sel.customers.slice().sort((a: any, b: any) => (b[measure] || 0) - (a[measure] || 0)) : [];
  const custDrill = (row: any) => openDrill(dimDrill(row, "customer"));

  // disputes: group × reason, and promises: group × aging bucket, as matrices
  const reasons: string[] = Array.from(new Set(groups.flatMap((g) => g.reasons.filter((r: any) => r.deductions > 0.004).map((r: any) => r.name))));
  reasons.sort((a, b) => groups.reduce((t, g) => t + (g.reasons.find((r: any) => r.name === b)?.deductions || 0), 0)
    - groups.reduce((t, g) => t + (g.reasons.find((r: any) => r.name === a)?.deductions || 0), 0));
  const dispRows = groups.filter((g) => g.deductions > 0.004 || g.deductions_resolved_mtd > 0.004).map((g) => {
    const r: any = { name: g.name, deductions: g.deductions, deductions_resolved_mtd: g.deductions_resolved_mtd,
      deductions_resolved_pct_mtd: g.deductions_resolved_pct_mtd, deductions_items: g.deductions_items };
    for (const x of g.reasons) r[`r:${x.name}`] = x.deductions;
    return r;
  }).sort((a, b) => b.deductions - a.deductions);
  const dispCols: Col[] = [col("deductions", "Disputes open"), ...reasons.map((x) => col(`r:${x}`, x)),
    col("deductions_items", "Open disputes", "int"), col("deductions_resolved_mtd", "Resolved (MTD)"), col("deductions_resolved_pct_mtd", "% resolved (MTD)", "pct")];
  const buckets = orderBuckets(Array.from(new Set(groups.flatMap((g) => Object.keys(g.ptp_by_bucket)))));
  const ptpRows = groups.filter((g) => g.ptp > 0.004 || g.promised_open > 0.004).map((g) => {
    const r: any = { name: g.name, ptp: g.ptp, ptp_items: g.ptp_items, promised_open: g.promised_open, promised_kept: g.promised_kept,
      promise_kept_pct: g.promise_kept_pct, collected_on_promise_mtd: g.collected_on_promise_mtd };
    for (const b of buckets) r[`b:${b}`] = g.ptp_by_bucket[b] || 0;
    return r;
  }).sort((a, b) => b.ptp - a.ptp);
  const ptpCols: Col[] = [col("ptp", "Promised to pay"), ...buckets.map((b) => col(`b:${b}`, b)), col("ptp_items", "Promises", "int"),
    col("promised_open", "Promised at month start"), col("promised_kept", "…paid since"), col("promise_kept_pct", "Kept %", "pct"),
    col("collected_on_promise_mtd", "Collected on a promise (MTD)")];
  const custPtp = D.customers.filter((c: any) => c.ptp > 0.004 || c.promised_open > 0.004)
    .sort((a: any, b: any) => (b.ptp + b.promised_open) - (a.ptp + a.promised_open));
  const custDisp = D.customers.filter((c: any) => c.deductions > 0.004 || c.deductions_resolved_mtd > 0.004)
    .sort((a: any, b: any) => b.deductions - a.deductions);
  const since = D.month_start ? `since ${lbl(D.month_start)}` : "";

  // Top N customers by past due (split by aging bucket) and top N groups by open disputes (split by reason)
  const topPast = D.customers.filter((c: any) => c.past_due > 0.004).sort((a: any, b: any) => b.past_due - a.past_due);
  const pastBuckets = orderBuckets(Array.from(new Set(topPast.slice(0, topN).flatMap((c: any) => Object.keys(c.past_due_by_bucket || {})))));
  const pastParts: Part[] = pastBuckets.map((b) => ({ key: `pb:${b}`, label: b, color: bucketColor(b) }));
  const topPastRows = topPast.map((c: any) => {
    const r: any = { ...c };
    for (const b of pastBuckets) r[`pb:${b}`] = (c.past_due_by_bucket || {})[b] || 0;
    return r;
  });
  const topPastCols: Col[] = [col("past_due", "Past due"), ...pastBuckets.map((b) => col(`pb:${b}`, b)), col("pastdue_pct", "Past due % of AR", "pct"),
    col("open", "Total AR"), col("deductions", "Disputes open"), col("ptp", "Promised to pay"), col("collected_pastdue_mtd", "Past due collected (MTD)")];
  const topDisp = groups.filter((g) => g.deductions > 0.004).sort((a, b) => b.deductions - a.deductions);
  const mainReasons = reasons.slice(0, 7);
  const dispParts: Part[] = [...mainReasons.map((x) => ({ key: `r:${x}`, label: x })),
    ...(reasons.length > 7 ? [{ key: "r:__other", label: "Other reasons", color: "#9aa0a6" }] : [])];
  const topDispRows = topDisp.map((g) => {
    const r: any = dispRows.find((x) => x.name === g.name) || { name: g.name };
    const other = reasons.slice(7).reduce((t, x) => t + (r[`r:${x}`] || 0), 0);
    return { ...r, "r:__other": other };
  });

  return (
    <div className={`page${loading ? " is-updating" : ""}`} data-testid="cfo-page" aria-busy={loading}>
      <Card>
        <div className="flex flex-wrap items-center gap-3">
          <label className="field inline"><span>Break down by</span>
            <select id="cfo-group" value={group} onChange={(e) => { setGroup(e.target.value); setPicked(null); }}>
              {D.groups_available.map((d: any) => <option key={d.key} value={d.key}>{d.label}</option>)}
            </select></label>
          <Seg options={MEASURES} value={measure} onChange={setMeasure} />
          {loading && <span className="updating-pill" data-testid="cfo-loading" role="status">Updating…</span>}
          {error && !loading && <span className="text-[13px] text-[var(--bad)]">Couldn't update: {error}</span>}
          <LinkBtn className="ml-auto" onClick={exportXlsx}>Export ›</LinkBtn>
        </div>
        <p className="mt-2 text-[13px] text-[var(--muted)]">Every {G.toLowerCase()} customer by customer, as of <b>{lbl(D.as_of)}</b>.
          {" "}Month-to-date figures run from {D.month_start ? lbl(D.month_start) : "today (the month's first upload)"}. Click any bar for the figures behind it.</p>
      </Card>

      <Kpis>
        <Kpi label="Total AR" value={money(T.open)} foot={`${num(T.items)} open items · ${num(D.customer_count)} customers`} />
        <Kpi label="Past due" value={money(T.past_due)} foot={`${pct(T.pastdue_pct)} of the book`} tone={T.pastdue_pct > 0.2 ? "bad" : undefined} />
        <Kpi label="Disputes open" value={money(T.deductions)} foot={`${num(T.deductions_items)} open · ${compact(T.deductions_resolved_mtd)} resolved MTD (${pct(T.deductions_resolved_pct_mtd)})`} />
        <Kpi label="Promised to pay" value={money(T.ptp)} foot={`${compact(T.ptp_past_due)} on past-due items · ${num(T.ptp_items)} promises`} />
        <Kpi label="Promises kept" value={T.promise_kept_pct == null ? "—" : pct(T.promise_kept_pct)}
          foot={T.promised_open ? `${compact(T.promised_kept)} of ${compact(T.promised_open)} promised at month start` : "No promises at month start"}
          tone={T.promise_kept_pct != null && T.promise_kept_pct < 0.6 ? "bad" : T.promise_kept_pct != null ? "good" : undefined} />
        <Kpi label="Collected on a promise (MTD)" value={money(T.collected_on_promise_mtd)} foot={`of ${compact(T.collected_mtd)} collected this month`} />
      </Kpis>

      <SectLabel>Top {topN}</SectLabel>
      <Card title={`Top ${topN} customers by past due`} testId="cfo-top-pastdue"
        sub="Each bar is split by how overdue it is. Click a bar for the customer; the table below lists the same customers."
        actions={<TopNPicker id="cfo-top-n" />}>
        {topPastRows.length ? <>
          <StackedHBars rows={topPastRows} parts={pastParts} totalKey="past_due" top={10} onPick={custDrill} />
          <div className="mt-3"><DataGrid rows={topPastRows.slice(0, topN)} columns={topPastCols} label="Customer" rank onRowClick={custDrill}
            testId="cfo-top-pastdue-grid" height={Math.min(topN, topPastRows.length) > 12 ? 480 : "auto"} /></div>
        </> : <Empty>No customer has anything past due.</Empty>}
      </Card>
      <Card title={`Top ${topN} ${Gs} by open disputes, by reason`} testId="cfo-top-disputes"
        sub={`Each bar is split by dispute reason with its value; the table gives every reason's amount for each ${G.toLowerCase()}.`}
        actions={<TopNPicker />}>
        {topDispRows.length ? <>
          <StackedHBars rows={topDispRows} parts={dispParts} totalKey="deductions" top={10} onPick={(row) => setPicked(row.name)} />
          <div className="mt-3"><DataGrid rows={topDispRows.slice(0, topN)} columns={dispCols} label={G} rank testId="cfo-top-disputes-grid"
            height={Math.min(topN, topDispRows.length) > 12 ? 480 : "auto"} /></div>
        </> : <Empty>No open disputes.</Empty>}
      </Card>

      <SectLabel>{G} by customer</SectLabel>
      <TableCard title={`${mLabel} by ${G.toLowerCase()}`} sub={`Click a bar to see that ${G.toLowerCase()}'s customers. The table has every figure.`}
        table={{ rows: groups.map(({ customers, reasons, ptp_by_bucket, ...r }) => ({ ...r, customers: r.customer_count })),
          label: G, columns: [...FULL, col("customers", "Customers", "int")] }}>
        <Grid2>
          <div><SubH>{mLabel} by {G.toLowerCase()}</SubH>
            <HBars rows={groups} value={measure} top={14} onPick={(row) => setPicked(row.name)} /></div>
          <div><SubH>{sel ? <>{mLabel} by customer · <b>{sel.name}</b></> : "—"}</SubH>
            <HBars rows={selCust} value={measure} top={14} onPick={custDrill} /></div>
        </Grid2>
      </TableCard>
      {sel && (
        <Card title={`${sel.name} · customers`} testId="cfo-customers"
          sub={`${num(sel.customer_count)} customers · ${money(sel.open)} AR · ${money(sel.past_due)} past due · ${money(sel.deductions)} in disputes · ${money(sel.ptp)} promised. Click a row for the customer.`}>
          <DataGrid rows={selCust} columns={FULL} label="Customer" rank onRowClick={custDrill} height={selCust.length > 12 ? 480 : "auto"} />
          <Grid2>
            <div className="mt-4"><SubH>Open disputes by reason</SubH>
              {sel.reasons.some((r: any) => r.deductions > 0.004) ? <HBars rows={sel.reasons.filter((r: any) => r.deductions > 0.004).sort((a: any, b: any) => b.deductions - a.deductions)} value="deductions" top={8} />
                : <Empty>No disputes.</Empty>}</div>
            <div className="mt-4"><SubH>Promises to pay by aging bucket</SubH>
              {Object.keys(sel.ptp_by_bucket).length
                ? <SplitBar items={orderBuckets(Object.keys(sel.ptp_by_bucket)).map((b) => ({ label: b, amount: sel.ptp_by_bucket[b] }))} colorFn={bucketColor} />
                : <Empty>No open promises.</Empty>}</div>
          </Grid2>
        </Card>
      )}

      <SectLabel>Disputes</SectLabel>
      <Grid2>
        <TableCard title={`Disputes by ${G.toLowerCase()} and reason`} sub="Open disputes split by reason, with what was resolved this month."
          table={{ rows: dispRows, label: G, columns: dispCols }}>
          <DataGrid rows={dispRows} columns={dispCols.slice(0, Math.min(dispCols.length, 6))} label={G} testId="cfo-disputes" height={dispRows.length > 10 ? 420 : "auto"} />
        </TableCard>
        <TableCard title="Customers with the most in dispute" sub="Open disputes now, resolved this month, and the change since the month start."
          table={{ rows: custDisp, label: "Customer", columns: [...FULL, ...VS] }}>
          <HBars rows={custDisp} value="deductions" top={12} onPick={custDrill} />
        </TableCard>
      </Grid2>

      <SectLabel>Promises to pay</SectLabel>
      <Grid2>
        <TableCard title={`Promises by ${G.toLowerCase()} and aging bucket`}
          sub={`What is promised now, by bucket, and how much of the month-start promises has been paid ${since}.`}
          table={{ rows: ptpRows, label: G, columns: ptpCols }}>
          <DataGrid rows={ptpRows} columns={[col("ptp", "Promised"), col("promised_open", "At month start"), col("promise_kept_pct", "Kept %", "pct"), col("collected_on_promise_mtd", "Paid on promise (MTD)")]}
            label={G} testId="cfo-ptp" height={ptpRows.length > 10 ? 420 : "auto"} />
        </TableCard>
        <TableCard title="Customers' promises" sub="Open promises, promises at month start and how many were kept. Click a bar for the customer."
          table={{ rows: custPtp, label: "Customer", columns: [col("ptp", "Promised to pay"), col("ptp_current", "Not yet due"), col("ptp_past_due", "On past-due items"),
            col("ptp_items", "Promises", "int"), col("promised_open", "Promised at month start"), col("promised_kept", "…paid since"), col("promise_kept_pct", "Kept %", "pct"),
            col("collected_on_promise_mtd", "Collected on a promise (MTD)"), col("ptp_vs_start", "PTP vs month start", "delta")] }}>
          <HBars rows={custPtp.filter((c: any) => c.ptp > 0.004).sort((a: any, b: any) => b.ptp - a.ptp)} value="ptp" top={12} onPick={custDrill} />
        </TableCard>
      </Grid2>

      <SectLabel>Customer trends</SectLabel>
      <TableCard title={`Biggest customers · ${TREND.find(([k]) => k === trendKey)![1].toLowerCase()} by day`}
        sub="The six largest customers by AR, over the last month of uploads."
        table={{ rows: D.customers, label: "Customer", columns: [...SHORT, ...VS] }}>
        <div className="mb-2"><Seg options={TREND} value={trendKey} onChange={setTrendKey} /></div>
        {D.trend.dates.length > 1 ? <LineChart points={trend.points} series={trend.series} dated height={280} />
          : <Empty>Trends appear once there are two or more days of uploads.</Empty>}
      </TableCard>
      {D.month_start ? (
        <Grid2>
          <Card title="Past due · biggest risers since month start"><DivBars rows={D.movers.past_due_up} value="past_due_vs_start" goodDown top={10} /></Card>
          <Card title="Past due · biggest improvements since month start"><DivBars rows={D.movers.past_due_down} value="past_due_vs_start" goodDown top={10} /></Card>
          <Card title="Disputes · biggest increases since month start"><DivBars rows={D.movers.deductions_up} value="deductions_vs_start" goodDown top={10} /></Card>
          <Card title="New promises since month start"><DivBars rows={D.movers.ptp_up} value="ptp_vs_start" top={10} /></Card>
        </Grid2>
      ) : <Card><p className="muted">Movers since the month start appear from the month's second upload.</p></Card>}
      <Card title="All customers" sub={`Every figure per customer, and the change since the month start. ${signedText(D.customers.reduce((t: number, c: any) => t + (c.past_due_vs_start || 0), 0))} past due across the listed customers ${since}.`}>
        <DataGrid rows={D.customers} columns={[...SHORT, ...VS]} label="Customer" rank onRowClick={custDrill} testId="cfo-all-customers" height={D.customers.length > 12 ? 520 : "auto"} />
      </Card>
    </div>
  );
}
