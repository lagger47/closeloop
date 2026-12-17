import { useState } from "react";
import { ChevronLeft, Medal } from "lucide-react";
import { useApp } from "../lib/store";
import { getJSON, sendJSON, qs } from "../lib/api";
import { useFetch, dimDrill, dayDrill } from "../lib/drills";
import { money, compact, pct, num, monthLabel, C } from "../lib/format";
import { HBars, LineChart, StackedDaily, AgingBar, Ring, RateBar, AttBar } from "../charts/charts";
import { Card, Kpi, Kpis, Grid2, Loading, ErrorNote, SectLabel, Seg, Btn, openDrill, cx } from "../components/ui";
import { DataGrid, col, type Col } from "../components/DataGrid";

const ANALYST_DIMS = ["credit_analyst", "dispute_analyst", "analyst", "team", "leader"];

function curBaseline(rep?: any) {
  const s = useApp.getState();
  return Object.assign({ basis: "open", pct: 0.1, overrides: {} }, (rep && rep.baseline) || (s.report && s.report.baseline) || (s.meta && s.meta.default_baseline) || {});
}
async function saveBaseline(patch: any, rep?: any) {
  const s = useApp.getState();
  const base = { ...curBaseline(rep), ...patch };
  base.overrides = patch.overrides != null ? patch.overrides : curBaseline(rep).overrides || {};
  try {
    await sendJSON(`/api/workspaces/${s.ws.id}`, "PATCH", { settings: { baseline: base } });
    await s.loadReport();
    s.toast("Baseline updated", "good");
  } catch (e) { s.toast((e as Error).message, "err"); }
}

function BaselineCard({ base, dimLbl, example }: { base: any; dimLbl: string; example: string }) {
  const meta = useApp((s) => s.meta);
  const [rate, setRate] = useState((base.pct * 100).toFixed(1));
  const bases: [string, string][] = (meta.baseline_bases || [{ key: "open", label: "Total AR" }, { key: "past_due", label: "Past due" }]).map((b: any) => [b.key, b.label]);
  return (
    <Card title="Performance baseline" sub={`Each ${dimLbl.toLowerCase()}'s daily target is a share of their portfolio, so performance is judged against book size — not absolute cash. Click anyone to set a custom target.`}>
      <div className="flex flex-wrap items-center gap-4">
        <label className="field inline"><span>Target = % of</span><Seg options={bases} value={base.basis} onChange={(v) => saveBaseline({ basis: v })} /></label>
        <label className="field inline"><span>Rate</span>
          <input id="bl-pct" type="number" min={0} max={100} step={0.5} className="w-24" value={rate} onChange={(e) => setRate(e.target.value)}
            onBlur={() => saveBaseline({ pct: Math.max(0, parseFloat(rate) || 0) / 100 })}
            onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }} /><span>%</span></label>
        <span className="muted text-[13px]" id="bl-eg">{example}</span>
      </div>
    </Card>
  );
}

export function AnalystsPage() {
  const analyst = useApp((s) => s.analyst);
  return analyst ? <AnalystDetail name={analyst} /> : <Contest />;
}

