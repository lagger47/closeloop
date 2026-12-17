import { useMemo } from "react";
import { AlertTriangle, TrendingUp, Target, ChevronRight } from "lucide-react";
import { useApp } from "../lib/store";
import { getJSON, qs } from "../lib/api";
import { useFetch, dimDrill, dayDrill, moveDrill } from "../lib/drills";
import { money, moneyExact, compact, pct, num, monthLabel, C } from "../lib/format";
import { HBars, LineChart, StackedDaily, Waterfall, SplitBar, AgingBar, Empty } from "../charts/charts";
import { Card, Kpi, Kpis, SectLabel, Grid2, SubH, TableCard, LinkBtn, openDrill, cx, Delta } from "../components/ui";
import { col } from "../components/DataGrid";
import { PtpBucketBlock } from "../components/Ptp";

const tone = (t: string) => (t === "good" || t === "bad" || t === "warn" ? t : "");

function Insights({ r }: { r: any }) {
  const ins = r.insights;
  if (!ins || !ins.narrative) return null;
  const ratios = ins.ratios || {};
  const tiles: [string, string][] = [
    ["Past due", ratios.pastdue_pct != null ? pct(ratios.pastdue_pct) : "—"],
    ["Collections attainment", ratios.attainment != null ? pct(ratios.attainment) : "—"],
    ["Top-5 concentration", ratios.top5_pct != null ? pct(ratios.top5_pct) : "—"],
    ["Deductions cleared", ratios.resolved_pct != null ? pct(ratios.resolved_pct) : "—"],
  ];
  return (
    <div className="exec" data-testid="exec-summary">
      <div className="text-[16px] font-semibold leading-snug">{ins.narrative.headline}</div>
      <ul className="mt-2">{ins.narrative.bullets.map((b: any, i: number) => <li key={i} className={cx("ins", tone(b.tone))}>{b.text}</li>)}</ul>
      <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
        {tiles.map(([l, v]) => <div key={l} className="ratio"><div className="text-xs text-[var(--muted)]">{l}</div><b className="text-[15px]">{v}</b></div>)}
      </div>
    </div>
  );
}

function Recon({ rec }: { rec: any }) {
  if (!rec) return null;
  const Line = ({ x }: { x: any }) => (
    <div className="flex items-center justify-between gap-3 py-1 text-[13px]">
      <span>{x.label}</span><span className="ml-auto font-semibold tabular-nums">{moneyExact(x.amount)}</span>
      <span className="w-24 text-right text-xs text-[var(--muted)]">{num(x.rows)} rows</span></div>
  );
  const book = rec.types.filter((x: any) => x.in_book), non = rec.types.filter((x: any) => !x.in_book);
  return (
    <details className="card" data-testid="recon">
      <summary className="flex cursor-pointer flex-wrap items-center justify-between gap-2">
        <span className="font-semibold">How Total AR ties to your Amount column</span>
        <span className="text-[13px] text-[var(--muted)]">Amount column {moneyExact(rec.amount_total)} · Total AR {moneyExact(rec.book)}</span>
      </summary>
      <div className="mt-3 grid gap-4 md:grid-cols-2">
        <div><SubH>Counted in Total AR</SubH>{book.map((x: any) => <Line key={x.label} x={x} />)}</div>
        {non.length > 0 && <div><SubH>Excluded from Total AR (reported separately)</SubH>{non.map((x: any) => <Line key={x.label} x={x} />)}</div>}
      </div>
      <p className="muted mt-3 text-[12.5px]">This is the figure you get summing the Amount column in your file ({num(rec.total_rows)} rows: {moneyExact(rec.amount_total)}). <b>Total AR</b> counts only the collectible <b>invoice</b> rows; credit memos and deductions are negative lines that net out here. Fix a misclassified type under <b>Columns &amp; rules</b>.</p>
    </details>
  );
}

