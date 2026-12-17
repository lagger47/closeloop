import { useMemo, useRef } from "react";
import { AgGridReact } from "ag-grid-react";
import { AllCommunityModule, ModuleRegistry, themeQuartz, colorSchemeDark, colorSchemeLight,
  type ColDef, type GridApi } from "ag-grid-community";
import { money, pct, num, signedText } from "../lib/format";
import { useUI } from "../lib/theme";
import { exportTable } from "../lib/tableExport";
import { Download } from "lucide-react";

ModuleRegistry.registerModules([AllCommunityModule]);

/* A column: [key, label, kind]. kind decides formatting, sorting and alignment. */
export type Kind = "money" | "delta" | "pct" | "int" | "text" | "date";
export type Col = { key: string; label: string; kind?: Kind; render?: (row: any) => React.ReactNode;
  width?: number; pinned?: boolean; editable?: boolean; flex?: number };
export const col = (key: string, label: string, kind: Kind = "money", extra: Partial<Col> = {}): Col => ({ key, label, kind, ...extra });
export const cols = (list: [string, string, Kind?][]) => list.map(([k, l, kind]) => col(k, l, kind || "money"));

function fmtValue(v: any, kind?: Kind): string {
  if (kind === "delta") return signedText(v);
  if (kind === "pct") return v == null ? "—" : pct(v);
  if (kind === "int") return num(v || 0);
  if (kind === "money") return money(v || 0);
  return v == null ? "" : String(v);
}

const baseTheme = themeQuartz.withParams({
  fontFamily: "inherit", fontSize: 13, headerFontSize: 12, headerFontWeight: 600,
  spacing: 6, rowHeight: 36, headerHeight: 38, wrapperBorderRadius: 10, borderRadius: 8,
  accentColor: "#257de0",
});
const lightTheme = baseTheme.withPart(colorSchemeLight).withParams({
  backgroundColor: "#ffffff", headerBackgroundColor: "#f7f7f5", oddRowBackgroundColor: "#fcfcfb",
  borderColor: "#e7e5e0", foregroundColor: "#1f2328", headerTextColor: "#57606a",
});
const darkTheme = baseTheme.withPart(colorSchemeDark).withParams({
  backgroundColor: "#17191c", headerBackgroundColor: "#1e2125", oddRowBackgroundColor: "#1a1c20",
  borderColor: "#2c3036", foregroundColor: "#e6e6e3", headerTextColor: "#a0a6ad",
});

type Props = {
  rows: any[]; columns: Col[]; label?: string; rank?: boolean;
  onRowClick?: (row: any) => void; height?: number | "auto"; quickFilter?: string;
  onCellEdit?: (row: any, key: string, value: any) => void; gridRef?: React.MutableRefObject<GridApi | null>;
  className?: string; testId?: string;
  /* every table can be exported (CSV / Excel); title names the file (default: the card's heading) */
  exportable?: boolean; title?: string;
};

/* AG Grid with the app's column vocabulary: sortable, resizable, a pinned name column, money / delta /
   percent formatting, and CSV export via the returned API. Short tables size to their rows. */
export function DataGrid({ rows, columns, label, rank, onRowClick, height = "auto", quickFilter, onCellEdit, gridRef, className, testId,
  exportable = true, title }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const theme = useUI((s) => s.theme);
  const apiRef = useRef<GridApi | null>(null);
  const defs = useMemo<ColDef[]>(() => {
    const out: ColDef[] = [];
    if (rank) out.push({ headerName: "#", valueGetter: (p) => (p.node ? (p.node.rowIndex ?? 0) + 1 : ""), width: 58,
      pinned: "left", sortable: false, cellClass: "text-[var(--muted)]" });
    if (label) out.push({ headerName: label, field: "name", pinned: "left", minWidth: 170, flex: 1.2,
      cellClass: "font-semibold", filter: "agTextColumnFilter", tooltipField: "name" });
    for (const c of columns) {
      const numeric = c.kind && c.kind !== "text" && c.kind !== "date";
      out.push({
        headerName: c.label, field: c.key, colId: c.key, headerTooltip: c.label,
        type: numeric ? "rightAligned" : undefined, editable: !!c.editable,
        minWidth: c.width || (numeric ? 120 : 140), flex: c.flex ?? (numeric ? 1 : 1.2),
        pinned: c.pinned ? "left" : undefined,
        filter: numeric ? "agNumberColumnFilter" : "agTextColumnFilter",
        valueFormatter: c.render ? undefined : (p) => fmtValue(p.value, c.kind),
        cellRenderer: c.render ? (p: any) => c.render!(p.data) : undefined,
        cellClassRules: c.kind === "delta" ? { "delta-neg": (p) => (p.value ?? 0) < 0, "delta-pos": (p) => (p.value ?? 0) > 0 } : undefined,
        comparator: numeric ? (a, b) => (a ?? -Infinity) - (b ?? -Infinity) : undefined,
        tooltipValueGetter: c.kind === "text" ? (p) => p.value : undefined,
      });
    }
    return out;
  }, [columns, label, rank]);

  const auto = height === "auto";
  const doExport = (kind: "csv" | "xlsx") => {
    const card = box.current?.closest(".card, .drill-panel");
    const heading = card?.querySelector("h3, .drill-title")?.textContent?.trim();
    exportTable({ title: title || heading || label || "table", label: label || null, rows,
      columns: columns.map((c) => ({ key: c.key, label: c.label, kind: c.kind })) }, apiRef.current, kind);
  };
  return (
    <div ref={box} className={className}>
      {exportable && rows.length > 0 && (
        <div className="grid-tools">
          <span>Export</span>
          <button type="button" data-grid-csv onClick={() => doExport("csv")}><Download size={13} /> CSV</button>
          <button type="button" data-grid-xlsx onClick={() => doExport("xlsx")}><Download size={13} /> Excel</button>
        </div>
      )}
    <div data-testid={testId} style={auto ? undefined : { height }}>
      <AgGridReact
        theme={theme === "dark" ? darkTheme : lightTheme}
        rowData={rows}
        columnDefs={defs}
        defaultColDef={{ sortable: true, resizable: true, suppressHeaderMenuButton: true, suppressHeaderFilterButton: true, wrapHeaderText: true, autoHeaderHeight: true }}
        domLayout={auto ? "autoHeight" : "normal"}
        quickFilterText={quickFilter}
        tooltipShowDelay={400}
        onGridReady={(e) => { apiRef.current = e.api; if (gridRef) gridRef.current = e.api; }}
        onRowClicked={onRowClick ? (e) => onRowClick(e.data) : undefined}
        rowClass={onRowClick ? "cursor-pointer" : undefined}
        onCellValueChanged={onCellEdit ? (e) => onCellEdit(e.data, e.colDef.field as string, e.newValue) : undefined}
        singleClickEdit
        stopEditingWhenCellsLoseFocus
        suppressCellFocus={!onCellEdit}
        animateRows={false}
      />
    </div>
    </div>
  );
}