function Contest() {
  const { ws, asOf, filters, rev, analystDim, meta, dimLabel, set } = useApp();
  const { data: rep, error } = useFetch(() => getJSON(`/api/workspaces/${ws.id}/report${qs({ dimension: analystDim, as_of: asOf, filters: filters.length ? filters : null })}`),
    [ws.id, rev, analystDim]);
  if (error) return <ErrorNote msg={error} />;
  if (!rep) return <Loading what="analysts" />;
  const base = rep.baseline || curBaseline(rep);
  const dimLbl = rep.dim_label || dimLabel(analystDim);
  const dispute = analystDim === "dispute_analyst";
  /* Ranking is month to date and relative to the portfolio, so a small book can out-rank a big one:
     credit analysts: past due collected this month ÷ Total AR at month start;
     dispute analysts: deductions resolved this month ÷ (resolved this month + still open). */
  const rateKey = dispute ? "deductions_resolved_pct_mtd" : "pastdue_collected_pct_mtd";
  const amtKey = dispute ? "deductions_resolved_mtd" : "collected_pastdue_mtd";
  const rows: any[] = rep.rows.slice().sort((a: any, b: any) => Number(a[rateKey] == null) - Number(b[rateKey] == null)
    || (b[rateKey] || 0) - (a[rateKey] || 0) || (b[amtKey] || 0) - (a[amtKey] || 0));
  const mon = monthLabel((rep.team && rep.team.month) || (rep.as_of || "").slice(0, 7));
  const dims = ANALYST_DIMS.filter((k) => (meta.dimensions || []).some((d: any) => d.key === k));
  const showPtp = !!rep.has_ptp && analystDim === "credit_analyst";
  const open = (name: string) => set({ analyst: name });
  const pick = (row: any) => openDrill(dimDrill(row, analystDim));
  const rateCol = col(rateKey, dispute ? "% of deductions resolved (MTD)" : "% of portfolio collected from past due (MTD)", "pct",
    { render: (r) => <RateBar value={r[rateKey]} />, width: 200, flex: 1.6 });
  const columns: Col[] = dispute
    ? [rateCol, col("deductions_resolved_mtd", `Resolved (MTD ${mon})`), col("deductions_resolved", "Resolved (day)"), col("deductions", "Deductions still open"), col("customers", "Customers", "int")]
    : [rateCol, col("collected_pastdue_mtd", `Collected past due (MTD ${mon})`), col("opening_open", "Portfolio at month start"), col("open", "Collectible AR"),
      col("past_due", "Past due"), col("collected_mtd", "Collected (MTD)"), col("collected", "Collected (day)"), col("collected_pastdue", "Collected past due (day)"),
      col("target", "Baseline target (day)"), ...(showPtp ? [col("ptp", "Set to pay")] : [])];
  const eg = rows[0] && !dispute ? `e.g. ${rows[0].name}: ${pct(base.pct)} × ${compact(base.basis === "past_due" ? rows[0].past_due : rows[0].open)} = ${compact(rows[0].target)}/day` : "";
  const medal = ["#d4a017", "#9aa4ad", "#b87333"];
  return (
    <div className="page">
      <div className="flex flex-wrap gap-2">
        {dims.map((k) => <button key={k} className={cx("pill", k === analystDim && "on")} data-adim={k} onClick={() => set({ analystDim: k })}>{dimLabel(k)}</button>)}
      </div>
      {!dispute && <BaselineCard key={`${base.basis}-${base.pct}`} base={base} dimLbl={dimLbl} example={eg} />}
      <SectLabel>{dispute ? "Deductions contest" : "Collections contest"} · month to date, {mon} · as of {rep.period_label || rep.as_of}</SectLabel>
      <p className="rank-note">{dispute
        ? <>Ranked by <b>% of deductions resolved this month</b> = deductions resolved in {mon} ÷ (resolved in {mon} + still open). Cash collected doesn't count here — a dispute analyst's job is clearing deductions.</>
        : <>Ranked by <b>% of portfolio collected from past due this month</b> = past due collected in {mon} ÷ the analyst's Total AR at the start of the month. A $50M book that collects $20M (40%) ranks above a $100M book that collects $20M (20%).</>}</p>
      <div className="grid gap-3 sm:grid-cols-3">
        {rows.slice(0, 3).map((r, i) => (
          <button key={r.name} className="podium" data-open={r.name} onClick={() => open(r.name)}>
            <div className="flex items-center gap-2"><Medal size={20} style={{ color: medal[i] }} /><span className="text-xs font-semibold text-[var(--muted)]">#{i + 1}</span></div>
            <div className="mt-1 truncate text-[15px] font-semibold">{r.name}</div>
            <div className="mt-1 text-2xl font-bold tabular-nums">{r[rateKey] == null ? "—" : pct(r[rateKey])}</div>
            {dispute
              ? <div className="muted text-xs">{compact(r.deductions_resolved_mtd || 0)} resolved · {compact(r.deductions || 0)} still open</div>
              : <><div className="muted text-xs">{compact(r.collected_pastdue_mtd || 0)} past due collected (MTD)</div>
                <div className="muted text-xs">{compact(r.opening_open || 0)} portfolio at month start</div></>}
          </button>
        ))}
      </div>
      <Grid2>
        {dispute ? <>
          <Card title="% of deductions resolved this month"><HBars rows={rows} value={rateKey} fmt={(v) => pct(v)} color={C.collect} onPick={pick} /></Card>
          <Card title="Deductions resolved (MTD)"><HBars rows={rows.slice().sort((a, b) => (b.deductions_resolved_mtd || 0) - (a.deductions_resolved_mtd || 0))} value="deductions_resolved_mtd" onPick={pick} /></Card>
        </> : <>
          <Card title="% of portfolio collected from past due this month"><HBars rows={rows} value={rateKey} fmt={(v) => pct(v)} color={C.collect} onPick={pick} /></Card>
          <Card title="Portfolio at month start (book size)"><HBars rows={rows.slice().sort((a, b) => (b.opening_open || 0) - (a.opening_open || 0))} value="opening_open" onPick={pick} /></Card>
        </>}
      </Grid2>
      <Card title="Leaderboard" sub="Click anyone for their daily collections, aging and customers.">
        <DataGrid rows={rows} columns={columns} label={dimLbl} rank onRowClick={(r) => open(r.name)} testId="leaderboard"
          height={rows.length > 15 ? 600 : "auto"} />
      </Card>
    </div>
  );
}

function AnalystDetail({ name }: { name: string }) {
  const { ws, asOf, rev, analystDim, set, toast } = useApp();
  const { data: d, error } = useFetch(() => getJSON(`/api/workspaces/${ws.id}/analyst${qs({ name, dimension: analystDim, as_of: asOf })}`), [ws.id, rev, name, analystDim]);
  const [ov, setOv] = useState<string | null>(null);
  if (error) { toast(error, "err"); set({ analyst: null }); return null; }
  if (!d) return <Loading what={name} />;
  const s = d.summary, base = d.baseline || curBaseline();
  const cur = (base.overrides || {})[name];
  const daily: any[] = d.daily;
  const pickDay = (p: any, i: number) => openDrill(dayDrill(p, i, daily));
  const lbl = (x: string) => (d.period_labels && d.period_labels[x]) || x;
  const saveOv = (v: number | null) => {
    const overrides = { ...(base.overrides || {}) };
    if (v == null || Number.isNaN(v)) delete overrides[name]; else overrides[name] = v;
    saveBaseline({ overrides });
  };
  return (
    <div className="page">
      <div className="flex flex-wrap items-center gap-3">
        <Btn size="sm" id="an-back" onClick={() => set({ analyst: null })}><ChevronLeft size={15} /> All analysts</Btn>
        <div><h2 className="text-xl font-bold">{name}</h2><span className="muted text-[13px]">{d.dim_label} · as of {lbl(d.as_of)}</span></div>
      </div>
      <div className="grid gap-4 lg:grid-cols-[200px_1fr]">
        <Card className="grid place-items-center"><Ring value={s.attainment || 0} label="Attainment" sub="collected ÷ target" /></Card>
        <Kpis>
          <Kpi label="Collectible AR" value={money(s.open)} foot={`${num(s.customers)} customers · ${num(s.accounts)} items`} />
          <Kpi label="Past due" value={money(s.past_due)} foot={<span className={s.pastdue_pct > 0.2 ? "font-semibold text-[var(--bad)]" : "font-semibold text-[var(--good)]"}>{pct(s.pastdue_pct)}</span>} />
          <Kpi label="Collected (day)" value={money(s.collected)} foot={`${compact(s.collected_pastdue)} past due`} />
          <Kpi label="Baseline target" value={money(s.target)} foot={cur != null ? "custom" : `${pct(base.pct)} of ${base.basis === "past_due" ? "past due" : "AR"}`} />
          <Kpi label="Deductions open" value={money(s.deductions)} foot={`${compact(s.deductions_resolved)} resolved`} />
          <Kpi label="Credit memos" value={money(s.credits)} />
        </Kpis>
      </div>
      <Card title="Custom target" sub={`Override the baseline for ${name} with a fixed daily collection target.`}>
        <div className="flex flex-wrap items-center gap-3">
          <label className="field inline"><span>Daily target</span>
            <input id="ov-val" type="number" min={0} step={1000} placeholder={String(Math.round(s.target))}
              value={ov ?? (cur != null ? String(Math.round(cur)) : "")} onChange={(e) => setOv(e.target.value)} /></label>
          <Btn size="sm" variant="primary" id="ov-save" onClick={() => saveOv(ov == null || ov === "" ? null : parseFloat(ov))}>Set target</Btn>
          {cur != null && <Btn size="sm" id="ov-clear" onClick={() => saveOv(null)}>Reset to baseline</Btn>}
        </div>
      </Card>
      <Card title="Daily collections by aging bucket" actions={<span className="muted text-xs">which bucket the cash came from, each day</span>}>
        <StackedDaily points={daily} buckets={d.buckets} onPick={pickDay} />
      </Card>
      <Grid2>
        <Card title="Collected vs baseline by day"><LineChart points={daily} onPick={pickDay}
          series={[{ key: "collected", label: "Collected", color: C.collect }, { key: "target", label: "Target", color: C.target, dash: true }]} /></Card>
        <Card title="Open AR & past due by day"><LineChart points={daily} onPick={pickDay}
          series={[{ key: "open", label: "Open AR", color: C.ar }, { key: "past_due", label: "Past due", color: C.pastdue }]} /></Card>
      </Grid2>
      <Grid2>
        <Card title="Current book by aging bucket"><AgingBar aging={d.aging} /></Card>
        <Card title="Customers" actions={<span className="muted text-xs">{d.customers.length} shown</span>}>
          <DataGrid rows={d.customers} label="Customer" height={d.customers.length > 8 ? 340 : "auto"}
            columns={[col("open", "Open AR"), col("past_due", "Past due"), col("pastdue_pct", "Past due %", "pct"), col("collected", "Collected"), col("deductions", "Deductions"), col("accounts", "Open items", "int")]} />
        </Card>
      </Grid2>
      <Card title="Day-by-day detail">
        <DataGrid rows={daily.slice().reverse().map((p) => ({ ...p, date_label: lbl(p.date) }))}
          columns={[col("date_label", "Date", "text", { pinned: true }), col("collected", "Collected"), col("target", "Target"),
            col("attainment", "Attainment", "pct", { render: (r) => <AttBar value={r.attainment} /> }), col("open", "Open AR"), col("past_due", "Past due")]}
          height={daily.length > 14 ? 520 : "auto"} />
      </Card>
    </div>
  );
}
