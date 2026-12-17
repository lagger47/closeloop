/* Export any on-screen table — exactly as shown (search, sort and column filters applied) — as CSV or a
   formatted Excel workbook, saved where the user picks (lib/save.ts). */
import type { GridApi } from "ag-grid-community";
import { useApp } from "./store";
import { saveBlob, fetchBlob, fileSafe } from "./save";

export type ExportCol = { key: string; label: string; kind?: string };
export type ExportDesc = { title: string; sub?: string; label?: string | null; columns: ExportCol[]; rows: any[] };

function visibleRows(desc: ExportDesc, grid: GridApi | null): any[] {
  if (!grid) return desc.rows;
  const out: any[] = [];
  grid.forEachNodeAfterFilterAndSort((n) => { if (n.data) out.push(n.data); });
  return out;
}

const csvCell = (v: unknown) => {
  if (v == null) return "";
  const s = typeof v === "number" ? String(Math.round(v * 100) / 100) : String(v);
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
};

export function tableCsv(desc: ExportDesc, rows: any[]): string {
  const cols = [...(desc.label ? [{ key: "name", label: desc.label }] : []), ...desc.columns];
  const lines = [cols.map((c) => csvCell(c.label)).join(",")];
  for (const r of rows) lines.push(cols.map((c) => csvCell(r[c.key])).join(","));
  return lines.join("\r\n");
}

export async function exportTable(desc: ExportDesc, grid: GridApi | null, kind: "csv" | "xlsx") {
  const toast = useApp.getState().toast;
  const name = fileSafe(desc.title || "table");
  const rows = visibleRows(desc, grid);
  try {
    if (kind === "csv") {
      await saveBlob(`${name}.csv`, new Blob(["\ufeff" + tableCsv(desc, rows)], { type: "text/csv;charset=utf-8" }), toast);
      return;
    }
    const { blob } = await fetchBlob("/api/table.xlsx", { title: name, subtitle: desc.sub || "", label: desc.label || null,
      columns: desc.columns.map((c) => ({ key: c.key, label: c.label, kind: c.kind || "money" })), rows });
    await saveBlob(`${name}.xlsx`, blob, toast);
  } catch (err) {
    toast(`Couldn't export the table: ${(err as Error).message}`, "bad", 8000);
  }
}
