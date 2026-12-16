import { useEffect, useRef, useState } from "react";
import { useApp } from "./lib/store";
import { getJSON } from "./lib/api";
import { useUI } from "./lib/theme";
import { Sidebar, Topbar, Tabs, FilterBar, UploadDialog, NewPortfolioDialog, loadDemo, doUpload } from "./components/Shell";
import { Overlays, Toasts, useOverlay } from "./components/ui";
import { HomePage, WelcomePage, EmptyPage } from "./pages/Home";
import { Overview } from "./pages/Overview";
import { MonthPage } from "./pages/Month";
import { CollectionsPage } from "./pages/Collections";
import { DisputesPage } from "./pages/Disputes";
import { AnalystsPage } from "./pages/Analysts";
import { CfoPage } from "./pages/Cfo";
import { BreakdownPage } from "./pages/Breakdown";
import { LeadersPage } from "./pages/Leaders";
import { CustomersPage } from "./pages/Customers";
import { MappingPage } from "./pages/Mapping";
import { SetupPage } from "./pages/Setup";
import { UploadsPage } from "./pages/Uploads";
import { Loading } from "./components/ui";

/* Hash router: #/home or #/w/<id>. With no hash, reopen the last view (browser) or ask the server which
   portfolio to open (packaged webview without persistent storage). */
async function route() {
  const s = useApp.getState();
  if (!location.hash) {
    const last = localStorage.getItem("cl-last-route");
    if (last) history.replaceState(null, "", last);
    else {
      try {
        const st: any = await getJSON("/api/start");
        if (st && st.workspace) history.replaceState(null, "", "#/w/" + st.workspace);
      } catch { /* fall through to home */ }
    }
  }
  const m = (location.hash || "#/home").match(/^#\/w\/([a-z0-9]+)/i);
  if (m) {
    const wid = m[1];
    localStorage.setItem("cl-last-route", "#/w/" + wid);
    fetch(`/api/workspaces/${wid}/opened`, { method: "POST" }).catch(() => {});
    const ok = await s.openWorkspace(wid);
    if (!ok) { localStorage.removeItem("cl-last-route"); location.hash = "#/home"; }
  } else {
    localStorage.setItem("cl-last-route", "#/home");
    useApp.setState({ ws: null, report: null, view: "home" });
  }
}

const PAGES: Record<string, () => React.ReactElement> = {
  overview: Overview, cfo: CfoPage, month: MonthPage, collections: CollectionsPage, disputes: DisputesPage,
  analysts: AnalystsPage, breakdown: BreakdownPage, leaders: LeadersPage, customers: CustomersPage,
  mapping: MappingPage, setup: SetupPage, uploads: UploadsPage,
};

export default function App() {
  const { view, tab, report, ws, toasts, reportLoading } = useApp();
  const [newOpen, setNewOpen] = useState(false);
  const [pending, setPending] = useState<File | null>(null);
  const [drag, setDrag] = useState(false);
  const dragc = useRef(0);

  useEffect(() => {
    const up = (e: Event) => setPending((e as CustomEvent<File>).detail);
    document.addEventListener("cl-upload", up);
    return () => document.removeEventListener("cl-upload", up);
  }, []);
  useEffect(() => {
    (async () => {
      const meta = await getJSON("/api/meta");
      useApp.setState({ meta });
      await useApp.getState().loadWorkspaces();
      route();
    })();
    window.addEventListener("hashchange", route);
    // "Focus the dashboard on …" from any drill: filter to that slice and open the Breakdown.
    useOverlay.setState({ onFocus: (f) => {
      const s = useApp.getState();
      useApp.setState({ tab: "breakdown", bdDim: f.column });
      s.setFilters([...s.filters.filter((x) => x.column !== f.column), { column: f.column, op: "in", value: [f.value] }]);
    } });
    const key = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (t.matches("input,select,textarea,[contenteditable]")) return;
      const s = useApp.getState();
      if (e.key === "[") s.stepDay(-1);
      else if (e.key === "]") s.stepDay(1);
      else if (e.key === "\\") useUI.getState().setRail(!useUI.getState().rail);
      else if (e.key.toLowerCase() === "u" && s.ws && !e.ctrlKey && !e.metaKey) document.getElementById("file-upload")?.click();
    };
    window.addEventListener("keydown", key);
    return () => { window.removeEventListener("hashchange", route); window.removeEventListener("keydown", key); };
  }, []);

  const Page = PAGES[tab] || Overview;
  return (
    <div className="app"
      onDragEnter={(e) => { if (ws && e.dataTransfer.types.includes("Files")) { dragc.current++; setDrag(true); } }}
      onDragOver={(e) => e.preventDefault()}
      onDragLeave={() => { if (--dragc.current <= 0) setDrag(false); }}
      onDrop={(e) => { e.preventDefault(); dragc.current = 0; setDrag(false); const f = e.dataTransfer.files[0]; if (ws && f) setPending(f); }}>
      <Sidebar onNew={() => setNewOpen(true)} onDemo={loadDemo} />
      <main className="main" id="main">
        {view === "loading" && <div className="pt-8"><Loading /></div>}
        {view === "home" && <HomePage />}
        {view === "welcome" && <WelcomePage onNew={() => setNewOpen(true)} />}
        {view === "empty" && <><Topbar onUpload={setPending} /><EmptyPage onFile={setPending} /></>}
        {view === "report" && ws && (
          <>
            <Topbar onUpload={setPending} />
            {report && <FilterBar />}
            <Tabs />
            <div className={reportLoading && report ? "opacity-60 transition-opacity" : "transition-opacity"} id="panel">
              {report || ["setup", "uploads", "mapping"].includes(tab) ? <Page key={tab} /> : <Loading />}
            </div>
          </>
        )}
      </main>
      <Overlays />
      <Toasts items={toasts} />
      <UploadDialog file={pending} onClose={() => setPending(null)} />
      <NewPortfolioDialog open={newOpen} onClose={() => setNewOpen(false)} />
      {drag && <div className="drop-overlay">Drop to load this day</div>}
    </div>
  );
}

export { doUpload };
