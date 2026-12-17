import { useLeaders, dimDrill } from "../lib/drills";
import { exportXlsx } from "../lib/store";
import { money, compact, num, monthLabel, C } from "../lib/format";
import { HBars, LineChart } from "../charts/charts";
import { Card, Kpi, Kpis, Grid2, Loading, ErrorNote, PageHead, SectLabel, SubH, TableCard, openDrill } from "../components/ui";
import { col } from "../components/DataGrid";
import { COLS_DISP_GROUP, COLS_REASON_FULL } from "../lib/columns";
import { pctOrDash } from "../components/Ptp";

export function DisputesPage() {
  const { data: L, error } = useLeaders();
  if (error) return <ErrorNote msg={error} />;
  if (!L) return <Loading what="disputes" />;
  const D = L.disputes || {}, k = D.kpis || {};
  const mon = monthLabel((L.month || {}).month || (L.as_of || "").slice(0, 7));
  const analysts: any[] = D.analysts || [];
  const dims: any[] = D.dims || [];
  const openB = (D.open_by_bucket || []).map((b: any) => ({ ...b, name: b.bucket }));
  const reasons: any[] = D.reasons || [];
  const customers: any[] = D.customers || [];
  const pick = (dim: string) => (row: any) => openDrill(dimDrill(row, dim));
  return (
    <div className="page">
      <PageHead onExport={exportXlsx} exportLabel="Export the disputes report ›">
        Deductions in <b>{mon}</b> · {num(k.days || 0)} day(s) uploaded · as of <b>{(L.period_labels || {})[L.as_of] || L.as_of}</b>
      </PageHead>
      <Kpis>
        <Kpi label="Resolved this month" value={money(k.resolved_mtd || 0)} foot={`${compact(k.resolved || 0)} today`} />
        <Kpi label="% of deductions resolved" value={pctOrDash(k.resolved_pct_mtd)} foot="resolved ÷ (resolved + still open)" />
        <Kpi label="Still open" value={money(k.deductions || 0)} foot={`${num(k.items || 0)} items · ${num(k.customers || 0)} customers`} />
        <Kpi label="New this month" value={money(k.new_mtd || 0)} foot="raised since month start" />
        <Kpi label="Open at month start" value={money(k.opening || 0)} />
      </Kpis>
      <Grid2>
        <Card title="Deductions resolved and still open, by day">
          <LineChart points={D.days || []} dated series={[{ key: "deductions_resolved_mtd", label: "Resolved (MTD)", color: C.collect }, { key: "deductions", label: "Still open", color: C.pastdue }]} />
        </Card>
        <TableCard title="How old the open deductions are" sub="Open deductions by aging bucket. Click for the table."
          table={{ rows: openB, label: "Aging bucket", columns: [col("amount", "Still open"), col("share", "Share", "pct")] }}>
          <HBars rows={openB} value="amount" top={10} color={C.pastdue} />
        </TableCard>
      </Grid2>
      {analysts.length > 0 && <>
        <SectLabel>Dispute analysts — ranked by % of deductions resolved this month</SectLabel>
        <TableCard title="Dispute analysts" sub="Resolved this month ÷ (resolved this month + still open). Click for the full table."
          table={{ rows: analysts, label: "Dispute analyst", columns: COLS_DISP_GROUP, rank: true }}>
          <Grid2>
            <div><SubH>% resolved this month</SubH><HBars rows={analysts} value="deductions_resolved_pct_mtd" fmt={(v) => pctOrDash(v)} top={12} color={C.collect} onPick={pick("dispute_analyst")} /></div>
            <div><SubH>Still open</SubH><HBars rows={analysts} value="deductions" top={12} color={C.pastdue} onPick={pick("dispute_analyst")} /></div>
          </Grid2>
        </TableCard>
      </>}
      {reasons.length > 0 && (
        <TableCard title="By deduction reason" sub={D.has_reason ? "What kind of deductions were cleared and what is still open. Click for the table."
          : "Map the reason / deduction code column under Columns & rules to split this by reason."}
          table={{ rows: reasons, label: "Deduction reason", columns: COLS_REASON_FULL }}>
          <Grid2>
            <div><SubH>Resolved this month</SubH><HBars rows={reasons} value="deductions_resolved_mtd" top={10} color={C.collect} /></div>
            <div><SubH>Still open</SubH><HBars rows={reasons.slice().sort((a, b) => b.deductions - a.deductions)} value="deductions" top={10} color={C.pastdue} /></div>
          </Grid2>
        </TableCard>
      )}
      {Array.from({ length: Math.ceil(dims.length / 2) }).map((_, i) => (
        <Grid2 key={i}>{dims.slice(i * 2, i * 2 + 2).map((d) => (
          <TableCard key={d.key} title={`Deductions by ${d.label.toLowerCase()}`} sub="Cleared this month and still open. Click for the full table."
            table={{ rows: d.rows, label: d.label, columns: COLS_DISP_GROUP, rank: true }}>
            <SubH>Resolved this month</SubH>
            <HBars rows={d.rows} value="deductions_resolved_mtd" top={10} color={C.collect} onPick={pick(d.key)} />
          </TableCard>))}
        </Grid2>
      ))}
      <TableCard title="Customers with the most deductions" sub="Top 15 by resolved this month, then still open. Click for the table."
        table={{ rows: customers, label: "Customer", columns: COLS_DISP_GROUP, rank: true }}>
        <Grid2>
          <div><SubH>Resolved this month</SubH><HBars rows={customers.filter((c) => c.deductions_resolved_mtd > 0)} value="deductions_resolved_mtd" top={10} color={C.collect} onPick={pick("customer")} /></div>
          <div><SubH>Still open</SubH><HBars rows={customers.filter((c) => c.deductions > 0).sort((a, b) => b.deductions - a.deductions)} value="deductions" top={10} color={C.pastdue} onPick={pick("customer")} /></div>
        </Grid2>
      </TableCard>
    </div>
  );
}
