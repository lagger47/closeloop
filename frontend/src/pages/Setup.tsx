import { useEffect, useState } from "react";
import { Plus, Trash2, X } from "lucide-react";
import { useApp } from "../lib/store";
import { getJSON, sendJSON } from "../lib/api";
import { useFetch } from "../lib/drills";
import { compact, num } from "../lib/format";
import { Card, Btn, Loading, ErrorNote, LinkBtn, cx } from "../components/ui";

function Preview({ preview }: { preview: any }) {
  if (preview && preview.error) return <p className="setup-alert">{preview.error}</p>;
  if (!preview || !preview.types || !preview.types.length) return <p className="muted">Save to see how rows classify.</p>;
  return (
    <div className="flex flex-wrap gap-2">
      {preview.types.map((t: any) => <span key={t.label} className={cx("chip", t.collectible && "good")}>{t.label}: {num(t.rows)} rows · {compact(t.amount)}{t.collectible ? " · counts as AR" : ""}</span>)}
    </div>
  );
}

export function SetupPage() {
  const { ws, rev, meta, setupNotice, toast } = useApp();
  const { data, error } = useFetch(() => getJSON(`/api/workspaces/${ws.id}/mapping`), [ws.id, rev]);
  const [m, setM] = useState<any>(null);
  const [preview, setPreview] = useState<any>(null);
  useEffect(() => { if (data) { setM(JSON.parse(JSON.stringify(data.mapping))); setPreview(data.preview); } }, [data]);
  if (error) return <ErrorNote msg={error} />;
  if (!data || !m) return <Loading what="the mapping" />;
  const cols: string[] = data.columns;
  const roles: any[] = data.roles;
  const mapped = roles.filter((r) => m[r.key]).length;
  const rules: any[] = m.rules || [];
  const upd = (fn: (x: any) => void) => { const next = JSON.parse(JSON.stringify(m)); fn(next); setM(next); };
  const save = async () => {
    if (!m.amount) { toast("Choose the open item amount column first.", "err"); return; }
    try {
      const res: any = await sendJSON(`/api/workspaces/${ws.id}/mapping`, "PUT", { mapping: m });
      setPreview(res.preview);
      if (res.preview && res.preview.error) { toast("Saved, but rows didn't classify — see the preview.", "err"); return; }
      useApp.setState({ setupNotice: null });
      toast("Mapping saved", "good");
      useApp.getState().loadReport();
    } catch (e) { toast((e as Error).message, "err"); }
  };
  return (
    <div className="page">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wider text-[var(--brand)]">Columns &amp; rules</p>
          <h2 className="text-xl font-bold">How CloseLoop reads your report</h2>
          <p className="muted mt-1 max-w-3xl text-[13.5px]">Two steps: map the columns that carry each role, then set the rules that decide which rows are collectible invoices versus credits, deductions and payments. Only <b>invoices</b> count toward AR and collections.</p>
        </div>
        <Btn variant="primary" id="setup-save" onClick={save}>Save &amp; apply</Btn>
      </div>
      {setupNotice && <div className="setup-alert"><b>One quick step:</b> {setupNotice} Pick it under <b>Open item amount</b> below, then <b>Save &amp; apply</b>.</div>}
      <Card>
        <details open={mapped <= roles.filter((r) => r.req).length || !!setupNotice}>
          <summary className="flex cursor-pointer flex-wrap items-baseline justify-between gap-2"><h3 className="text-[15px] font-semibold">1 · Column mapping</h3>
            <span className="muted text-[13px]">{mapped} of {roles.length} mapped — usually auto-detected</span></summary>
          <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {roles.map((role) => (
              <label key={role.key} className={cx("field rounded-xl border p-3", m[role.key] ? "border-[var(--line)]" : role.req ? "border-[var(--bad)]" : "border-dashed border-[var(--line-strong)]")}>
                <span>{role.label}{role.req ? " *" : ""}{role.hint && <small className="block font-normal text-[var(--muted)]">{role.hint}</small>}</span>
                <select data-role={role.key} value={m[role.key] || ""} onChange={(e) => upd((x) => { x[role.key] = e.target.value || undefined; })}>
                  <option value="">— none —</option>
                  {cols.map((c) => <option key={c} value={c}>{c}</option>)}
                </select>
              </label>
            ))}
          </div>
        </details>
      </Card>
      <Card title="2 · Row classification rules" sub="Checked top to bottom — the first rule a row matches wins. Anything unmatched becomes the fallback type below."
        actions={<Btn size="sm" id="rule-add" onClick={() => upd((x) => { (x.rules = x.rules || []).push({ label: "New rule", type: "deduction", match: "any", when: [{ column: cols[0], op: "in", value: "" }] }); })}><Plus size={14} /> Add rule</Btn>}>
        <div className="space-y-3">
          {rules.map((rule, ri) => (
            <div key={ri} className="rule">
              <div className="flex flex-wrap items-center gap-2">
                <span className="grid h-6 w-6 place-items-center rounded-full bg-[var(--sunken)] text-xs font-bold">{ri + 1}</span>
                <input className="input w-56" value={rule.label || ""} placeholder="Rule name" onChange={(e) => upd((x) => { x.rules[ri].label = e.target.value; })} />
                <span className="muted text-[13px]">→ classify as</span>
                <select className="input" value={rule.type} onChange={(e) => upd((x) => { x.rules[ri].type = e.target.value; })}>
                  {meta.types.map((t: any) => <option key={t.type} value={t.type}>{t.label}</option>)}
                </select>
                <button className="icon-btn ml-auto" title="Delete rule" onClick={() => upd((x) => { x.rules.splice(ri, 1); })}><Trash2 size={15} /></button>
              </div>
              <div className="mt-2 flex flex-wrap items-start gap-2 pl-8 text-[13px]">
                <span className="muted pt-2">when
                  <select className="input mx-1 !h-8" value={rule.match} onChange={(e) => upd((x) => { x.rules[ri].match = e.target.value; })}>
                    <option value="any">any</option><option value="all">all</option></select> of:</span>
                <div className="flex flex-1 flex-col gap-2">
                  {(rule.when || []).map((c: any, ci: number) => (
                    <div key={ci} className="flex flex-wrap items-center gap-2">
                      <select className="input !h-8" value={c.column} onChange={(e) => upd((x) => { x.rules[ri].when[ci].column = e.target.value; })}>
                        {cols.map((cc) => <option key={cc}>{cc}</option>)}</select>
                      <select className="input !h-8" value={c.op} onChange={(e) => upd((x) => { x.rules[ri].when[ci].op = e.target.value; })}>
                        {meta.ops.map((o: any) => <option key={o.op} value={o.op}>{o.label}</option>)}</select>
                      <input className="input !h-8 w-56" placeholder="e.g. DG, DA" defaultValue={[].concat(c.value).join(", ")}
                        onBlur={(e) => upd((x) => { const v = e.target.value; x.rules[ri].when[ci].value = v.includes(",") ? v.split(",").map((s) => s.trim()).filter(Boolean) : v; })} />
                      <button className="icon-btn" title="Remove condition" onClick={() => upd((x) => { x.rules[ri].when.splice(ci, 1); })}><X size={14} /></button>
                    </div>
                  ))}
                  <LinkBtn onClick={() => upd((x) => { x.rules[ri].when.push({ column: cols[0], op: "in", value: "" }); })}>+ condition</LinkBtn>
                </div>
              </div>
            </div>
          ))}
          {!rules.length && <p className="muted text-[13.5px]">No rules yet — every row is treated as an invoice. Add a rule to carve out credits, deductions or payments.</p>}
        </div>
        <label className="field inline mt-4"><span>Unmatched rows are</span>
          <select id="default-type" value={m.default_type || "invoice"} onChange={(e) => upd((x) => { x.default_type = e.target.value; })}>
            {meta.types.map((t: any) => <option key={t.type} value={t.type}>{t.label}</option>)}</select></label>
      </Card>
      <Card title="3 · Preview" sub="How today's rows classify with these settings."><div id="setup-preview"><Preview preview={preview} /></div></Card>
    </div>
  );
}
