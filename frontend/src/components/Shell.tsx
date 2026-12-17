import { useEffect, useMemo, useRef, useState } from "react";
import { Home, Plus, Sparkles, Moon, Sun, ChevronsLeft, ChevronsRight, Upload, ChevronLeft, ChevronRight,
  ChevronDown, FileSpreadsheet, FileText, Globe, FolderOpen, X, Filter as FilterIcon, FileUp } from "lucide-react";
import { useApp, exportXlsx, saveHtmlReport, exportUrl, TABS, type Tab } from "../lib/store";
import { exportSettings, setExportSettings, chooseFolder, isDesktop, type ExportSettings } from "../lib/save";
import { useUI } from "../lib/theme";
import { api, sendJSON, uploadFile } from "../lib/api";
import { Btn, cx, TopNPicker } from "./ui";

/* ------------------------------------------------------------ sidebar */
function initials(name: string) {
  const parts = String(name || "").trim().split(/[\s/&–-]+/).filter(Boolean);
  if (!parts.length) return "AR";
  return (parts[0][0] + (parts[1] ? parts[1][0] : parts[0][1] || "")).toUpperCase();
}
function hue(name: string) {
  let h = 0;
  for (const ch of String(name || "")) h = (h * 31 + ch.charCodeAt(0)) % 360;
  return h;
}

export function Sidebar({ onNew, onDemo }: { onNew: () => void; onDemo: () => void }) {
  const { workspaces, ws, meta } = useApp();
  const { theme, toggleTheme, rail, setRail } = useUI();
  const [q, setQ] = useState("");
  const shown = workspaces.filter((w) => !q || String(w.name).toLowerCase().includes(q.toLowerCase()));
  return (
    <aside className="sidebar" aria-label="Navigation">
      <div className="flex items-center justify-between gap-2 px-1 pb-2">
        <a href="#/home" className="flex min-w-0 items-center gap-2.5 text-inherit no-underline" title="All portfolios">
          <svg width="30" height="30" viewBox="0 0 32 32" aria-hidden="true" className="shrink-0">
            <rect width="32" height="32" rx="8" fill="#2563eb" />
            <path d="M22 11a7 7 0 1 0 0 10" stroke="#fff" strokeWidth="3" fill="none" strokeLinecap="round" />
            <circle cx="22" cy="11" r="2.2" fill="#34d399" />
          </svg>
          <div className="brand-text min-w-0">
            <div className="text-[15px] font-bold leading-tight">CloseLoop AR</div>
            <div className="text-[11.5px] text-[var(--sidebar-muted)]">Receivables, every view</div>
          </div>
        </a>
        <button className="icon-btn text-[var(--sidebar-muted)] hover:!bg-[var(--sidebar-hover)]" onClick={() => setRail(!rail)}
          aria-label={rail ? "Expand sidebar" : "Collapse sidebar"} title={`${rail ? "Expand" : "Collapse"} sidebar ( \\ )`} id="btn-collapse">
          {rail ? <ChevronsRight size={16} /> : <ChevronsLeft size={16} />}
        </button>
      </div>
      <a className={cx("ws-item", !ws && location.hash.startsWith("#/home") && "active")} href="#/home" title="Overview — all portfolios">
        <span className="ws-ava" style={{ ["--h" as any]: 215 }}><Home size={15} /></span>
        <span className="ws-text"><b>Overview</b><small>All portfolios at a glance</small></span>
      </a>
      <div className="side-label">AR portfolios</div>
      <input className="ws-search" type="search" placeholder="Search portfolios" aria-label="Search portfolios" value={q}
        onChange={(e) => setQ(e.target.value)} onFocus={() => rail && setRail(false)} />
      <nav className="-mx-1 flex-1 overflow-y-auto px-1" aria-label="Portfolios">
        {shown.map((w) => (
          <a key={w.id} href={`#/w/${w.id}`} title={w.name} className={cx("ws-item", ws && ws.id === w.id && "active")}>
            <span className="ws-ava" style={{ ["--h" as any]: hue(w.name) }}>{initials(w.name)}</span>
            <span className="ws-text"><b>{w.name}</b><small>{w.latest_period ? `${w.n_periods} day${w.n_periods === 1 ? "" : "s"} · to ${w.latest_period}` : "No data yet"}</small></span>
          </a>
        ))}
        {!workspaces.length && <p className="side-text px-2 text-xs text-[var(--sidebar-muted)]">No portfolios yet.</p>}
        {q && !shown.length && <p className="side-text px-2 text-xs text-[var(--sidebar-muted)]">No portfolio matches “{q}”.</p>}
      </nav>
      <button className="side-btn" onClick={onNew} title="New portfolio"><Plus size={16} /><span className="side-text">New portfolio</span></button>
      <button className="side-btn" onClick={onDemo} title="Load demo data"><Sparkles size={16} /><span className="side-text">Load demo data</span></button>
      <div className="mt-1 flex items-center justify-between border-t border-white/10 px-2 pt-2">
        <span className="side-text text-xs text-[var(--sidebar-muted)]">{meta ? `v${meta.version}` : ""}</span>
        <button className="icon-btn text-[var(--sidebar-muted)] hover:!bg-[var(--sidebar-hover)]" onClick={toggleTheme} aria-label="Toggle dark mode" title="Toggle theme" id="btn-theme">
          {theme === "dark" ? <Sun size={16} /> : <Moon size={16} />}
        </button>
      </div>
    </aside>
  );
}

