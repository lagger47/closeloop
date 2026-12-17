import { useEffect, useState } from "react";
import { money, pct, num, orderBuckets } from "./format";
import { useApp } from "./store";
import { getJSON, qs } from "./api";
import type { DrillDesc } from "../components/ui";

const METRICS: [string, string, (v: any) => string][] = [
  ["open", "Total AR", money], ["current", "Current", money], ["past_due", "Past due", money],
  ["pastdue_pct", "Past due %", pct], ["collected", "Collected (day)", money],
  ["collected_pastdue", "Collected past due (day)", money],
  ["collected_mtd", "Collected (MTD)", money], ["collected_pastdue_mtd", "Collected past due (MTD)", money],
  ["deductions", "Deductions open", money],
  ["deductions_resolved", "Deductions resolved", money], ["deductions_resolved_mtd", "Deductions resolved (MTD)", money],
  ["credits", "Credit memos", money], ["ptp", "Promised to pay", money], ["accounts", "Open items", num], ["customers", "Customers", num],
];

/* a dimension bar (analyst / customer / region / …): its full metric breakdown + focus-the-slice */
export function dimDrill(r: any, dim: string): DrillDesc {
  const s = useApp.getState();
  const rep = s.report || {};
  const canFocus = (rep.filter_options || []).some((o: any) => o.key === dim);
  return {
    title: String(r.name),
    sub: `${s.dimLabel(dim)} · as of ${rep.period_label || rep.as_of || ""}`,
    table: METRICS.filter(([k]) => r[k] !== undefined).map(([k, lbl, f]) => [lbl, r[k] == null ? "—" : f(r[k])]),
    note: "Total AR is this slice's open-item amount, net of credit memos and deductions. “Collected” and “Deductions resolved” are the day-on-day drops in its books.",
    focus: canFocus ? { column: dim, value: String(r.name) } : null,
  };
}

/* a day on a trend line or daily bar: that day's figures and how they moved from the day before */
export function dayDrill(p: any, i: number, points: any[]): DrillDesc {
  const prev = i > 0 ? points[i - 1] : null;
  const defs: [string, string, (v: any) => string][] = [["open", "Total AR", money], ["past_due", "Past due", money],
    ["collected", "Collected", money], ["deductions_resolved", "Deductions resolved", money],
    ["target", "Baseline target", money], ["attainment", "Attainment", pct]];
  const table = defs.filter(([k]) => p[k] != null).map(([k, lbl, f]) => {
    let cell = f(p[k]);
    if (prev && prev[k] != null && (k === "open" || k === "past_due")) {
      const d = p[k] - prev[k];
      cell += `  (${d >= 0 ? "+" : "−"}${money(Math.abs(d), { compact: true })} vs prev)`;
    }
    return [lbl, cell] as [string, string];
  });
  const bb = p.by_bucket || {};
  const split = orderBuckets(Object.keys(bb)).map((b) => ({ label: b, amount: bb[b] })).filter((x) => x.amount);
  return {
    title: p.date, sub: prev ? `vs previous day · ${prev.date}` : "first day of history",
    table, split: split.length ? split : null, splitTitle: "Collected that day, by aging bucket",
    note: prev ? "“Collected” is how far the invoice book fell from the previous snapshot; the past-due figure shows how the overdue balance moved."
      : "This is the first snapshot, so there's no previous day to measure collections against yet.",
  };
}

export function moveDrill(mv: any): DrillDesc {
  return {
    title: "AR movement", sub: "opening → closing, reconciled",
    table: [["Opening AR (prior day)", money(mv.opening)], ["− Collections", "−" + money(mv.collected)],
      ["+ Net new & adjustments", (mv.net_new >= 0 ? "+" : "−") + money(Math.abs(mv.net_new))],
      ["= Closing AR (this day)", money(mv.closing)]],
    note: "Closing = Opening − Collections + Net new & adjustments. “Net new” is the residual that makes the day reconcile: new invoices raised, less credits and write-offs.",
  };
}

/* Fetch on mount and whenever deps change; a late answer for stale deps is dropped. */
export function useFetch<T = any>(fn: (() => Promise<T>) | null, deps: unknown[]) {
  const [st, setSt] = useState<{ data: T | null; error: string | null; loading: boolean }>({ data: null, error: null, loading: true });
  useEffect(() => {
    if (!fn) return;
    let live = true;
    setSt((s) => ({ ...s, loading: true, error: null }));
    fn().then((data) => { if (live) setSt({ data, error: null, loading: false }); },
      (e) => { if (live) setSt({ data: null, error: String(e.message || e), loading: false }); });
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return st;
}

/* The leader pack (/leaders) feeds Month, Collections, Disputes and Leaders — the same data the downloads carry. */
export function useLeaders() {
  // rev bumps after every report load (day change, upload, mapping edit), so this follows the day on screen
  const ws = useApp((s) => s.ws), rev = useApp((s) => s.rev);
  return useFetch(ws ? () => getJSON(`/api/workspaces/${ws.id}/leaders${qs({ as_of: useApp.getState().asOf })}`) : null, [ws && ws.id, rev]);
}
