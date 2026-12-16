import { useEffect, useRef, useState } from "react";
import { Upload, Trash2, CheckCircle2, AlertTriangle } from "lucide-react";
import { useApp } from "../lib/store";
import { api, getJSON, sendJSON } from "../lib/api";
import { useFetch } from "../lib/drills";
import { num, fmtWhen } from "../lib/format";
import { Card, Btn, Loading, ErrorNote, cx } from "../components/ui";
import { DataGrid, col } from "../components/DataGrid";
import { doUpload } from "../components/Shell";

function AutoStatus({ ai }: { ai: any }) {
  if (!ai.last_scan) return <span className="muted">{ai.enabled ? <>Watching — waiting for the first scan. Press <b>Scan now</b> to import immediately.</> : <>Not watching yet. Paste a path, tick <b>Watch this folder</b>, and Save.</>}</span>;
  const r = ai.last_result || {}, imp: any[] = r.imported || [], errs: any[] = r.errors || [];
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        {!r.ok ? <span className="chip warn">{r.error || "Scan failed"}</span> : imp.length ? <span className="chip live">Imported {imp.length} new file{imp.length === 1 ? "" : "s"}</span> : <span className="chip good">Up to date — no new files</span>}
        <span className="muted text-[13px]">{ai.ingested} file{ai.ingested === 1 ? "" : "s"} imported in total · last checked {fmtWhen(ai.last_scan)}</span>
      </div>
      {imp.length > 0 && <ul className="space-y-1 text-[13px]">{imp.map((i) => <li key={i.file} className="flex items-center gap-1.5"><CheckCircle2 size={14} className="text-[var(--good)]" /><b>{i.file}</b> → {i.period} · {num(i.rows)} rows</li>)}</ul>}
      {errs.length > 0 && <ul className="space-y-1 text-[13px]">{errs.map((e) => <li key={e.file} className="flex items-center gap-1.5 text-[var(--warn)]"><AlertTriangle size={14} /><b>{e.file}</b>: {e.error}</li>)}</ul>}
    </div>
  );
}

function AutoImport() {
  const { ws, toast, refreshWorkspace, loadReport } = useApp();
  const { data } = useFetch(() => getJSON(`/api/workspaces/${ws.id}/auto-import`), [ws.id]);
  const [ai, setAi] = useState<any>(null);
  const [path, setPath] = useState(""), [pattern, setPattern] = useState(""), [enabled, setEnabled] = useState(false), [busy, setBusy] = useState(false);
  useEffect(() => { if (data) { setAi(data); setPath(data.path || ""); setPattern(data.pattern || ""); setEnabled(!!data.enabled); } }, [data]);
  if (!ai) return <div className="skeleton h-40" />;
  const save = async (over: any = {}) => {
    const out = await sendJSON(`/api/workspaces/${ws.id}/auto-import`, "PUT", { path: path.trim(), pattern: pattern.trim() || "*.csv;*.xlsx;*.xls", enabled, ...over });
    setAi(out); return out;
  };
  const mins = Math.round(((ai.interval_secs || 120) / 60) * 10) / 10;
  const every = ai.interval_secs >= 90 ? `${mins} min` : `${ai.interval_secs}s`;
  return (
    <Card title={<span className="flex items-center gap-2">Auto-import from a synced folder <span className={cx("chip", ai.enabled ? "live" : "off")} id="ai-badge">{ai.enabled ? "● Watching" : "Off"}</span></span>}
      sub={<>Point CloseLoop at the folder your daily <b>Global AR report</b> lands in — a OneDrive- or SharePoint-synced folder on this PC works. It rescans every <b>{every}</b> and imports any new day on its own. No sign-in, nothing leaves this machine.</>}>
      <div className="grid gap-3 md:grid-cols-[2fr_1fr]">
        <label className="field"><span>Folder (or single file) path</span>
          <input id="ai-path" spellCheck={false} placeholder="e.g. C:\Users\you\Halcyon Cloud\Shared Documents\AR Reports" value={path} onChange={(e) => setPath(e.target.value)} /></label>
        <label className="field"><span>File-name pattern</span>
          <input id="ai-pattern" spellCheck={false} placeholder="*.csv;*.xlsx" value={pattern} onChange={(e) => setPattern(e.target.value)} /></label>
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2 text-[13.5px] font-medium"><input type="checkbox" id="ai-enabled" checked={enabled}
          onChange={async (e) => { setEnabled(e.target.checked); await save({ enabled: e.target.checked }); toast(e.target.checked ? "Watching this folder" : "Auto-import paused", e.target.checked ? "good" : ""); }} /> Watch this folder</label>
        <Btn size="sm" id="ai-save" onClick={async () => { await save(); toast("Auto-import settings saved", "good"); }}>Save</Btn>
        <Btn size="sm" variant="primary" id="ai-scan" disabled={busy} onClick={async () => {
          setBusy(true);
          try {
            if (path.trim()) await save();
            const out: any = await api(`/api/workspaces/${ws.id}/auto-import/scan`, { method: "POST" });
            setAi(out.config);
            const n = (out.result.imported || []).length;
            toast(out.result.ok ? (n ? `Imported ${n} new file${n === 1 ? "" : "s"}` : "Up to date — no new files") : out.result.error, out.result.ok ? "good" : "err", 5000);
            if (n) { await refreshWorkspace(); loadReport(); }
          } catch (err) { toast((err as Error).message, "err"); } finally { setBusy(false); }
        }}>{busy ? "Scanning…" : "Scan now"}</Btn>
        <span className="muted text-xs">Put the date in each file name (<code>Global_AR_Report_2026-12-11.csv</code>) so days line up.</span>
      </div>
      <div className="mt-3 rounded-xl bg-[var(--surface-2)] p-3" id="ai-status"><AutoStatus ai={ai} /></div>
    </Card>
  );
}

