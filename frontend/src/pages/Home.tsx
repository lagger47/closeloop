import { useEffect, useRef } from "react";
import { Check, UploadCloud } from "lucide-react";
import { useApp } from "../lib/store";
import { getJSON } from "../lib/api";
import { useFetch } from "../lib/drills";
import { compact, pct, setCurrency } from "../lib/format";
import { Btn, Loading, cx } from "../components/ui";
import { loadDemo } from "../components/Shell";

const WHY: [string, string, string][] = [
  ["Setup", "Download, unzip, run — no server, no license, no account.", "An IT project: gateway, published dataset, a paid licence per viewer."],
  ["Daily refresh", "Point it at your OneDrive/SharePoint-synced AR folder — each new day imports itself.", "A scheduled refresh you build, host and keep alive."],
  ["Privacy", "Runs on your laptop; the data never leaves the machine.", "Data is published to a cloud workspace / tenant to be useful."],
  ["Insight", "Writes the executive summary and flags what to chase today.", "Draws charts — you read and interpret them yourself."],
  ["Collections math", "Collections & deductions-resolved are derived from the day-on-day change — no payments feed needed.", "Needs a cash-application feed wired in to model collections."],
  ["Leadership pack", "One click to a formatted Excel workbook and a print-to-PDF report.", "Export is an add-on, often per page or per user."],
];

export function HomePage() {
  const workspaces = useApp((s) => s.workspaces);
  const { data, loading } = useFetch(() => getJSON("/api/portfolio"), [workspaces.length]);
  useEffect(() => { if (data && !data.workspaces.length) useApp.setState({ view: "welcome" }); }, [data]);
  if (loading || !data) return <div className="pt-8"><Loading /></div>;
  setCurrency("USD");
  return (
    <div className="pt-8">
      <p className="text-xs font-semibold uppercase tracking-wider text-[var(--brand)]">{data.company}</p>
      <h1 className="mt-1 text-3xl font-bold tracking-tight">Receivables overview</h1>
      <div className="mt-6 grid gap-4 [grid-template-columns:repeat(auto-fill,minmax(320px,1fr))]">
        {data.workspaces.map((c: any) => {
          const w = c.workspace;
          const empty = c.open == null;
          return (
            <button key={w.id} className="port-card" data-go={w.id} onClick={() => { location.hash = "#/w/" + w.id; }}>
              {!empty && <span className="chip">AR · as of {c.as_of}</span>}
              <h3 className="mt-2 text-lg font-semibold">{w.name}</h3>
              {empty ? <p className="muted mt-1 text-sm">No data yet — open to upload the first day.</p> : (
                <div className="mt-3 grid grid-cols-3 gap-3">
                  <div><div className="text-xs text-[var(--muted)]">Total AR</div><div className="text-lg font-semibold">{compact(c.open)}</div></div>
                  <div><div className="text-xs text-[var(--muted)]">Past due</div><div className="text-lg font-semibold">{compact(c.past_due)}</div>
                    <div className={cx("text-xs font-semibold", c.pastdue_pct > 0.2 ? "text-[var(--bad)]" : "text-[var(--muted)]")}>{pct(c.pastdue_pct)}</div></div>
                  <div><div className="text-xs text-[var(--muted)]">Collected</div><div className="text-lg font-semibold">{compact(c.collected)}</div></div>
                </div>
              )}
            </button>
          );
        })}
      </div>
      <details className="card mt-8">
        <summary className="flex cursor-pointer flex-wrap items-center justify-between gap-2">
          <span className="font-semibold">Why CloseLoop, not a BI dashboard?</span>
          <span className="text-xs text-[var(--muted)]">Offline · self-updating · reads the book for you</span>
        </summary>
        <table className="plain mt-4">
          <thead><tr><th></th><th>CloseLoop AR</th><th>A typical BI dashboard</th></tr></thead>
          <tbody>{WHY.map(([k, a, b]) => (
            <tr key={k}><th scope="row" className="!text-[var(--ink)]">{k}</th>
              <td><span className="mr-1.5 inline-flex text-[var(--good)]"><Check size={14} /></span>{a}</td><td className="muted">{b}</td></tr>
          ))}</tbody>
        </table>
        <p className="muted mt-3 text-[13px]">CloseLoop is purpose-built for one job — the daily global AR report — so it ships the receivables logic (past due, collections, deductions, concentration, targets) in the box instead of asking you to build it.</p>
      </details>
    </div>
  );
}