function Attention({ risk }: { risk: any }) {
  if (!risk) return null;
  const items: React.ReactNode[] = [];
  (risk.rising_pastdue || []).slice(0, 5).forEach((m: any, i: number) => items.push(
    <li key={"r" + i} className="flex items-baseline gap-2"><span className="shrink-0 font-semibold text-[var(--bad)]">▲ {compact(m.d_past)}</span><b>{m.name}</b><span className="muted text-xs">past due now {compact(m.past_due)}</span></li>));
  (risk.off_target || []).slice(0, 3).forEach((m: any, i: number) => items.push(
    <li key={"o" + i} className="flex items-baseline gap-2"><span className="shrink-0 font-semibold text-[var(--warn)]"><Target size={12} className="inline" /> {m.attainment != null ? pct(m.attainment) : "—"}</span><b>{m.name}</b><span className="muted text-xs">below collections target</span></li>));
  (risk.flags || []).forEach((f: any, i: number) => items.push(<li key={"f" + i} className="flex gap-2"><AlertTriangle size={14} className="mt-0.5 shrink-0 text-[var(--warn)]" />{f.text}</li>));
  return (
    <Card title="Needs attention" actions={<span className="muted text-xs">what to chase today</span>}>
      {items.length ? <ul className="space-y-2 text-[13.5px]">{items}</ul> : <Empty>Nothing flagged today — past due steady and analysts on target.</Empty>}
    </Card>
  );
}

function PtpCard({ r }: { r: any }) {
  const dimension = useApp((s) => s.dimension), dimLabel = useApp((s) => s.dimLabel);
  if (!r.has_ptp) return null;
  const t = r.team, items = r.ptp_items || [];
  if (!(t.ptp > 0) && !items.length) {
    return <Card title="Promise to pay" actions={<span className="muted text-xs">from the status column</span>}>
      <Empty>No open promises to pay right now. When a collector marks an item “Set to pay”, “PTP”, etc., it shows here.</Empty></Card>;
  }
  const byDim = (r.rows || []).filter((x: any) => x.ptp > 0).sort((a: any, b: any) => b.ptp - a.ptp);
  const byCust = (r.customers || []).filter((x: any) => x.ptp > 0).sort((a: any, b: any) => b.ptp - a.ptp);
  return (
    <TableCard className="ptp-card" plain="Promise to pay"
      title={<>Promise to pay <span className="ml-2 chip good">{money(t.ptp)} · {num(t.ptp_accounts)} account{t.ptp_accounts === 1 ? "" : "s"}</span></>}
      sub="What customers committed to pay — read from the status column. Click for every account."
      table={{ rows: items.map((it: any) => ({ ...it, name: it.customer || it.customer_no })), label: "Customer",
        columns: [col("credit_analyst", "Credit analyst", "text"), col("amount", "Promised"), col("aging_bucket", "Aging", "text"), col("status", "Status", "text")] }}>
      <div className="space-y-4">
        <PtpBucketBlock p={r.ptp} />
        <Grid2>
          <div><SubH>By {dimLabel(dimension)}</SubH><HBars rows={byDim} value="ptp" color={C.collect} top={6} onPick={(row) => openDrill(dimDrill(row, dimension))} /></div>
          <div><SubH>By customer</SubH><HBars rows={byCust} value="ptp" color={C.ar} top={6} onPick={(row) => openDrill(dimDrill(row, "customer"))} /></div>
        </Grid2>
      </div>
    </TableCard>
  );
}

function DimCard({ dim, title, color }: { dim: string; title: string; color: string }) {
  const { ws, asOf, filters, rev } = useApp();
  const go = () => { useApp.setState({ bdDim: dim }); useApp.getState().setTab("breakdown"); };
  const { data } = useFetch(() => getJSON(`/api/workspaces/${ws.id}/report${qs({ dimension: dim, as_of: asOf, filters: filters.length ? filters : null })}`), [ws.id, rev, dim]);
  return (
    <Card title={title} actions={<LinkBtn onClick={go}>Breakdown <ChevronRight size={14} /></LinkBtn>}>
      {data ? <HBars rows={data.rows} top={6} color={color} onPick={(row) => openDrill(dimDrill(row, dim))} /> : <div className="skeleton h-40" />}
    </Card>
  );
}