/* ------------------------------------------------------------ top bar */
export function Topbar({ onUpload }: { onUpload: (f: File) => void }) {
  const { ws, report, asOf, setAsOf, stepDay } = useApp();
  const [open, setOpen] = useState(false);
  const [where, setWhere] = useState(false);
  const menu = useRef<HTMLDivElement>(null);
  const file = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const h = (e: MouseEvent) => { if (menu.current && !menu.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", h);
    return () => document.removeEventListener("mousedown", h);
  }, []);
  if (!ws) return null;
  const periods: string[] = (report && report.periods) || [];
  const i = periods.indexOf(asOf || "");
  return (
    <header className="topbar">
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        <h1 className="truncate text-xl font-bold tracking-tight">{ws.name}</h1>
        {periods.length > 0 && (
          <div className="flex items-center gap-1 rounded-[10px] border border-[var(--line)] bg-[var(--surface)] p-0.5 shadow-[var(--shadow)]">
            <button className="icon-btn" aria-label="Previous day" title="Previous day ( [ )" disabled={i <= 0} onClick={() => stepDay(-1)}><ChevronLeft size={16} /></button>
            <select id="period-select" aria-label="As-of date" className="h-8 border-0 bg-transparent px-1 text-[13.5px] font-semibold outline-none"
              value={asOf || ""} onChange={(e) => setAsOf(e.target.value)}>
              {periods.map((p) => <option key={p} value={p}>{(report.period_labels || {})[p] || p}</option>)}
            </select>
            <button className="icon-btn" aria-label="Next day" title="Next day ( ] )" disabled={i >= periods.length - 1} onClick={() => stepDay(1)}><ChevronRight size={16} /></button>
          </div>
        )}
      </div>
      <div className="flex items-center gap-2">
        <input ref={file} id="file-upload" type="file" hidden accept=".csv,.tsv,.txt,.xlsx,.xlsm,.xls"
          onChange={(e) => { const f = e.target.files && e.target.files[0]; if (f) onUpload(f); e.target.value = ""; }} />
        {report && <TopNPicker id="top-n" />}
        <Btn onClick={() => file.current?.click()} title="Upload a day's report (U)"><Upload size={15} /> Upload day</Btn>
        {report && (
          <div className="relative" ref={menu}>
            <Btn variant="primary" id="btn-export" aria-haspopup="true" aria-expanded={open} onClick={() => setOpen(!open)}>Export <ChevronDown size={15} /></Btn>
            {open && (
              <div className="menu-pop" role="menu">
                <button role="menuitem" id="exp-xlsx" onClick={() => { setOpen(false); exportXlsx(); }}>
                  <span className="flex items-center gap-2"><FileSpreadsheet size={15} /> Excel workbook</span><small>.xlsx · all sections + charts</small></button>
                <a role="menuitem" id="exp-pdf" target="_blank" rel="noopener" href="#" onClick={(e) => { e.currentTarget.href = exportUrl("html", "&print=1"); setOpen(false); }}>
                  <span className="flex items-center gap-2"><FileText size={15} /> PDF report</span><small>opens &amp; prompts Save as PDF</small></a>
                <a role="menuitem" id="exp-html" target="_blank" rel="noopener" href="#" onClick={(e) => { e.currentTarget.href = exportUrl("html"); setOpen(false); }}>
                  <span className="flex items-center gap-2"><Globe size={15} /> Web report</span><small>open in a new tab to view</small></a>
                <button role="menuitem" id="exp-html-save" onClick={() => { setOpen(false); saveHtmlReport(); }}>
                  <span className="flex items-center gap-2"><Globe size={15} /> Save web report</span><small>.html file to share</small></button>
                <button role="menuitem" id="exp-where" onClick={() => { setOpen(false); setWhere(true); }}>
                  <span className="flex items-center gap-2"><FolderOpen size={15} /> Where to save…</span><small>ask every time, or a set folder</small></button>
              </div>
            )}
          </div>
        )}
      </div>
      <SaveLocationDialog open={where} onClose={() => setWhere(false)} />
    </header>
  );
}