export function UploadsPage() {
  const { ws, rev, toast, refreshWorkspace, loadReport } = useApp();
  const { data, error } = useFetch(() => getJSON(`/api/workspaces/${ws.id}/periods`), [ws.id, rev]);
  const file = useRef<HTMLInputElement>(null);
  if (error) return <ErrorNote msg={error} />;
  const rows = data ? data.slice().reverse() : [];
  const del = async (period: string) => {
    if (!confirm("Delete this day's snapshot?")) return;
    await api(`/api/workspaces/${ws.id}/periods/${period}`, { method: "DELETE" });
    toast("Snapshot deleted");
    await refreshWorkspace();
    loadReport();
  };
  return (
    <div className="page">
      <AutoImport />
      <Card title="Daily uploads" sub="Each day's global AR report. Collections and deduction-resolution come from the change between consecutive days."
        actions={<>
          <input ref={file} type="file" id="up-file" hidden accept=".csv,.tsv,.txt,.xlsx,.xls" onChange={(e) => {
            const f = e.target.files && e.target.files[0]; e.target.value = "";
            if (f) document.dispatchEvent(new CustomEvent("cl-upload", { detail: f }));
          }} />
          <Btn size="sm" variant="primary" onClick={() => file.current?.click()}><Upload size={14} /> Upload a day</Btn>
        </>}>
        {!data ? <Loading /> : (
          <DataGrid rows={rows} testId="periods-grid" height={rows.length > 14 ? 560 : "auto"} columns={[
            col("label", "Date", "text"), col("filename", "File", "text", { flex: 2 }), col("row_count", "Rows", "int"),
            col("warnings", "Status", "text", { render: (p) => (p.warnings && p.warnings.length ? <span className="chip warn">{p.warnings[0]}</span> : <span className="muted">ok</span>), flex: 2 }),
            col("del", "", "text", { width: 70, flex: 0.3, render: (p) => <button className="icon-btn" data-del={p.period} title="Delete this day" onClick={(e) => { e.stopPropagation(); del(p.period); }}><Trash2 size={15} /></button> }),
          ]} />
        )}
      </Card>
    </div>
  );
}
export { doUpload };