export function Overview() {
  const r = useApp((s) => s.report), setTab = useApp((s) => s.setTab), dimension = useApp((s) => s.dimension);
  const t = r.team, tp = r.trend.points;
  const prev = tp.length > 1 ? tp[tp.length - 2] : null;
  const mv = r.insights && r.insights.movement;
  const risk = r.insights && r.insights.risk;
  const cbb = useMemo(() => (r.collected_by_bucket || []).map((b: any) => ({ label: b.label, amount: b.amount })), [r]);
  const pickDay = (p: any, i: number) => openDrill(dayDrill(p, i, tp));
  return (
    <div className="page">
      {(r.notes || []).length > 0 && <div className="flex flex-wrap gap-2">{r.notes.map((n: string) => <span key={n} className="chip warn">{n}</span>)}</div>}
      <Insights r={r} />
      <Kpis>
        <Kpi label="Total AR" value={money(t.open)} foot={<><Delta v={prev ? t.open - prev.open : null} goodUp={false} /> {r.comparatives.prior && <span>vs {r.comparatives.prior}</span>}</>} />
        <Kpi label="Current" value={money(t.current)} />
        <Kpi label="Past due" value={money(t.past_due)} foot={<span className={t.pastdue_pct > 0.2 ? "font-semibold text-[var(--bad)]" : "font-semibold text-[var(--good)]"}>{pct(t.pastdue_pct)} of AR</span>} />
        <Kpi label="Collected (day)" value={money(t.collected)} foot={`${compact(t.collected_pastdue)} past due`} />
        <Kpi label="Collected (MTD)" value={money(t.collected_mtd || 0)} foot={`${compact(t.collected_pastdue_mtd || 0)} past due · ${monthLabel(t.month)} to date`} />
        <Kpi label="Baseline target" value={money(t.target)} foot={t.attainment != null ? <span className={t.attainment >= 1 ? "font-semibold text-[var(--good)]" : "font-semibold text-[var(--bad)]"}>{pct(t.attainment)} attained</span> : null} />
        <Kpi label="Deductions open" value={money(t.deductions)} foot={`${compact(t.deductions_resolved)} resolved today`} />
        {r.has_ptp && <Kpi label="Promised to pay" value={money(t.ptp)} foot={`${num(t.ptp_accounts)} item${t.ptp_accounts === 1 ? "" : "s"}${r.ptp ? ` · ${compact(r.ptp.current || 0)} not yet due · ${compact(r.ptp.past_due || 0)} past due` : ""}`} />}
        <Kpi label="Customers" value={num(t.customers)} foot={`${num(t.accounts)} open items`} />
        <Kpi label="Analysts" value={num(t.groups)} foot="in this book" />
      </Kpis>
      <Recon rec={r.reconciliation} />
      {(mv && mv.has_prior && mv.opening != null) || risk ? (
        <Grid2 even={false}>
          {mv && mv.has_prior && mv.opening != null
            ? <Card title="AR movement — opening to closing" actions={r.comparatives && <span className="muted text-xs">vs {r.comparatives.prior_label || r.comparatives.prior}</span>}>
                <Waterfall mv={mv} onPick={() => openDrill(moveDrill(mv))} /></Card>
            : <div />}
          <Attention risk={risk} />
        </Grid2>
      ) : null}
      <PtpCard r={r} />

      <SectLabel><TrendingUp size={13} className="mr-1 inline" />Trend over the last {tp.length} days</SectLabel>
      <Grid2>
        <Card title="AR & past due by day"><LineChart points={tp} onPick={pickDay}
          series={[{ key: "open", label: "Total AR", color: C.ar }, { key: "past_due", label: "Past due", color: C.pastdue }]} /></Card>
        <Card title="Collected vs baseline by day"><LineChart points={tp} onPick={pickDay}
          series={[{ key: "collected", label: "Collected", color: C.collect }, { key: "target", label: "Baseline target", color: C.target, dash: true }]} /></Card>
      </Grid2>
      <Card title="Daily collections by aging bucket" actions={<span className="muted text-xs">where the cash came from · click a day</span>}>
        <StackedDaily points={tp} buckets={r.buckets} onPick={pickDay} />
      </Card>

      <SectLabel>As of {r.period_label || r.as_of}</SectLabel>
      <Grid2>
        <Card title="Open AR by aging bucket"><AgingBar aging={r.aging} /></Card>
        <Card title="Today's collections by bucket">{cbb.length ? <SplitBar items={cbb} /> : <Empty>No collections recorded for this day.</Empty>}</Card>
      </Grid2>
      <Grid2>
        <DimCard dim="region" title="AR by region" color={C.ar} />
        <DimCard dim="bu" title="AR by business unit" color={C.collect} />
      </Grid2>
      <Grid2>
        <Card title="Top analysts by collectible AR" actions={<LinkBtn onClick={() => setTab("analysts")}>Contest <ChevronRight size={14} /></LinkBtn>}>
          <HBars rows={r.rows} top={8} onPick={(row) => openDrill(dimDrill(row, dimension))} /></Card>
        <Card title="Top customers by AR" actions={<LinkBtn onClick={() => setTab("customers")}>See all <ChevronRight size={14} /></LinkBtn>}>
          <HBars rows={r.customers} top={8} onPick={(row) => openDrill(dimDrill(row, "customer"))} /></Card>
      </Grid2>
    </div>
  );
}