/* Export › Where to save…: a Save-as dialog every time (default), or always straight into one folder. */
export function SaveLocationDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [s, setS] = useState<ExportSettings | null>(null);
  const [mode, setMode] = useState<"ask" | "folder">("ask");
  const [folder, setFolder] = useState("");
  const [err, setErr] = useState("");
  useEffect(() => {
    if (!open) { ref.current?.close(); return; }
    ref.current?.showModal();
    setErr("");
    exportSettings(true).then((x) => { setS(x); setMode(x.mode); setFolder(x.folder || x.default_folder); }).catch((e) => setErr(e.message));
  }, [open]);
  const desktop = isDesktop();
  return (
    <dialog ref={ref} className="modal" id="modal-where" onClose={onClose}>
      <form onSubmit={async (e) => {
        e.preventDefault();
        try {
          await setExportSettings({ mode, folder: mode === "folder" ? folder : (s?.folder || "") });
          useApp.getState().toast(mode === "ask" ? "You'll be asked where to save each export." : `Exports will be saved to ${folder}`, "good", 6000);
          onClose();
        } catch (er) { setErr((er as Error).message); }
      }}>
        <h2 className="text-lg font-semibold">Where to save exports</h2>
        <p className="muted mt-1 text-[13.5px]">Applies to every export: the full report and any table's CSV or Excel.</p>
        <label className="mt-4 flex items-start gap-2"><input type="radio" name="where" checked={mode === "ask"} onChange={() => setMode("ask")} />
          <span><b>Ask me every time</b><br /><small className="muted">A “Save as” window opens so you can pick the folder and file name.</small></span></label>
        <label className="mt-3 flex items-start gap-2"><input type="radio" name="where" checked={mode === "folder"} onChange={() => setMode("folder")} />
          <span><b>Always save to this folder</b><br /><small className="muted">No questions — handy for a shared drive or a reports folder.</small></span></label>
        <div className="mt-2 flex gap-2 pl-6">
          <input id="where-folder" className="input flex-1" value={folder} disabled={mode !== "folder"} onChange={(e) => setFolder(e.target.value)}
            placeholder={s?.default_folder || "C:\\Users\\you\\Documents\\AR reports"} />
          {desktop && <Btn type="button" disabled={mode !== "folder"} onClick={async () => { const f = await chooseFolder(folder); if (f) setFolder(f); }}>Browse…</Btn>}
        </div>
        {err && <p className="mt-3 text-[13px] text-[var(--bad)]">{err}</p>}
        <div className="mt-5 flex justify-end gap-2">
          <Btn type="button" onClick={onClose}>Cancel</Btn>
          <Btn type="submit" variant="primary" id="where-save">Save</Btn>
        </div>
      </form>
    </dialog>
  );
}

