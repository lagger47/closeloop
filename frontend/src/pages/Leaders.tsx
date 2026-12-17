import { useLeaders, dimDrill } from "../lib/drills";
import { exportXlsx } from "../lib/store";
import { useUI } from "../lib/theme";
import { monthLabel, C } from "../lib/format";
import { HBars } from "../charts/charts";
import { Card, Grid2, Loading, ErrorNote, PageHead, SectLabel, SubH, TableCard, TopNPicker, openDrill } from "../components/ui";
import { DataGrid, col } from "../components/DataGrid";
import { COLS_GENERAL, COLS_DISPUTE } from "../lib/columns";

function Section({ title, rows, dim }: { title: string; rows: any[]; dim: string }) {
  if (!rows || !rows.length) return null;
  const dispute = dim === "dispute_analyst";
  const pick = (row: any) => openDrill(dimDrill(row, dim));
  return (
    <>
      <SectLabel>{title}</SectLabel>
      <TableCard title={title} sub="Click for the full table — each figure against the last day and the month start, plus month to date."
        table={{ rows, label: title, columns: dispute ? COLS_DISPUTE : COLS_GENERAL }}>
        <Grid2>
          {dispute ? <>
            <div><SubH>Deductions resolved this month</SubH><HBars rows={rows} value="deductions_resolved_mtd" color={C.collect} onPick={pick} /></div>
            <div><SubH>Deductions still open</SubH><HBars rows={rows} value="deductions" onPick={pick} /></div>
          </> : <>
            <div><SubH>Collected month to date</SubH><HBars rows={rows} value="collected_mtd" color={C.collect} onPick={pick} /></div>
            <div><SubH>Total AR</SubH><HBars rows={rows} value="open" onPick={pick} /></div>
          </>}
        </Grid2>
      </TableCard>
    </>
  );
}

const REASON_COLS = [col("deduction_reason", "Deduction reason", "text"), col("resolved", "Resolved (day)"), col("resolved_mtd", "Resolved (MTD)")];
const DISP_REASON_COLS = [col("dispute_analyst", "Dispute analyst", "text"), ...REASON_COLS];

export function LeadersPage() {
  const { data: L, error } = useLeaders();
  const topN = useUI((s) => s.topN) ?? 5;
  if (error) return <ErrorNote msg={error} />;
  if (!L) return <Loading what="the leaders" />;
  return (
    <div className="page">
      <PageHead onExport={exportXlsx} exportLabel="Export all leader tables ›">
        Who is performing how, as of <b>{(L.period_labels || {})[L.as_of] || L.as_of}</b> · month to date in {monthLabel((L.team || {}).month || (L.as_of || "").slice(0, 7))}
      </PageHead>
      <SectLabel>Top {topN} customers</SectLabel>
      <Card actions={<TopNPicker fallback={5} />} title="Ranked by Total AR">
        <DataGrid rows={(L.customers_ranked || L.top_customers || []).slice(0, topN)} columns={COLS_GENERAL} label="Customer" rank testId="top-customers" /></Card>
      <Section title="Region" rows={L.regions} dim="region" />
      <Section title="Country" rows={L.countries} dim="country" />
      <Section title="Credit analyst" rows={L.credit_analysts} dim="credit_analyst" />
      <Section title="Dispute analyst" rows={L.dispute_analysts} dim="dispute_analyst" />
      <Section title="Plant" rows={L.plants} dim="plant" />
      {L.has_reason && <>
        <SectLabel>Deductions resolved by reason</SectLabel>
        <Card title="By reason code"><DataGrid rows={L.reasons || []} columns={REASON_COLS} /></Card>
        <Card title="By dispute analyst and reason"><DataGrid rows={L.dispute_reasons || []} columns={DISP_REASON_COLS} /></Card>
      </>}
    </div>
  );
}
