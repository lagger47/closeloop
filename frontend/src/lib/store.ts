import { create } from "zustand";
import { getJSON, sendJSON, qs, ApiError } from "./api";
import { setCurrency } from "./format";
import { saveBlob, fetchBlob } from "./save";

export type Filter = { column: string; op: string; value: string[] };
export type Tab = "overview" | "cfo" | "month" | "collections" | "disputes" | "analysts" | "breakdown" | "leaders"
  | "customers" | "mapping" | "setup" | "uploads";

export const TABS: [Tab, string][] = [
  ["overview", "Overview"], ["cfo", "Summary"], ["month", "Month trend"], ["collections", "Collections"], ["disputes", "Disputes"],
  ["analysts", "Analyst contest"], ["breakdown", "Breakdown"], ["leaders", "Leaders"],
  ["customers", "Customers"], ["mapping", "Mapping"], ["setup", "Columns & rules"], ["uploads", "Daily uploads"],
];
/* Tabs that fetch their own data and keep working even when the book can't be valued yet. */
export const SELF_SERVE_TABS: Tab[] = ["setup", "uploads", "mapping"];

type View = "loading" | "home" | "welcome" | "empty" | "report";

type Toast = { id: number; msg: string; kind: string };

type State = {
  meta: any; workspaces: any[]; ws: any | null; report: any | null; view: View;
  dimension: string; filters: Filter[]; asOf: string | null; tab: Tab;
  analystDim: string; analyst: string | null;
  bdDim: string | null; bdCompare: string | null; bdMetric: string;
  setupNotice: string | null; reportLoading: boolean;
  /* bumped after any change to the data (upload, mapping, baseline) so open panels refetch */
  rev: number;
  toasts: Toast[];
  uploadFile: File | null;
  set: (p: Partial<State>) => void;
  toast: (msg: string, kind?: string, ms?: number) => void;
  loadWorkspaces: () => Promise<void>;
  openWorkspace: (wid: string) => Promise<boolean>;
  refreshWorkspace: () => Promise<void>;
  loadReport: () => Promise<void>;
  setTab: (t: Tab) => void;
  setFilters: (f: Filter[]) => void;
  setAsOf: (d: string) => void;
  stepDay: (d: number) => void;
  dimLabel: (k: string) => string;
};

let toastId = 0;
let reportSeq = 0;

export const useApp = create<State>((set, get) => ({
  meta: null, workspaces: [], ws: null, report: null, view: "loading",
  dimension: "credit_analyst", filters: [], asOf: null, tab: "overview",
  analystDim: "credit_analyst", analyst: null,
  bdDim: null, bdCompare: null, bdMetric: "open",
  setupNotice: null, reportLoading: false, rev: 0, toasts: [], uploadFile: null,

  set: (p) => set(p),
  toast: (msg, kind = "", ms = 3200) => {
    const id = ++toastId;
    set((s) => ({ toasts: [...s.toasts, { id, msg, kind }] }));
    setTimeout(() => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })), ms);
  },
  loadWorkspaces: async () => { set({ workspaces: await getJSON("/api/workspaces") }); },
  openWorkspace: async (wid) => {
    const cur = get().ws;
    if (!cur || cur.id !== wid) {
      try {
        const ws = await getJSON(`/api/workspaces/${wid}`);
        set({ ws, report: null, asOf: null, filters: [], dimension: "credit_analyst", tab: "overview",
          analyst: null, analystDim: "credit_analyst", bdDim: null, bdCompare: null, setupNotice: null });
      } catch { return false; }
    }
    await get().loadReport();
    return true;
  },
  refreshWorkspace: async () => {
    const ws = get().ws;
    if (!ws) return;
    await get().loadWorkspaces();
    set({ ws: await getJSON(`/api/workspaces/${ws.id}`), rev: get().rev + 1 });
  },
  loadReport: async () => {
    const { ws, asOf, dimension, filters } = get();
    if (!ws) return;
    if (!ws.n_periods) { set({ view: "empty", report: null }); return; }
    const seq = ++reportSeq;
    set({ reportLoading: true });
    try {
      const report = await getJSON(`/api/workspaces/${ws.id}/report${qs({
        as_of: asOf, dimension, filters: filters.length ? filters : null })}`);
      if (seq !== reportSeq) return;
      setCurrency(report.workspace && report.workspace.currency);
      set({ report, asOf: report.as_of, setupNotice: null, view: "report", reportLoading: false, rev: get().rev + 1 });
    } catch (e) {
      if (seq !== reportSeq) return;
      const msg = String((e as Error).message);
      if (e instanceof ApiError && e.status === 409) { set({ view: "empty", report: null, reportLoading: false }); return; }
      // The book can't be valued yet (usually the amount column needs mapping): land on Columns &
      // rules with a plain banner instead of a blank screen.
      set({ report: null, view: "report", tab: "setup", reportLoading: false,
        setupNotice: msg || "Map the column that holds each open item's amount, then the dashboard builds." });
    }
  },
  setTab: (t) => {
    const s = get();
    set({ tab: t, analyst: t === "analysts" ? s.analyst : null });
    if (!s.report && !SELF_SERVE_TABS.includes(t)) s.loadReport();
  },
  setFilters: (f) => { set({ filters: f }); get().loadReport(); },
  setAsOf: (d) => { set({ asOf: d }); get().loadReport(); },
  stepDay: (d) => {
    const r = get().report;
    if (!r) return;
    const ps: string[] = r.periods, i = ps.indexOf(get().asOf || "") + d;
    if (i >= 0 && i < ps.length) get().setAsOf(ps[i]);
  },
  dimLabel: (k) => {
    const d = ((get().meta && get().meta.dimensions) || []).find((x: any) => x.key === k);
    return d ? d.label : k;
  },
}));

/* Export helpers shared by the topbar and every "Export" link. */
export function exportUrl(kind: "html", extra = "") {
  const { ws, asOf } = useApp.getState();
  return `/api/workspaces/${ws.id}/export.${kind}${qs({ as_of: asOf, _t: Date.now() })}${extra}`;
}
export async function exportXlsx() {
  // The whole report as Excel, saved where the user picks (see lib/save.ts).
  const { ws, asOf, toast } = useApp.getState();
  toast("Preparing the Excel report…", "", 2500);
  try {
    const { blob, name } = await fetchBlob(`/api/workspaces/${ws.id}/export.xlsx${qs({ as_of: asOf })}`);
    await saveBlob(name || "AR_report.xlsx", blob, toast);
  } catch (err) {
    toast("Couldn't export the Excel report: " + (err as Error).message, "bad", 8000);
  }
}
export async function saveHtmlReport() {
  const { ws, asOf, toast } = useApp.getState();
  try {
    const { blob } = await fetchBlob(`/api/workspaces/${ws.id}/export.html${qs({ as_of: asOf })}`);
    const name = `${(ws.name || "AR").replace(/[^A-Za-z0-9]+/g, "_")}_AR_report_${asOf || "latest"}.html`;
    await saveBlob(name, blob, toast);
  } catch (err) {
    toast("Couldn't export the web report: " + (err as Error).message, "bad", 8000);
  }
}