/* ------------------------------------------------------------ tabs */
export function Tabs() {
  const tab = useApp((s) => s.tab), setTab = useApp((s) => s.setTab);
  return (
    <nav className="tabs" role="tablist" id="tabs">
      {TABS.map(([k, l]) => (
        <button key={k} role="tab" data-tab={k} aria-selected={k === tab} onClick={() => setTab(k as Tab)}>{l}</button>
      ))}
    </nav>
  );
}

/* ------------------------------------------------------------ filter bar */
export function FilterBar() {
  const { report, filters, setFilters, dimLabel } = useApp();
  const [openDim, setOpenDim] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const h = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpenDim(null); };
    document.addEventListener("mousedown", h);
    return () => document.removeEventListener("mousedown", h);
  }, []);
  useEffect(() => setQ(""), [openDim]);
  const opts: any[] = (report && report.filter_options) || [];
  if (!opts.length && !filters.length) return null;
  const isOn = (col: string, v: string) => filters.some((f) => f.column === col && f.value.includes(v));
  const toggle = (col: string, v: string) => {
    const cur = filters.find((f) => f.column === col);
    const vals = cur ? (cur.value.includes(v) ? cur.value.filter((x) => x !== v) : [...cur.value, v]) : [v];
    const rest = filters.filter((f) => f.column !== col);
    setFilters(vals.length ? [...rest, { column: col, op: "in", value: vals }] : rest);
  };
  return (
    <div className="mb-3 flex flex-wrap items-center gap-2" ref={ref} id="filterbar">
      <span className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-[var(--muted)]"><FilterIcon size={13} /> Filter</span>
      {opts.map((o) => {
        const on = filters.some((f) => f.column === o.key);
        const vals = (o.values || []).filter((v: any) => !q || String(v.value).toLowerCase().includes(q.toLowerCase()));
        return (
          <div key={o.key} className="relative">
            <button className={cx("pill inline-flex items-center gap-1", on && "on")} data-dim={o.key} onClick={() => setOpenDim(openDim === o.key ? null : o.key)}>
              {o.label}{o.total > o.values.length && <span className="text-[11px] opacity-70">{o.total}</span>}<ChevronDown size={13} />
            </button>
            {openDim === o.key && (
              <div className="menu-pop !left-0 !right-auto max-h-80 overflow-auto">
                {o.values.length > 8 && <input autoFocus className="input mb-1 h-8 w-full" placeholder={`Search ${o.label.toLowerCase()}`} value={q} onChange={(e) => setQ(e.target.value)} />}
                {vals.map((v: any) => (
                  <label key={v.value} className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] hover:bg-[var(--sunken)]">
                    <input type="checkbox" data-col={o.key} value={v.value} checked={isOn(o.key, v.value)} onChange={() => toggle(o.key, v.value)} />
                    <span className="flex-1 truncate">{v.value}</span><small className="muted">{v.count}</small>
                  </label>
                ))}
              </div>
            )}
          </div>
        );
      })}
      {filters.map((f, i) => (
        <button key={f.column + i} className="chip sel" data-rm={i} onClick={() => setFilters(filters.filter((_, j) => j !== i))}>
          {dimLabel(f.column)}: {f.value.join(", ")} <X size={12} />
        </button>
      ))}
      {filters.length > 0 && <button className="link-btn" id="fb-clear" onClick={() => setFilters([])}>Clear all</button>}
    </div>
  );
}

/* ------------------------------------------------------------ dialogs */
const DATE_IN_NAME = /(\d{4})[-_]?(\d{2})[-_]?(\d{2})/;
function dateFromName(name: string) {
  const m = DATE_IN_NAME.exec(name || "");
  if (!m) return "";
  const iso = `${m[1]}-${m[2]}-${m[3]}`;
  return Number.isNaN(new Date(iso + "T00:00:00").getTime()) ? "" : iso;
}

