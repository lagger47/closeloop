import { useEffect, useRef, useState } from "react";
import { Upload, Search, Plus } from "lucide-react";
import { useApp } from "../lib/store";
import { getJSON, sendJSON, uploadFile } from "../lib/api";
import { useFetch } from "../lib/drills";
import { Card, Btn, Loading, ErrorNote } from "../components/ui";
import { DataGrid, col } from "../components/DataGrid";

const COLS = [
  col("customer_no", "Customer #", "text", { pinned: true, editable: true }), col("customer", "Name", "text", { editable: true, flex: 2 }),
  col("credit_analyst", "Credit analyst", "text", { editable: true }), col("dispute_analyst", "Dispute analyst", "text", { editable: true }),
  col("email", "Email", "text", { editable: true, flex: 1.6 }),
];

export function MappingPage() {
  const { ws, rev, toast, loadReport } = useApp();
  const [n, setN] = useState(0);
  const { data, error } = useFetch(() => getJSON(`/api/workspaces/${ws.id}/analysts`), [ws.id, rev, n]);
  const [rows, setRows] = useState<any[]>([]);
  const [dirty, setDirty] = useState(false);
  const [q, setQ] = useState("");
  const file = useRef<HTMLInputElement>(null);
  useEffect(() => { if (data) { setRows(data.rows.map((r: any) => ({ ...r }))); setDirty(false); } }, [data]);
  if (error) return <ErrorNote msg={error} />;
  if (!data) return <Loading what="the mapping" />;
  const save = async () => {
    try {
      await sendJSON(`/api/workspaces/${ws.id}/analysts`, "PUT", { rows: rows.filter((r) => String(r.customer_no || "").trim()) });
      toast("Mapping saved", "good"); setDirty(false); loadReport();
    } catch (e) { toast((e as Error).message, "err"); }
  };
  return (
    <div className="page">
      <Card title="Customer → analyst mapping"
        sub={<>{data.count} customers{data.filename ? ` · from ${data.filename}` : ""}. Each customer is credited to its credit analyst; disputes to its dispute analyst. Click a cell to edit, or upload a new file.</>}
        actions={<>
          <input ref={file} type="file" id="amap-file" hidden accept=".csv,.tsv,.txt,.xlsx,.xls" onChange={async (e) => {
            const f = e.target.files && e.target.files[0]; e.target.value = "";
            if (!f) return;
            try { const res: any = await uploadFile(`/api/workspaces/${ws.id}/analysts/upload`, f); toast(`Mapping updated: ${res.count} customers`, "good"); setN(n + 1); loadReport(); }
            catch (err) { toast((err as Error).message, "err"); }
          }} />
          <Btn size="sm" onClick={() => file.current?.click()}><Upload size={14} /> Upload mapping</Btn>
          <Btn size="sm" variant="primary" id="amap-save" disabled={!dirty} onClick={save}>Save edits</Btn>
        </>}>
        {rows.length ? <>
          <div className="mb-3 flex items-center gap-2">
            <label className="search-box"><Search size={14} /><input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search customers or analysts" /></label>
            <Btn size="sm" onClick={() => { setRows([{ customer_no: "", customer: "", credit_analyst: "", dispute_analyst: "", email: "" }, ...rows]); setDirty(true); }}><Plus size={14} /> Add row</Btn>
            {dirty && <span className="chip warn">Unsaved changes</span>}
          </div>
          <DataGrid rows={rows} columns={COLS} quickFilter={q} height={600} testId="amap-grid"
            onCellEdit={() => setDirty(true)} />
        </> : <p className="muted">No mapping yet. Upload a file with Customer, Credit Analyst and Dispute Analyst columns.</p>}
      </Card>
    </div>
  );
}
