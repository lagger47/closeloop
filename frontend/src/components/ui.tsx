import { useEffect, useRef, useState } from "react";
import clsx from "clsx";
import { create } from "zustand";
import { X, Download, Search, ChevronRight } from "lucide-react";
import type { GridApi } from "ag-grid-community";
import { DataGrid, type Col } from "./DataGrid";
import { SplitBar } from "../charts/charts";
import { useApp } from "../lib/store";
import { saveBlob, fetchBlob, fileSafe } from "../lib/save";
import { num, signedText } from "../lib/format";
import { useUI } from "../lib/theme";

export const cx = clsx;

/* ------------------------------------------------------------ layout primitives */
export function Card({ title, sub, actions, children, className, onClick, testId }: {
  title?: React.ReactNode; sub?: React.ReactNode; actions?: React.ReactNode; children?: React.ReactNode;
  className?: string; onClick?: () => void; testId?: string;
}) {
  return (
    <section className={cx("card", className)} onClick={onClick} data-testid={testId}>
      {(title || actions) && (
        <header className="mb-3 flex items-start justify-between gap-3">
          <div className="min-w-0">
            {title && <h3 className="text-[15px] font-semibold leading-snug">{title}</h3>}
            {sub && <p className="mt-0.5 text-[13px] text-[var(--muted)]">{sub}</p>}
          </div>
          {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}
export const Grid2 = ({ children, even = true }: { children: React.ReactNode; even?: boolean }) =>
  <div className={cx("grid gap-4 lg:grid-cols-2", !even && "lg:grid-cols-[1.6fr_1fr]")}>{children}</div>;
export const SectLabel = ({ children }: { children: React.ReactNode }) =>
  <div className="sect-label">{children}</div>;
export const SubH = ({ children }: { children: React.ReactNode }) =>
  <div className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-[var(--muted)]">{children}</div>;
export function Kpis({ children }: { children: React.ReactNode }) {
  return <div className="kpis grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(190px,1fr))]">{children}</div>;
}
export function Kpi({ label, value, foot, tone }: { label: React.ReactNode; value: React.ReactNode; foot?: React.ReactNode; tone?: "good" | "bad" }) {
  return (
    <div className="kpi">
      <div className="text-[12.5px] font-medium text-[var(--muted)]">{label}</div>
      <div className={cx("mt-1 text-[22px] font-semibold tabular-nums tracking-tight", tone === "bad" && "text-[var(--bad)]", tone === "good" && "text-[var(--good)]")}>{value}</div>
      {foot && <div className="mt-1 text-xs text-[var(--muted)]">{foot}</div>}
    </div>
  );
}
export function Delta({ v, goodUp = true }: { v: number | null | undefined; goodUp?: boolean }) {
  if (v == null) return null;
  const good = goodUp ? v >= 0 : v <= 0;
  return <span className={cx("font-semibold", good ? "text-[var(--good)]" : "text-[var(--bad)]")}>{v >= 0 ? "▲" : "▼"} {signedText(Math.abs(v)).replace(/^[+−]/, "")}</span>;
}
export const Signed = ({ v }: { v: number | null | undefined }) => <span>{signedText(v)}</span>;
export function Pill({ tone, children }: { tone?: "good" | "bad" | "warn" | "live" | "off"; children: React.ReactNode }) {
  return <span className={cx("chip", tone)}>{children}</span>;
}
export function Btn({ variant, size, className, ...p }: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "ghost"; size?: "sm" }) {
  return <button {...p} className={cx("btn", variant === "primary" && "btn-primary", variant === "ghost" && "btn-ghost", size === "sm" && "btn-sm", className)} />;
}
export function LinkBtn({ className, ...p }: React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button {...p} className={cx("link-btn", className)} />;
}
export function Seg<T extends string>({ options, value, onChange }: { options: [T, string][]; value: T; onChange: (v: T) => void }) {
  return (
    <span className="seg" role="group">
      {options.map(([k, l]) => (
        <button key={k} className="seg-b" aria-pressed={k === value} onClick={() => onChange(k)}>{l}</button>
      ))}
    </span>
  );
}
export function Loading({ what = "" }: { what?: string }) {
  return (
    <div className="space-y-4 py-2" aria-busy="true">
      <p className="muted text-sm">Loading{what ? ` ${what}` : ""}…</p>
      <div className="grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(190px,1fr))]">
        {Array.from({ length: 4 }).map((_, i) => <div key={i} className="skeleton h-20" />)}
      </div>
      <div className="skeleton h-56" />
    </div>
  );
}
export const ErrorNote = ({ msg }: { msg: string }) => <p className="muted py-4">{msg}</p>;
export function PageHead({ children, onExport, exportLabel = "Export ›" }: { children: React.ReactNode; onExport?: () => void; exportLabel?: string }) {
  return (
    <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
      <div className="text-[13.5px] text-[var(--muted)]">{children}</div>
      {onExport && <LinkBtn onClick={onExport}>{exportLabel}</LinkBtn>}
    </div>
  );
}

/* ------------------------------------------------------------ overlays: drill + full table */
export type DrillDesc = {
  title: string; sub?: string; table: [string, string][]; split?: { label: string; amount: number }[] | null;
  splitTitle?: string; note?: string; focus?: { column: string; value: string } | null;
};
export type TableDesc = { title: React.ReactNode; sub?: React.ReactNode; rows: any[]; columns: Col[]; label?: string; rank?: boolean; plain?: string };
type Overlay = { drill: DrillDesc | null; table: TableDesc | null; onFocus: ((f: { column: string; value: string }) => void) | null };
export const useOverlay = create<Overlay>(() => ({ drill: null, table: null, onFocus: null }));
export const openDrill = (d: DrillDesc) => useOverlay.setState({ drill: d, table: null });
export const openTable = (t: TableDesc) => useOverlay.setState({ table: t, drill: null });
const closeOverlay = () => useOverlay.setState({ drill: null, table: null });

function Modal({ label, wide, children }: { label: string; wide?: boolean; children: React.ReactNode }) {
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") closeOverlay(); };
    window.addEventListener("keydown", k);
    panel.current?.focus();
    return () => window.removeEventListener("keydown", k);
  }, []);
  return (
    <div className="drill-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) closeOverlay(); }}>
      <div ref={panel} tabIndex={-1} role="dialog" aria-modal="true" aria-label={label} className={cx("drill-panel", wide && "wide")}>
        <button className="drill-x icon-btn" aria-label="Close" onClick={closeOverlay}><X size={16} /></button>
        {children}
      </div>
    </div>
  );
}

/* Save the table in the modal exactly as shown (search, sort and filters applied), as CSV or Excel. */
async function saveTable(table: TableDesc, grid: GridApi | null, kind: "csv" | "xlsx") {
  const toast = useApp.getState().toast;
  const name = fileSafe(table.plain || (typeof table.title === "string" ? table.title : "table"));
  try {
    if (kind === "csv") {
      const csv = grid ? grid.getDataAsCsv() || "" : "";
      await saveBlob(`${name}.csv`, new Blob(["\ufeff" + csv], { type: "text/csv;charset=utf-8" }), toast);
      return;
    }
    const rows: any[] = [];
    if (grid) grid.forEachNodeAfterFilterAndSort((n) => { if (n.data) rows.push(n.data); });
    else rows.push(...table.rows);
    const sub = typeof table.sub === "string" ? table.sub : "";
    const { blob } = await fetchBlob("/api/table.xlsx", { title: name, subtitle: sub, label: table.label || null,
      columns: table.columns.map((c) => ({ key: c.key, label: c.label, kind: c.kind || "money" })), rows });
    await saveBlob(`${name}.xlsx`, blob, toast);
  } catch (err) {
    toast(`Couldn't export the table: ${(err as Error).message}`, "bad", 8000);
  }
}

export function Overlays() {
  const { drill, table, onFocus } = useOverlay();
  const [q, setQ] = useState("");
  const api = useRef<GridApi | null>(null);
  useEffect(() => setQ(""), [table]);
  if (drill) {
    return (
      <Modal label={drill.title}>
        <h3 className="drill-title">{drill.title}</h3>
        {drill.sub && <div className="drill-sub">{drill.sub}</div>}
        <table className="drill-table"><tbody>
          {drill.table.map(([l, v]) => <tr key={l}><td className="dk">{l}</td><td className="dv">{v}</td></tr>)}
        </tbody></table>
        {drill.split && drill.split.length > 0 && (
          <div className="mt-4"><div className="dk mb-2 text-xs font-semibold uppercase tracking-wide">{drill.splitTitle || "Breakdown"}</div><SplitBar items={drill.split} /></div>
        )}
        {drill.note && <p className="drill-note">{drill.note}</p>}
        <div className="drill-actions">
          {drill.focus && onFocus && <Btn variant="primary" onClick={() => { const f = drill.focus!; closeOverlay(); onFocus(f); }}>Focus the dashboard on “{drill.focus.value}”</Btn>}
          <Btn onClick={closeOverlay}>Close</Btn>
        </div>
      </Modal>
    );
  }
  if (table) {
    return (
      <Modal label={table.plain || "Table"} wide>
        <h3 className="drill-title pr-10">{table.title}</h3>
        {table.sub && <div className="drill-sub">{table.sub}</div>}
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <label className="search-box"><Search size={14} /><input value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Search ${num(table.rows.length)} rows`} /></label>
          <span className="flex-1" />
          <Btn size="sm" data-table-csv onClick={() => saveTable(table, api.current, "csv")}><Download size={14} /> CSV</Btn>
          <Btn size="sm" data-table-xlsx onClick={() => saveTable(table, api.current, "xlsx")}><Download size={14} /> Excel</Btn>
        </div>
        <DataGrid rows={table.rows} columns={table.columns} label={table.label} rank={table.rank} quickFilter={q}
          height={Math.min(560, 46 + table.rows.length * 36 + 30)} gridRef={api} testId="modal-grid" />
        <div className="drill-actions"><Btn onClick={closeOverlay}>Close</Btn></div>
      </Modal>
    );
  }
  return null;
}

/* A chart card whose full table opens in a modal on click. Clicking a mark still drills into that mark. */
export function TableCard({ title, plain, sub, children, table, className }: {
  title: React.ReactNode; plain?: string; sub?: React.ReactNode; children: React.ReactNode;
  table: Omit<TableDesc, "title" | "sub" | "plain">; className?: string;
}) {
  const open = () => openTable({ title, sub, plain: plain || (typeof title === "string" ? title : "table"), ...table });
  return (
    <section className={cx("card table-card", className)} data-testid="table-card"
      onClick={(e) => {
        const t = e.target as HTMLElement;
        if (t.closest("button, a, input, select, label, [data-clickable] svg path, [data-clickable] svg rect, [data-clickable] svg text")) return;
        open();
      }}>
      <header className="mb-3 flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-[15px] font-semibold leading-snug">{title}</h3>
          {sub && <p className="mt-0.5 text-[13px] text-[var(--muted)]">{sub}</p>}
        </div>
        <button className="link-btn shrink-0" data-table onClick={open}>View table ({num(table.rows.length)}) <ChevronRight size={14} className="inline" /></button>
      </header>
      {children}
    </section>
  );
}

/* ------------------------------------------------------------ toasts */
export function Toasts({ items }: { items: { id: number; msg: string; kind: string }[] }) {
  return (
    <div className="toasts" aria-live="polite">
      {items.map((t) => <div key={t.id} className={cx("toast", t.kind)}>{t.msg}</div>)}
    </div>
  );
}

/* ------------------------------------------------------------ "show top N" picker (shared by every ranking) */
const TOP_CHOICES = [3, 5, 6, 8, 10, 12, 15, 20, 25, 30, 50, 100];
export function TopNPicker({ fallback = 10, id }: { fallback?: number; id?: string }) {
  const topN = useUI((s) => s.topN), setTopN = useUI((s) => s.setTopN);
  const [custom, setCustom] = useState(false);
  const v = topN ?? fallback;
  const choices = TOP_CHOICES.includes(v) ? TOP_CHOICES : [...TOP_CHOICES, v].sort((a, b) => a - b);
  return (
    <label className="field inline top-n" title="How many to show in every top-N chart and list">
      <span>Show top</span>
      {custom ? (
        <input id={id} type="number" min={1} max={500} className="w-20" defaultValue={v} autoFocus={custom}
          onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }}
          onBlur={(e) => { const n = Number(e.target.value); if (n > 0) setTopN(n); setCustom(false); }} />
      ) : (
        <select id={id} value={String(v)} onChange={(e) => { if (e.target.value === "other") setCustom(true); else setTopN(Number(e.target.value)); }}>
          {choices.map((n) => <option key={n} value={n}>{n}</option>)}
          <option value="other">Other…</option>
        </select>
      )}
    </label>
  );
}