export function UploadDialog({ file, onClose }: { file: File | null; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const guess = useMemo(() => (file ? dateFromName(file.name) : ""), [file]);
  const [date, setDate] = useState("");
  useEffect(() => {
    if (file) { setDate(guess || new Date().toISOString().slice(0, 10)); ref.current?.showModal(); }
    else ref.current?.close();
  }, [file, guess]);
  return (
    <dialog ref={ref} className="modal" id="modal-upload" onClose={onClose}>
      <form method="dialog" onSubmit={(e) => {
        e.preventDefault();
        if (!file || !date) return;
        const f = file; onClose();
        doUpload(f, date);
      }}>
        <h2 className="text-lg font-semibold">Upload a day's report</h2>
        <p className="muted mt-1 text-[13.5px]">Collections and deduction-resolutions come from the change between consecutive days, so set the date this report is <b>as of</b>. Upload earlier days too, to backfill history.</p>
        {file && <div className="mt-3 flex items-center gap-2 rounded-lg bg-[var(--sunken)] px-3 py-2 text-[13px]"><FileUp size={15} /><b className="truncate">{file.name}</b><span className="muted">{(file.size / 1048576).toFixed(1)} MB</span></div>}
        <label className="field mt-3"><span>Report date (as of)</span><input type="date" id="up-date" required value={date} onChange={(e) => setDate(e.target.value)} /></label>
        <p className="muted mt-1 text-xs">{guess ? "Date read from the file name — change it if the report is as of a different day." : "No date in the file name — defaulting to today. Set the day this report is as of."}</p>
        <div className="mt-5 flex justify-end gap-2">
          <Btn type="button" onClick={onClose}>Cancel</Btn>
          <Btn type="submit" variant="primary">Upload</Btn>
        </div>
      </form>
    </dialog>
  );
}

export async function doUpload(file: File, period?: string) {
  const s = useApp.getState();
  if (!s.ws) return;
  s.toast(`Uploading ${file.name}…`);
  try {
    const res: any = await uploadFile(`/api/workspaces/${s.ws.id}/upload`, file, period ? { period } : undefined);
    s.toast(`Loaded ${res.rows} rows for ${res.period}`, "good");
    await s.refreshWorkspace();
    useApp.setState({ asOf: res.period });
    await useApp.getState().loadReport();
  } catch (e) { s.toast((e as Error).message, "err"); }
}

export function NewPortfolioDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [name, setName] = useState(""), [cur, setCur] = useState("USD");
  useEffect(() => { if (open) ref.current?.showModal(); else ref.current?.close(); }, [open]);
  return (
    <dialog ref={ref} className="modal" id="modal-new" onClose={onClose}>
      <form onSubmit={async (e) => {
        e.preventDefault();
        try {
          const ws: any = await sendJSON("/api/workspaces", "POST", { name, currency: cur || "USD" });
          onClose(); setName("");
          await useApp.getState().loadWorkspaces();
          location.hash = "#/w/" + ws.id;
        } catch (err) { useApp.getState().toast((err as Error).message, "err"); }
      }}>
        <h2 className="text-lg font-semibold">New AR portfolio</h2>
        <p className="muted mt-1 text-[13.5px]">A portfolio holds a set of daily AR reports and its analyst mapping — for example a region, a business unit, or the whole company.</p>
        <label className="field mt-4"><span>Portfolio name</span><input name="name" required maxLength={120} placeholder="e.g. Global AR, or EMEA receivables" value={name} onChange={(e) => setName(e.target.value)} autoFocus /></label>
        <label className="field mt-3"><span>Reporting currency</span><input name="currency" maxLength={8} value={cur} onChange={(e) => setCur(e.target.value)} /></label>
        <div className="mt-5 flex justify-end gap-2">
          <Btn type="button" onClick={onClose}>Cancel</Btn>
          <Btn type="submit" variant="primary">Create</Btn>
        </div>
      </form>
    </dialog>
  );
}

export async function loadDemo() {
  const s = useApp.getState();
  s.toast("Building demo portfolio…");
  try {
    const ws: any = await api("/api/demo", { method: "POST" });
    await s.loadWorkspaces();
    location.hash = "#/w/" + ws.id;
    s.toast("Demo loaded", "good");
  } catch (e) { s.toast((e as Error).message, "err"); }
}