export function WelcomePage({ onNew }: { onNew: () => void }) {
  const mods: [string, string][] = [
    ["Management overview", "Total AR, past-due %, collections and deductions — with a 30-day trend, aging and top performers."],
    ["Any dimension", "Analyst, region, plant, BU, product group, country, customer group or customer — switch the lens in one click."],
    ["Team lead view", "Filter to one region or team and see every analyst in it ranked, with their past-due and collections."],
    ["Top 5, filters, drill-downs", "Top customers and performers, with filters that apply across every view."],
    ["Analyst mapping", "Keep the customer → credit/dispute analyst mapping in the app — edit it or upload a new file any time."],
    ["Your rules", "Set the classification rules once (by document type, posting key, anything) and the numbers follow."],
  ];
  return (
    <div className="mx-auto max-w-4xl pt-16">
      <p className="text-xs font-semibold uppercase tracking-wider text-[var(--brand)]">CloseLoop AR</p>
      <h1 className="mt-2 text-4xl font-bold leading-tight tracking-tight">Your whole receivables book, in every view that matters.</h1>
      <p className="mt-4 max-w-2xl text-[15.5px] text-[var(--ink-2)]">Upload the global AR report each day. CloseLoop turns it into management views — AR by analyst, region, plant and customer; past-due and collections; deductions raised and resolved.</p>
      <div className="mt-6 flex flex-wrap gap-3">
        <Btn variant="primary" className="btn-lg" id="btn-demo-hero" onClick={loadDemo}>Load the demo portfolio</Btn>
        <Btn className="btn-lg" id="btn-new-hero" onClick={onNew}>Start with my own data</Btn>
      </div>
      <div className="mt-10 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {mods.map(([t, d]) => <div key={t} className="card !p-4"><b className="text-sm">{t}</b><p className="muted mt-1 text-[13px]">{d}</p></div>)}
      </div>
    </div>
  );
}

export function EmptyPage({ onFile }: { onFile: (f: File) => void }) {
  const inp = useRef<HTMLInputElement>(null);
  return (
    <div className="mx-auto max-w-2xl pt-6">
      <p className="muted mb-4">No data yet</p>
      <label className="dropzone" id="dropzone-empty">
        <input ref={inp} type="file" id="file-empty" hidden accept=".csv,.tsv,.txt,.xlsx,.xlsm,.xls"
          onChange={(e) => { const f = e.target.files && e.target.files[0]; if (f) onFile(f); e.target.value = ""; }} />
        <UploadCloud size={40} className="text-[var(--brand)]" />
        <b className="text-base">Drop today's global AR report</b>
        <span className="muted text-sm">CSV, TSV or Excel · one row per open item · upload a new file each day to track collections</span>
        <span className="btn btn-primary mt-2">Choose file</span>
      </label>
      <details className="card mt-4 text-[13.5px]">
        <summary className="cursor-pointer font-semibold">What should the file look like?</summary>
        <p className="mt-2 text-[var(--ink-2)]">The global AR report as your ERP exports it — one row per open item, with columns such as <code>Amount in USD</code>, <code>Account</code>, <code>Name 1</code>, <code>Document Type</code>, <code>Net Due Date</code>, <code>Region</code>, <code>Plant</code>, <code>BU</code> and so on. CloseLoop maps the columns for you; you can adjust them under <b>Columns &amp; rules</b>. Put the date in the file name (e.g. <code>Global_AR_Report_2026-12-11.csv</code>) or it is taken from the file.</p>
      </details>
    </div>
  );
}
