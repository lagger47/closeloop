import { useApp } from "../lib/store";
import { dimDrill } from "../lib/drills";
import { monthLabel, SERIES } from "../lib/format";
import { HBars } from "../charts/charts";
import { Card, Grid2, openDrill } from "../components/ui";
import { DataGrid, col } from "../components/DataGrid";

export function CustomersPage() {
  const r = useApp((s) => s.report);
  const rows: any[] = r.customers || [];
  const mon = monthLabel((r.team && r.team.month) || (r.as_of || "").slice(0, 7));
  const columns = [col("open", "Total AR"), col("past_due", "Past due"), col("pastdue_pct", "Past due %", "pct"),
    col("collected", "Collected (day)"), col("collected_mtd", `Collected (MTD ${mon})`), col("collected_pastdue_mtd", "Collected past due (MTD)"),
    col("deductions", "Deductions"), col("ptp", "Promised to pay"), col("accounts", "Open items", "int")];
  const pick = (row: any) => openDrill(dimDrill(row, "customer"));
  return (
    <div className="page">
      <Grid2>
        <Card title="Top customers by AR"><HBars rows={rows} top={10} onPick={pick} /></Card>
        <Card title="Top customers by past due"><HBars rows={rows.slice().sort((a, b) => b.past_due - a.past_due)} value="past_due" top={10} color={SERIES[5]} onPick={pick} /></Card>
      </Grid2>
      <Card title="All customers" actions={<span className="muted text-xs">{rows.length} shown · click a row for detail</span>}>
        <DataGrid rows={rows} columns={columns} label="Customer" rank onRowClick={pick} height={rows.length > 15 ? 620 : "auto"} testId="customers-grid" />
      </Card>
    </div>
  );
}
