"use strict";
/* CloseLoop AR — single-page dashboard. Vanilla JS, no build step. */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const state = {
  meta: null, workspaces: [], ws: null, report: null,
  dimension: "credit_analyst", filters: [], asOf: null, tab: "overview", topN: null,
  analystDim: "credit_analyst", analyst: null, baseline: null,
  setupNotice: null,
};

/* ------------------------------------------------------------------ api */
async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  if (res.status === 204) return null;
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail || res.statusText || "Request failed");
  return body;
}
const getJSON = (p) => api(p);
const sendJSON = (p, method, data) =>
  api(p, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
async function upload(path, file, extra) {
  const fd = new FormData();
  fd.append("file", file);
  if (extra) for (const [k, v] of Object.entries(extra)) fd.append(k, v);
  return api(path, { method: "POST", body: fd });
}

/* ------------------------------------------------------------------ format */
function curCode() {
  return (state.report && state.report.workspace && state.report.workspace.currency) || "USD";
}
/* money():
   • default  — whole $ with grouping ($1,234,568) for headline figures;
   • compact  — big values in $ terms ($1.2M, $45.6K) for axis ticks and dense labels;
   • precise  — exact value, up to 2 decimals, NO trailing zeros ($1, $2, $1.98, $38,783.71)
                — used in charts (tooltips) and tables, where we never round the number off. */
function money(v, opts = {}) {
  if (v == null || isNaN(v)) return "—";
  const cur = curCode();
  const abs = Math.abs(v);
  const compact = opts.compact && abs >= 1000;
  const maxFrac = compact ? 1 : (opts.precise ? 2 : 0);
  try {
    return new Intl.NumberFormat("en-US", {
      style: "currency", currency: cur, notation: compact ? "compact" : "standard",
      minimumFractionDigits: 0, maximumFractionDigits: maxFrac,
    }).format(v);
  } catch (_) { return (compact ? (v / 1000).toFixed(1) + "k" : Math.round(v).toLocaleString()); }
}
/* exact money for chart tooltips / data readouts — never rounded */
const moneyExact = (v) => money(v, { precise: true });
/* a precise plain number: 1, 2, 1.98 — whole numbers without trailing zeros, else up to 2 dp */
function numExact(v) {
  if (v == null || isNaN(v)) return "—";
  return new Intl.NumberFormat("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 2 }).format(v);
}
const pct = (v) => (v == null || isNaN(v)) ? "—" : (v * 100).toFixed(1) + "%";
const num = (v) => (v == null || isNaN(v)) ? "—" : Math.round(v).toLocaleString();

function toast(msg, kind = "", ms = 3200) {
  const el = document.createElement("div");
  el.className = "toast" + (kind ? " " + kind : "");
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => { el.style.opacity = "0"; setTimeout(() => el.remove(), 300); }, ms);
}

/* ------------------------------------------------------------------ charts (hand-built SVG)
   Colour discipline (see dataviz guidance):
   • a single-measure ranking is ONE series -> one hue, not a rainbow;
   • aging buckets are an ordered severity ramp (fresh green -> critical red), the same everywhere;
   • distinct series (lines) use the validated categorical order. */
const SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
const PALETTE = SERIES;                       // legacy alias
const C_AR = "#257de0", C_PASTDUE = "#ec4647", C_COLLECT = "#00b894", C_TARGET = "#9aa0a6";
const BUCKET_ORDER = ["Current", "1-30", "31-60", "61-90", "91-120", "120+"];
const BUCKET_HEX = { "Current": "#0aac23", "1-30": "#8ab000", "31-60": "#f2a600",
  "61-90": "#f18a59", "91-120": "#ec4647", "120+": "#9d1f20" };
function bucketColor(label) {
  const s = String(label).trim();
  if (BUCKET_HEX[s]) return BUCKET_HEX[s];
  const l = s.toLowerCase();
  if (l.startsWith("current") || l.includes("future") || !l) return BUCKET_HEX.Current;
  if (l.includes("past")) return "#f18a59";
  return "#7a8699";
}
function orderBuckets(labels) {
  const idx = (x) => { const i = BUCKET_ORDER.indexOf(String(x).trim()); return i < 0 ? 90 : i; };
  return (labels || []).slice().sort((a, b) => idx(a) - idx(b));
}
const GRID = (g, y) => `<line x1="${g.padL}" y1="${y}" x2="${g.w - g.padR}" y2="${y}" stroke="var(--grid)"/>`;

function hbars(rows, { value = "open", label = "name", fmt = money, max = null, color = C_AR, top = 12, drill = null } = {}) {
  const data = rows.slice(0, top);
  if (!data.length) return `<p class="muted">No data.</p>`;
  const hi = max != null ? max : Math.max(1, ...data.map((r) => Math.abs(r[value] || 0)));
  const rowH = 30, w = 760, labelW = 156, gap = 94, barW = w - labelW - gap;
  const h = data.length * rowH + 6;
  let svg = `<svg viewBox="0 0 ${w} ${h}" role="img" preserveAspectRatio="xMidYMid meet">`;
  data.forEach((r, i) => {
    const y = i * rowH + 4, v = r[value] || 0, bw = Math.max(2, (Math.abs(v) / hi) * barW);
    const dd = drill ? drillAttr(drill(r)) : "", ck = drill ? " ck" : "";
    // a transparent full-row hit target makes the whole row clickable without stealing the bar's tooltip
    if (drill) svg += `<rect class="ck-row" x="0" y="${y}" width="${w}" height="${rowH}" fill="transparent"${dd}/>`;
    svg += `<text class="bl${ck}" x="0" y="${y + 19}"${dd}>${esc(String(r[label]).slice(0, 24))}</text>`;
    svg += `<rect x="${labelW}" y="${y + 7}" width="${barW}" height="14" rx="4" fill="var(--grid)"/>`;
    svg += `<rect class="hb${ck}" x="${labelW}" y="${y + 7}" width="${bw}" height="14" rx="4" fill="${color}"${dd}><title>${esc(r[label])}: ${esc(fmt(v, { precise: true }))}${drill ? " — click for detail" : ""}</title></rect>`;
    svg += `<text class="lbl" x="${labelW + barW + 8}" y="${y + 19}">${esc(fmt(v, { compact: true }))}</text>`;
  });
  return `<div class="hchart">${svg}</svg></div>`;
}

/* diverging bars for a signed day-over-day change (movement vs a compare day).
   goodDown=true → a fall is healthy (green left), a rise is red right (open AR, past due, deductions). */
function divBars(rows, { value = "delta", label = "name", fmt = money, goodDown = false, top = 12 } = {}) {
  const data = rows.slice(0, top);
  if (!data.length) return `<p class="muted">No change to show.</p>`;
  const hi = Math.max(1, ...data.map((r) => Math.abs(r[value] || 0)));
  const rowH = 30, w = 760, labelW = 150, numW = 96, mid = labelW + (w - labelW - numW) / 2, half = (w - labelW - numW) / 2 - 6;
  const h = data.length * rowH + 6;
  let svg = `<svg viewBox="0 0 ${w} ${h}" role="img" preserveAspectRatio="xMidYMid meet">`;
  svg += `<line x1="${mid}" y1="2" x2="${mid}" y2="${h - 4}" stroke="var(--grid)"/>`;
  data.forEach((r, i) => {
    const y = i * rowH + 4, d = r[value] || 0, bw = (Math.abs(d) / hi) * half;
    const healthy = goodDown ? d < 0 : d > 0;
    const col = d === 0 ? "var(--grid)" : (healthy ? "var(--good)" : "var(--bad)");
    const x = d >= 0 ? mid : mid - bw;
    svg += `<text class="bl" x="0" y="${y + 19}">${esc(String(r[label]).slice(0, 22))}</text>`;
    svg += `<rect class="hb" x="${x.toFixed(1)}" y="${y + 7}" width="${Math.max(2, bw).toFixed(1)}" height="14" rx="4" fill="${col}"><title>${esc(r[label])}: ${d >= 0 ? "+" : "−"}${esc(fmt(Math.abs(d), { precise: true }))}</title></rect>`;
    svg += `<text class="lbl" x="${w - numW + 8}" y="${y + 19}" fill="${col}">${d >= 0 ? "+" : "−"}${esc(fmt(Math.abs(d), { compact: true }))}</text>`;
  });
  return `<div class="hchart">${svg}</svg></div>`;
}

function lineChart(points, series, { h = 230, drill = null, dated = false } = {}) {
  if (!points.length) return `<p class="muted">No history yet.</p>`;
  const g = { w: 760, padL: 56, padR: 16 }, padT = 14, padB = 28;
  // dated: space points by calendar date, so a 10-day gap between uploads looks like 10 days
  const ts = points.map((p) => Date.parse(p.date));
  const useDates = dated && ts.every((t) => !Number.isNaN(t)) && ts[ts.length - 1] > ts[0];
  const xs = points.map((_, i) => g.padL + (useDates ? (ts[i] - ts[0]) / (ts[ts.length - 1] - ts[0])
    : i / Math.max(1, points.length - 1)) * (g.w - g.padL - g.padR));
  const allVals = series.flatMap((s) => points.map((p) => p[s.key] || 0));
  const hi = Math.max(1, ...allVals), lo = Math.min(0, ...allVals);
  const y = (v) => padT + (1 - (v - lo) / (hi - lo || 1)) * (h - padT - padB);
  const dayAttr = drill ? points.map((p, i) => drillAttr(drill(p, i))) : null;   // one index per day
  let svg = `<svg viewBox="0 0 ${g.w} ${h}" role="img" preserveAspectRatio="xMidYMid meet">`;
  for (let k = 0; k <= 3; k++) {
    const gy = padT + (k / 3) * (h - padT - padB), gv = hi - (k / 3) * (hi - lo);
    svg += GRID(g, gy) + `<text class="bl" x="0" y="${gy + 4}">${esc(money(gv, { compact: true }))}</text>`;
  }
  // transparent column hit targets (behind the lines) so a click anywhere on a day opens that day,
  // while the dots stay on top and keep their own hover tooltips.
  if (drill) points.forEach((p, i) => {
    const cw = (g.w - g.padL - g.padR) / Math.max(1, points.length);
    svg += `<rect class="ck-col ck" x="${(xs[i] - cw / 2).toFixed(1)}" y="${padT}" width="${cw.toFixed(1)}" height="${(h - padT - padB).toFixed(1)}" fill="transparent"${dayAttr[i]}/>`;
  });
  series.forEach((s, si) => {
    const c = s.color || SERIES[si % SERIES.length];
    let started = false;
    const d = points.map((p, i) => {
      if (p[s.key] == null) { started = false; return ""; }           // a missing value breaks the line
      const cmd = started ? "L" : "M"; started = true;
      return `${cmd}${xs[i].toFixed(1)},${y(p[s.key]).toFixed(1)}`;
    }).join(" ");
    svg += `<path d="${d}" fill="none" stroke="${c}" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round"${s.dash ? ` stroke-dasharray="5 4"` : ""}/>`;
    points.forEach((p, i) => {
      if (p[s.key] == null) return;
      const note = s.note ? s.note(p) : "";
      svg += `<circle class="${drill ? "ck " : ""}pt" cx="${xs[i].toFixed(1)}" cy="${y(p[s.key]).toFixed(1)}" r="${s.dash ? 3 : 3}" fill="${c}"${dayAttr ? dayAttr[i] : ""}><title>${esc(p.date)} · ${esc(s.label)}: ${esc(money(p[s.key], { precise: true }))}${note ? " — " + esc(note) : ""}</title></circle>`;
    });
  });
  points.forEach((p, i) => {
    const tooClose = useDates && i > 0 && i < points.length - 1 && xs[i + 1] - xs[i] < 34;
    if ((useDates ? !tooClose : i % Math.ceil(points.length / 7) === 0) || i === points.length - 1)
      svg += `<text class="bl" x="${xs[i]}" y="${h - 8}" text-anchor="middle">${esc((p.date || "").slice(5))}</text>`;
  });
  svg += `</svg>`;
  const legend = series.map((s, si) => `<span class="lg"><i style="background:${s.color || SERIES[si % SERIES.length]}"></i>${esc(s.label)}</span>`).join("");
  return `<div class="hchart">${svg}</div><div class="chart-legend">${legend}</div>`;
}

function dailyBars(points, key, { color = C_COLLECT, fmt = money, h = 150, drill = null } = {}) {
  if (!points.length) return "";
  const g = { w: 760, padL: 56, padR: 16 }, padT = 10, padB = 26;
  const hi = Math.max(1, ...points.map((p) => p[key] || 0));
  const bw = (g.w - g.padL - g.padR) / points.length * 0.62;
  let svg = `<svg viewBox="0 0 ${g.w} ${h}" role="img" preserveAspectRatio="xMidYMid meet">`;
  for (let k = 0; k <= 2; k++) {
    const gy = padT + (k / 2) * (h - padT - padB), gv = hi - (k / 2) * hi;
    svg += GRID(g, gy) + `<text class="bl" x="0" y="${gy + 4}">${esc(money(gv, { compact: true }))}</text>`;
  }
  points.forEach((p, i) => {
    const x = g.padL + (i + 0.5) / points.length * (g.w - g.padL - g.padR);
    const bh = ((p[key] || 0) / hi) * (h - padT - padB);
    const dd = drill ? drillAttr(drill(p, i)) : "", ck = drill ? " ck" : "";
    svg += `<rect class="hb${ck}" x="${(x - bw / 2).toFixed(1)}" y="${(h - padB - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(0, bh).toFixed(1)}" rx="2" fill="${color}"${dd}><title>${esc(p.date)}: ${esc(fmt(p[key] || 0, { precise: true }))}</title></rect>`;
    if (i % Math.ceil(points.length / 7) === 0 || i === points.length - 1)
      svg += `<text class="bl" x="${x}" y="${h - 8}" text-anchor="middle">${esc((p.date || "").slice(5))}</text>`;
  });
  return `<div class="hchart">${svg}</svg></div>`;
}

/* daily collections stacked by aging bucket — the "what did they collect, from which bucket, by day" chart */
function stackedDaily(points, buckets, { key = "by_bucket", fmt = money, h = 220, drill = null } = {}) {
  if (!points.length) return `<p class="muted">No history yet.</p>`;
  const bks = orderBuckets(buckets && buckets.length ? buckets : BUCKET_ORDER);
  const g = { w: 760, padL: 56, padR: 16 }, padT = 14, padB = 28, plot = h - padT - padB;
  const totals = points.map((p) => bks.reduce((a, b) => a + ((p[key] || {})[b] || 0), 0));
  const hi = Math.max(1, ...totals);
  const n = points.length, bw = (g.w - g.padL - g.padR) / n * 0.6;
  const dayAttr = drill ? points.map((p, i) => drillAttr(drill(p, i))) : null;   // one index per day
  let svg = `<svg viewBox="0 0 ${g.w} ${h}" role="img" preserveAspectRatio="xMidYMid meet">`;
  for (let k = 0; k <= 3; k++) {
    const gy = padT + (k / 3) * plot, gv = hi - (k / 3) * hi;
    svg += GRID(g, gy) + `<text class="bl" x="0" y="${gy + 4}">${esc(money(gv, { compact: true }))}</text>`;
  }
  points.forEach((p, i) => {
    const cx = g.padL + (i + 0.5) / n * (g.w - g.padL - g.padR), x = cx - bw / 2, bb = p[key] || {};
    const dd = dayAttr ? dayAttr[i] : "", ck = drill ? " ck" : "";
    let accH = 0;
    bks.forEach((b) => {
      const v = bb[b] || 0; if (v <= 0) return;
      const segH = (v / hi) * plot, yTop = (h - padB) - accH - segH;
      svg += `<rect class="hb${ck}" x="${x.toFixed(1)}" y="${yTop.toFixed(1)}" width="${bw.toFixed(1)}" height="${segH.toFixed(1)}" fill="${bucketColor(b)}" stroke="var(--surface)" stroke-width="0.75"${dd}><title>${esc(p.date)} · ${esc(b)}: ${esc(fmt(v, { precise: true }))}</title></rect>`;
      accH += segH;
    });
    if (i % Math.ceil(n / 7) === 0 || i === n - 1)
      svg += `<text class="bl" x="${cx}" y="${h - 8}" text-anchor="middle">${esc((p.date || "").slice(5))}</text>`;
  });
  svg += `</svg>`;
  const legend = bks.map((b) => `<span class="lg"><i style="background:${bucketColor(b)}"></i>${esc(b)}</span>`).join("");
  return `<div class="hchart">${svg}</div><div class="chart-legend">${legend}</div>`;
}

/* one horizontal stacked bar split into labelled segments (aging, collected-by-bucket) */
function splitBar(items, { colorFn = bucketColor, fmt = money } = {}) {
  const list = (items || []).filter((a) => Math.abs(a.amount) > 0);
  if (!list.length) return `<p class="muted">Nothing to show.</p>`;
  const total = list.reduce((a, b) => a + Math.abs(b.amount), 0) || 1;
  const bar = list.map((a) =>
    `<span style="flex:${Math.abs(a.amount)} 0 0;background:${colorFn(a.label)}" title="${esc(a.label)}: ${esc(fmt(a.amount, { precise: true }))}"></span>`).join("");
  const legend = list.map((a) =>
    `<span class="lg"><i style="background:${colorFn(a.label)}"></i>${esc(a.label)} · ${esc(fmt(a.amount, { compact: true }))} (${((Math.abs(a.amount) / total) * 100).toFixed(0)}%)</span>`).join("");
  return `<div class="aging-bar">${bar}</div><div class="chart-legend" style="margin-top:10px">${legend}</div>`;
}
const agingBar = (aging) => splitBar(orderBuckets((aging || []).map((a) => a.label)).map((lbl) => (aging.find((a) => a.label === lbl))));

/* attainment ring (collected ÷ baseline target) */
function ring(p, { size = 104, label = "", sub = "" } = {}) {
  const r = (size - 16) / 2, c = 2 * Math.PI * r, v = Math.max(0, p || 0);
  const col = v >= 1 ? "var(--good)" : v >= 0.7 ? "#e08a00" : "var(--bad)";
  const dash = Math.min(1, v) * c;
  return `<div class="ring"><svg viewBox="0 0 ${size} ${size}" width="${size}" height="${size}">
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--grid)" stroke-width="10"/>
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="${col}" stroke-width="10" stroke-linecap="round"
      stroke-dasharray="${dash.toFixed(1)} ${c.toFixed(1)}" transform="rotate(-90 ${size / 2} ${size / 2})"/>
    <text x="50%" y="50%" text-anchor="middle" dy="0.34em" class="ring-val">${(v * 100).toFixed(0)}%</text></svg>
    ${label ? `<b>${esc(label)}</b>` : ""}${sub ? `<span>${esc(sub)}</span>` : ""}</div>`;
}

/* thin progress bar for a single attainment value (used in the leaderboard) */
/* a share (0–100%) as a neutral bar: for contest rates, where there is no "good" threshold */
function rateBar(p) {
  const v = Math.max(0, p || 0), w = Math.min(100, v * 100);
  return `<span class="rate"><span class="att"><span class="att-fill" style="width:${w.toFixed(0)}%;background:${C_COLLECT}"></span></span>
    <b class="rate-txt">${(v * 100).toFixed(1)}%</b></span>`;
}
function attBar(p) {
  const v = Math.max(0, p || 0), w = Math.min(100, v * 100);
  const col = v >= 1 ? "var(--good)" : v >= 0.7 ? "#e08a00" : "var(--bad)";
  return `<span class="att"><span class="att-fill" style="width:${w.toFixed(0)}%;background:${col}"></span>
    <span class="att-txt">${(v * 100).toFixed(0)}%</span></span>`;
}

/* ------------------------------------------------------------------ KPIs */
/* "2026-12" -> "Dec 2026" (the calendar month the month-to-date figures cover) */
function monthLabel(ym) {
  if (!ym) return "Month";
  const [y, m] = ym.split("-").map(Number);
  return new Date(Date.UTC(y, (m || 1) - 1, 1)).toLocaleString("en-US", { month: "short", year: "numeric", timeZone: "UTC" });
}
function kpi(label, value, foot = "") {
  return `<div class="kpi"><div class="kpi-label">${esc(label)}</div>
    <div class="kpi-value">${value}</div><div class="kpi-foot">${foot}</div></div>`;
}
function delta(cur, prev) {
  if (prev == null || cur == null) return "";
  const d = cur - prev, up = d >= 0;
  const cls = up ? "good" : "bad";
  return `<span class="delta ${cls}">${up ? "▲" : "▼"} ${money(Math.abs(d), { compact: true })}</span>`;
}

/* ------------------------------------------------------------------ click-to-drill
   Any chart mark can carry a data-drill index into DRILL; clicking it opens a panel showing the
   figures behind that bar / point / step — "how this number came to be". The registry is rebuilt
   on every panel render (resetDrill), so indices always match what's on screen. */
let DRILL = [];
let TABLES = [];        // full tables behind chart cards, opened by clicking the chart
function resetDrill() { DRILL = []; TABLES = []; }
/* A chart card whose full table opens on click instead of sitting under the chart.
   Clicking a bar still opens that bar's figures (click-to-drill); clicking anywhere else on the
   card, or "View table", opens every line item. */
function tableCard(title, sub, chartHtml, tableHtml, { count = null, cls = "" } = {}) {
  const i = TABLES.push({ title, sub, html: tableHtml }) - 1;
  const n = count == null ? "" : ` (${num(count)})`;
  return `<div class="card table-card ${cls}" data-table-card="${i}" title="Click to see the full table">
    <div class="card-head"><div><h3>${title}</h3>${sub ? `<p class="sub">${sub}</p>` : ""}</div>
      <button class="link-btn" data-table="${i}">View table${n} ›</button></div>
    ${chartHtml}</div>`;
}
function openTable(i) {
  const t = TABLES[i];
  if (!t) return;
  let host = $("#drill");
  if (!host) {
    host = document.createElement("div");
    host.id = "drill"; host.className = "drill-overlay"; host.hidden = true;
    document.body.appendChild(host);
    host.addEventListener("click", (e) => { if (e.target === host) closeDrill(); });
  }
  host.innerHTML = `<div class="drill-panel wide" role="dialog" aria-modal="true" aria-label="${esc(t.title)}">
      <button class="drill-x" data-drill-close aria-label="Close">✕</button>
      <h3 class="drill-title">${t.title}</h3>
      ${t.sub ? `<div class="drill-sub">${t.sub}</div>` : ""}
      <div class="table-wrap full">${t.html}</div>
      <div class="drill-actions"><button class="btn" data-table-xlsx>Download Excel</button>
        <button class="btn" data-drill-close>Close</button></div>
    </div>`;
  host.hidden = false;
  host.querySelectorAll("[data-drill-close]").forEach((b) => b.onclick = closeDrill);
  host.querySelector("[data-table-xlsx]").onclick = () => exportXlsx();
}
function drillAttr(desc) {            // stamp onto a mark; "" when there's nothing to drill into
  return desc ? ` data-drill="${DRILL.push(desc) - 1}"` : "";
}
function _mcell(r, k, f) {
  if (k === "pastdue_pct" || k === "attainment") return r[k] == null ? "—" : pct(r[k]);
  return f ? f(r[k]) : (r[k] == null ? "—" : r[k]);
}

/* a dimension bar (analyst / customer / region / …): its full metric breakdown + focus-the-slice. */
function dimDrill(r, dim) {
  const canFocus = (state.report.filter_options || []).some((o) => o.key === dim);
  return {
    title: String(r.name),
    sub: `${dimLabel(dim)} · as of ${state.report.period_label || state.report.as_of}`,
    table: METRICS.map(([k, lbl, f]) => [lbl, _mcell(r, k, f)]),
    note: "Total AR is this slice's open-item amount, net of credit memos and deductions. "
        + "“Collected” and “Deductions resolved” are the day-on-day drops in its books.",
    focus: canFocus ? { column: dim, value: String(r.name) } : null,
  };
}

/* a day on a trend line or daily bar: that day's figures and how they moved from the day before. */
function dayDrill(p, i, points) {
  const prev = i > 0 ? points[i - 1] : null;
  const defs = [["open", "Total AR", money], ["past_due", "Past due", money],
    ["collected", "Collected", money], ["deductions_resolved", "Deductions resolved", money],
    ["target", "Baseline target", money], ["attainment", "Attainment", pct]];
  const table = defs.filter(([k]) => p[k] != null).map(([k, lbl, f]) => {
    let cell = k === "attainment" ? pct(p[k]) : f(p[k]);
    if (prev && prev[k] != null && (k === "open" || k === "past_due")) {
      const d = p[k] - prev[k];
      cell += `  (${d >= 0 ? "+" : "−"}${money(Math.abs(d), { compact: true })} vs prev)`;
    }
    return [lbl, cell];
  });
  const bb = p.by_bucket || {};
  const split = orderBuckets(Object.keys(bb)).map((b) => ({ label: b, amount: bb[b] })).filter((x) => x.amount);
  return {
    title: p.date, sub: prev ? `vs previous day · ${prev.date}` : "first day of history",
    table, split: split.length ? split : null, splitTitle: "Collected that day, by aging bucket",
    note: prev ? "“Collected” is how far the invoice book fell from the previous snapshot; the past-due figure shows how the overdue balance moved."
               : "This is the first snapshot, so there's no previous day to measure collections against yet.",
    focus: null,
  };
}

/* a waterfall step: the opening → closing identity behind the AR movement. */
function moveDrill(mv) {
  return {
    title: "AR movement", sub: "opening → closing, reconciled",
    table: [["Opening AR (prior day)", money(mv.opening)],
      ["− Collections", "−" + money(mv.collected)],
      ["+ Net new & adjustments", (mv.net_new >= 0 ? "+" : "−") + money(Math.abs(mv.net_new))],
      ["= Closing AR (this day)", money(mv.closing)]],
    note: "Closing = Opening − Collections + Net new & adjustments. “Net new” is the residual that makes the day reconcile: new invoices raised, less credits and write-offs.",
    focus: null,
  };
}

function openDrill(desc) {
  if (!desc) return;
  let host = $("#drill");
  if (!host) {
    host = document.createElement("div");
    host.id = "drill"; host.className = "drill-overlay"; host.hidden = true;
    document.body.appendChild(host);
    host.addEventListener("click", (e) => { if (e.target === host) closeDrill(); });
  }
  const rows = (desc.table || []).map(([l, v]) =>
    `<tr><td class="dk">${esc(l)}</td><td class="dv">${esc(String(v))}</td></tr>`).join("");
  const split = desc.split && desc.split.length
    ? `<div class="drill-split"><div class="dk">${esc(desc.splitTitle || "Breakdown")}</div>${splitBar(desc.split)}</div>` : "";
  const focus = desc.focus
    ? `<button class="btn primary" data-drill-focus>Focus the dashboard on “${esc(desc.focus.value)}”</button>` : "";
  host.innerHTML = `<div class="drill-panel" role="dialog" aria-modal="true" aria-label="${esc(desc.title)}">
      <button class="drill-x" data-drill-close aria-label="Close">✕</button>
      <h3 class="drill-title">${esc(desc.title)}</h3>
      ${desc.sub ? `<div class="drill-sub">${esc(desc.sub)}</div>` : ""}
      <table class="drill-table"><tbody>${rows}</tbody></table>
      ${split}
      ${desc.note ? `<p class="drill-note">${esc(desc.note)}</p>` : ""}
      <div class="drill-actions">${focus}<button class="btn" data-drill-close>Close</button></div>
    </div>`;
  host.hidden = false;
  host.querySelectorAll("[data-drill-close]").forEach((b) => b.onclick = closeDrill);
  const f = host.querySelector("[data-drill-focus]");
  if (f) f.onclick = () => {
    const { column, value } = desc.focus;
    state.filters = state.filters.filter((x) => x.column !== column).concat([{ column, op: "in", value: [value] }]);
    closeDrill(); state.tab = "breakdown"; loadReport();
  };
}
function closeDrill() { const h = $("#drill"); if (h) h.hidden = true; }

/* ------------------------------------------------------------------ data load */
async function loadWorkspaces() {
  state.workspaces = await getJSON("/api/workspaces");
  renderSidebar();
}

async function loadReport() {
  const ws = state.ws;
  if (!ws) return;
  if (!ws.n_periods) { showView("empty"); return; }
  const params = new URLSearchParams();
  if (state.asOf) params.set("as_of", state.asOf);
  params.set("dimension", state.dimension);
  if (state.filters.length) params.set("filters", JSON.stringify(state.filters));
  if (state.topN) params.set("top_n", state.topN);
  try {
    state.report = await getJSON(`/api/workspaces/${ws.id}/report?${params}`);
    state.asOf = state.report.as_of;
    state.setupNotice = null;
    showView("report");
    renderReport();
  } catch (e) {
    const msg = String(e.message);
    if (msg.includes("Upload")) { showView("empty"); }
    // Any build failure (book can't be valued, stale mapping, odd export) → land on Columns & rules
    // with a plain banner instead of a blank screen or a bare red toast.
    else { showSetupShell(msg); }
  }
}

/* ------------------------------------------------------------------ sidebar */
function wsInitials(name) {
  const parts = String(name || "").trim().split(/[\s/&–-]+/).filter(Boolean);
  if (!parts.length) return "AR";
  return (parts[0][0] + (parts[1] ? parts[1][0] : (parts[0][1] || ""))).toUpperCase();
}
function wsHue(name) {  // stable hue per portfolio so avatars read as identity, not decoration
  let h = 0; const s = String(name || "");
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 360;
  return h;
}
function renderSidebar() {
  const list = $("#ws-list");
  list.innerHTML = state.workspaces.map((w) => {
    const active = state.ws && state.ws.id === w.id ? " active" : "";
    const sub = w.latest_period ? `${w.n_periods} day${w.n_periods === 1 ? "" : "s"} · to ${w.latest_period}` : "No data yet";
    return `<a class="ws-item${active}" href="#/w/${w.id}" title="${esc(w.name)}" data-name="${esc(String(w.name).toLowerCase())}">`
      + `<span class="ws-ava" style="--h:${wsHue(w.name)}" aria-hidden="true">${esc(wsInitials(w.name))}</span>`
      + `<span class="ws-text"><b>${esc(w.name)}</b><small>${esc(sub)}</small></span></a>`;
  }).join("") || `<p class="ws-empty muted">No portfolios yet.</p>`;
  filterSidebar();  // keep any active search applied across re-renders
}
function filterSidebar() {
  const q = (($("#ws-search") || {}).value || "").trim().toLowerCase();
  let shown = 0;
  $$("#ws-list .ws-item").forEach((el) => {
    const hit = !q || (el.dataset.name || "").includes(q);
    el.hidden = !hit; if (hit) shown++;
  });
  let none = $("#ws-none");
  if (q && !shown) {
    if (!none) { none = document.createElement("p"); none.id = "ws-none"; none.className = "ws-empty muted"; $("#ws-list").appendChild(none); }
    none.textContent = `No portfolio matches “${q}”.`; none.hidden = false;
  } else if (none) { none.hidden = true; }
}

/* ------------------------------------------------------------------ views */
function showView(name) {
  ["home", "welcome", "empty", "report"].forEach((v) => { $("#view-" + v).hidden = v !== name; });
  $$('[data-bind="ws-name"]').forEach((el) => { if (state.ws) el.textContent = state.ws.name; });
}

async function renderHome() {
  state.ws = null; state.report = null;
  renderSidebar();
  const data = await getJSON("/api/portfolio");
  if (!data.workspaces.length) { showView("welcome"); return; }
  const host = $("#view-home");
  const cards = data.workspaces.map((c) => {
    const w = c.workspace;
    if (!c.open && c.open !== 0) {
      return `<button class="port-card empty" data-go="${w.id}"><h3>${esc(w.name)}</h3><p class="muted">No data yet — open to upload the first day.</p></button>`;
    }
    return `<button class="port-card" data-go="${w.id}">
      <span class="kind-badge">AR · as of ${esc(c.as_of)}</span>
      <h3>${esc(w.name)}</h3>
      <div class="port-kpis kpis" style="margin:0">
        ${kpi("Total AR", money(c.open, { compact: true }))}
        ${kpi("Past due", money(c.past_due, { compact: true }), `<span class="delta ${c.pastdue_pct > 0.2 ? "bad" : ""}">${pct(c.pastdue_pct)}</span>`)}
        ${kpi("Collected", money(c.collected, { compact: true }))}
      </div></button>`;
  }).join("");
  host.innerHTML = `<header class="home-head"><div><p class="eyebrow">${esc(data.company)}</p>
      <h1>Receivables overview</h1></div></header>
    <div class="port-grid">${cards}</div>
    ${whyCloseLoop()}`;
  $$(".port-card[data-go]", host).forEach((b) => b.onclick = () => { location.hash = "#/w/" + b.dataset.go; });
  showView("home");
}

/* Positioning: how CloseLoop differs from a classic BI dashboard. Honest, specific, collapsible. */
const WHY_ROWS = [
  ["Setup", "Download, unzip, run — no server, no license, no account.", "An IT project: gateway, published dataset, a paid licence per viewer."],
  ["Daily refresh", "Point it at your OneDrive/SharePoint-synced AR folder — each new day imports itself.", "A scheduled refresh you build, host and keep alive."],
  ["Privacy", "Runs on your laptop; the data never leaves the machine.", "Data is published to a cloud workspace / tenant to be useful."],
  ["Insight", "Writes the executive summary and flags what to chase today.", "Draws charts — you read and interpret them yourself."],
  ["Collections math", "Collections & deductions-resolved are derived from the day-on-day change — no payments feed needed.", "Needs a cash-application feed wired in to model collections."],
  ["Leadership pack", "One click to a formatted Excel workbook and a print-to-PDF report.", "Export is an add-on, often per page or per user."],
];
function whyCloseLoop() {
  const rows = WHY_ROWS.map(([k, a, b]) => `<tr>
    <th scope="row">${esc(k)}</th>
    <td class="why-us"><span class="why-tick">✓</span>${esc(a)}</td>
    <td class="why-them">${esc(b)}</td></tr>`).join("");
  return `<details class="why">
    <summary><span class="why-q">Why CloseLoop, not a BI dashboard?</span>
      <span class="why-tags">Offline · self-updating · reads the book for you</span></summary>
    <div class="why-body"><table class="why-tbl">
      <thead><tr><th></th><th>CloseLoop AR</th><th>A typical BI dashboard</th></tr></thead>
      <tbody>${rows}</tbody></table>
      <p class="why-note">CloseLoop is purpose-built for one job — the daily global AR report — so it ships the receivables
      logic (past due, collections, deductions, concentration, targets) in the box instead of asking you to build it.</p>
    </div></details>`;
}

/* ------------------------------------------------------------------ report shell */
const TABS = [
  ["overview", "Overview"], ["month", "Month trend"], ["collections", "Collections"], ["disputes", "Disputes"],
  ["analysts", "Analyst contest"], ["breakdown", "Breakdown"],
  ["leaders", "Leaders"],
  ["customers", "Customers"], ["mapping", "Mapping"], ["setup", "Columns & rules"], ["uploads", "Daily uploads"],
];

/* Tabs that don't need a built report — they fetch their own data and keep working
   even when the book can't be valued yet (e.g. the amount column still needs mapping). */
const SELF_SERVE_TABS = ["setup", "uploads", "mapping"];

function renderTabs() {
  const tabs = $("#tabs");
  tabs.innerHTML = TABS.map(([k, lbl]) =>
    `<button role="tab" data-tab="${k}" aria-selected="${k === state.tab}">${esc(lbl)}</button>`).join("") + `<span class="tab-ink"></span>`;
  $$("#tabs button").forEach((b) => b.onclick = () => {
    if (b.dataset.tab !== "analysts") state.analyst = null;
    state.tab = b.dataset.tab;
    if (state.report) renderReport();
    else if (SELF_SERVE_TABS.includes(state.tab)) renderPanel();  // no report yet: stay in setup/uploads
    else loadReport();                                            // a data tab: retry the build
  });
  moveInk();
}

function renderReport() {
  const r = state.report;
  // period picker
  const sel = $("#period-select");
  sel.innerHTML = r.periods.map((p) => `<option value="${p}"${p === r.as_of ? " selected" : ""}>${esc(r.period_labels[p] || p)}</option>`).join("");
  renderTabs();
  renderFilterbar();
  renderPanel();
}

/* The book couldn't be valued (almost always: the amount column needs mapping on a new
   file whose headers we didn't recognise). Rather than a scary error, drop the user on
   Columns & rules with a plain-language banner so they fix it in one place and carry on. */
function showSetupShell(msg) {
  state.report = null;
  state.setupNotice = msg || "Map the column that holds each open item's amount, then the dashboard builds.";
  state.tab = "setup";
  showView("report");
  const sel = $("#period-select"); if (sel) sel.innerHTML = "";
  const fb = $("#filterbar"); if (fb) fb.hidden = true;
  renderTabs();
  renderPanel();
}
function moveInk() {
  const active = $('#tabs button[aria-selected="true"]'), ink = $(".tab-ink");
  if (active && ink) { ink.style.width = active.offsetWidth + "px"; ink.style.left = active.offsetLeft + "px"; }
}

/* ------------------------------------------------------------------ filter bar */
function renderFilterbar() {
  const r = state.report, bar = $("#filterbar");
  const opts = r.filter_options || [];
  if (!opts.length && !state.filters.length) { bar.hidden = true; return; }
  bar.hidden = false;
  const chips = state.filters.map((f, i) =>
    `<button class="chip sel" data-rm="${i}">${esc(dimLabel(f.column))}: ${esc([].concat(f.value).join(", "))} <b>✕</b></button>`).join("");
  const dims = opts.map((o) => {
    const on = state.filters.some((f) => f.column === o.key);
    return `<div class="fdim${on ? " on" : ""}"><button class="btn btn-sm fdim-btn" data-dim="${o.key}">${esc(o.label)} ${o.total > o.values.length ? `<span class="fbadge">${o.total}</span>` : ""}</button>
      <div class="fdim-pop" hidden>${o.values.map((v) =>
      `<label><input type="checkbox" data-col="${o.key}" value="${esc(v.value)}"${state.filters.some((f) => f.column === o.key && [].concat(f.value).includes(v.value)) ? " checked" : ""}> ${esc(v.value)} <small class="muted">${v.count}</small></label>`).join("")}</div></div>`;
  }).join("");
  bar.innerHTML = `<div class="fb-head"><span class="fb-title">Filter</span>${dims}
    ${state.filters.length ? `<button class="link-btn" id="fb-clear">Clear all</button>` : ""}</div>
    ${chips ? `<div class="chips">${chips}</div>` : ""}`;
  $$(".fdim-btn", bar).forEach((b) => b.onclick = () => {
    const pop = b.nextElementSibling;
    $$(".fdim-pop", bar).forEach((p) => { if (p !== pop) p.hidden = true; });
    pop.hidden = !pop.hidden;
  });
  $$(".fdim-pop input", bar).forEach((inp) => inp.onchange = () => applyFilterChange());
  $$("[data-rm]", bar).forEach((b) => b.onclick = () => { state.filters.splice(+b.dataset.rm, 1); loadReport(); });
  const clear = $("#fb-clear"); if (clear) clear.onclick = () => { state.filters = []; loadReport(); };
}
function applyFilterChange() {
  const map = {};
  $$("#filterbar .fdim-pop input:checked").forEach((inp) => {
    (map[inp.dataset.col] = map[inp.dataset.col] || []).push(inp.value);
  });
  state.filters = Object.entries(map).map(([column, value]) => ({ column, op: "in", value }));
  loadReport();
}
function dimLabel(key) {
  const d = (state.meta.dimensions || []).find((x) => x.key === key);
  return d ? d.label : key;
}

/* ------------------------------------------------------------------ panels */
// Bumped on every panel (re)render. An async panel captures it and, after its fetch resolves,
// bails if it no longer matches — so a slow tab's late render can't clobber the panel the user
// has since switched to (e.g. a fast Explore → Analysts switch leaving Explore under the Analysts tab).
let PANEL_SEQ = 0;
function panelStale(seq) { return seq !== PANEL_SEQ; }

function renderPanel() {
  resetDrill();   // chart marks re-stamp their data-drill indices on each render
  PANEL_SEQ++;
  const fn = { overview: panelOverview, month: panelMonth, collections: panelCollections, disputes: panelDisputes, analysts: panelAnalysts, breakdown: panelBreakdown, leaders: panelLeaders,
    customers: panelCustomers, mapping: panelMapping, setup: panelSetup, uploads: panelUploads }[state.tab];
  fn();
}

function overviewInsights(r) {
  const t = r.team, tp = r.trend.points, prev = tp.length > 1 ? tp[tp.length - 2] : null;
  const out = [];
  if (t.target > 0) {
    const a = t.attainment || 0, good = a >= 1;
    out.push({ kind: good ? "good" : a >= 0.7 ? "warn" : "bad",
      text: `Collected ${money(t.collected, { compact: true })} today — ${pct(a)} of the ${money(t.target, { compact: true })} team baseline.` });
  }
  if (t.open) out.push({ kind: t.pastdue_pct > 0.2 ? "bad" : "", text: `Past due is ${pct(t.pastdue_pct)} of the ${money(t.open, { compact: true })} book (${money(t.past_due, { compact: true })}).` });
  if (prev) {
    const d = t.open - prev.open;
    out.push({ kind: d <= 0 ? "good" : "", text: `Book ${d <= 0 ? "down" : "up"} ${money(Math.abs(d), { compact: true })} vs ${esc(r.comparatives.prior_label || r.comparatives.prior)}.` });
  }
  const top = r.rows.slice().filter((x) => x.collected > 0).sort((a, b) => b.collected - a.collected)[0];
  if (top) out.push({ kind: "", text: `Top collector today: ${esc(top.name)} (${money(top.collected, { compact: true })}).` });
  const lead = r.rows.slice().filter((x) => x.attainment != null && x.target > 0).sort((a, b) => (b.attainment || 0) - (a.attainment || 0))[0];
  if (lead) out.push({ kind: "", text: `Baseline leader: ${esc(lead.name)} at ${pct(lead.attainment)}.` });
  if (t.deductions_resolved) out.push({ kind: "", text: `Deductions resolved today: ${money(t.deductions_resolved, { compact: true })} (${money(t.deductions, { compact: true })} still open).` });
  return out;
}

/* ---- executive insights (server-computed: narrative + movement + ratios + risk) ---- */
function insightsHeader(r) {
  const ins = r.insights;
  if (!ins || !ins.narrative) {
    const li = overviewInsights(r).map((i) => `<li class="ins ${i.kind}">${esc(i.text)}</li>`).join("");
    return li ? `<ul class="insights">${li}</ul>` : "";
  }
  const toneCls = (t) => (t === "good" || t === "bad" || t === "warn") ? t : "";
  const b = ins.narrative.bullets.map((x) => `<li class="ins ${toneCls(x.tone)}">${esc(x.text)}</li>`).join("");
  return `<div class="exec">
    <div class="exec-head">${esc(ins.narrative.headline)}</div>
    <ul class="insights">${b}</ul>
    ${ratioStrip(ins.ratios)}</div>`;
}

function ratioStrip(ratios) {
  if (!ratios) return "";
  const tiles = [
    ["Past due", ratios.pastdue_pct != null ? pct(ratios.pastdue_pct) : "—"],
    ["Collections attainment", ratios.attainment != null ? pct(ratios.attainment) : "—"],
    ["Top-5 concentration", ratios.top5_pct != null ? pct(ratios.top5_pct) : "—"],
    ["Deductions cleared", ratios.resolved_pct != null ? pct(ratios.resolved_pct) : "—"],
  ];
  return `<div class="ratio-strip">${tiles.map(([l, v]) =>
    `<div class="rt"><span class="rt-l">${esc(l)}</span><span class="rt-v">${esc(v)}</span></div>`).join("")}</div>`;
}

function waterfallSVG(mv, { drill = null } = {}) {
  if (!mv || !mv.has_prior || mv.opening == null) return "";
  const op = mv.opening, coll = mv.collected, nn = mv.net_new, cl = mv.closing;
  const steps = [
    { lbl: "Opening AR", base: 0, top: op, val: op, abs: true, color: C_AR },
    { lbl: "Collections", base: op, top: op - coll, val: -coll, color: C_COLLECT },
    { lbl: "Net new & adj.", base: op - coll, top: cl, val: nn, color: "#b5852a" },
    { lbl: "Closing AR", base: 0, top: cl, val: cl, abs: true, color: "#36507a" },
  ];
  const w = 680, h = 236, pl = 8, pr = 8, pt = 26, pb = 42;
  const marks = [0, ...steps.map((s) => s.base), ...steps.map((s) => s.top)];
  const vmax = Math.max(...marks), vmin = Math.min(...marks), span = (vmax - vmin) || 1;
  const pw = w - pl - pr, ph = h - pt - pb, n = steps.length, bw = pw / n * 0.56;
  const cx = (i) => pl + pw * (i + 0.5) / n, yv = (v) => pt + ph * (1 - (v - vmin) / span);
  let s = `<svg viewBox="0 0 ${w} ${h}" width="100%" preserveAspectRatio="xMidYMid meet" class="wf" role="img" aria-label="AR movement waterfall">`;
  s += `<line x1="${pl}" y1="${yv(0).toFixed(1)}" x2="${w - pr}" y2="${yv(0).toFixed(1)}" class="wf-base"/>`;
  steps.forEach((st, i) => {
    const x = cx(i) - bw / 2, y0 = yv(st.base), y1 = yv(st.top);
    const ytop = Math.min(y0, y1), hgt = Math.max(Math.abs(y1 - y0), 2);
    const dd = drill ? drillAttr(drill(st, i)) : "", ck = drill ? " ck" : "";
    s += `<rect class="${ck.trim()}" x="${x.toFixed(1)}" y="${ytop.toFixed(1)}" width="${bw.toFixed(1)}" height="${hgt.toFixed(1)}" rx="3" fill="${st.color}"${dd}><title>${esc(st.lbl)}${drill ? " — click to see the reconciliation" : ""}</title></rect>`;
    const txt = st.abs ? money(st.val, { compact: true }) : (st.val >= 0 ? "+" : "−") + money(Math.abs(st.val), { compact: true });
    s += `<text x="${cx(i).toFixed(1)}" y="${(ytop - 7).toFixed(1)}" text-anchor="middle" class="wf-v">${esc(txt)}</text>`;
    s += `<text x="${cx(i).toFixed(1)}" y="${(h - pb + 18).toFixed(1)}" text-anchor="middle" class="wf-c">${esc(st.lbl)}</text>`;
    if (i < n - 1) s += `<line x1="${(cx(i) + bw / 2).toFixed(1)}" y1="${y1.toFixed(1)}" x2="${(cx(i + 1) - bw / 2).toFixed(1)}" y2="${y1.toFixed(1)}" class="wf-link"/>`;
  });
  return s + "</svg>";
}

function movementCard(r) {
  const mv = r.insights && r.insights.movement;
  const svg = waterfallSVG(mv, { drill: () => moveDrill(mv) });
  if (!svg) return "";
  const prior = r.comparatives && (r.comparatives.prior_label || r.comparatives.prior);
  return `<div class="card"><div class="card-head"><h3>AR movement — opening to closing</h3>
    ${prior ? `<span class="muted">vs ${esc(prior)}</span>` : ""}</div>${svg}</div>`;
}

function attentionCard(risk) {
  if (!risk) return "";
  const items = [];
  (risk.rising_pastdue || []).slice(0, 5).forEach((m) =>
    items.push(`<li><span class="al-up">▲ ${money(m.d_past, { compact: true })}</span> <b>${esc(m.name)}</b><span class="muted"> · past due now ${money(m.past_due, { compact: true })}</span></li>`));
  (risk.off_target || []).slice(0, 3).forEach((m) =>
    items.push(`<li><span class="al-off">◎ ${m.attainment != null ? pct(m.attainment) : "—"}</span> <b>${esc(m.name)}</b><span class="muted"> · below collections target</span></li>`));
  (risk.flags || []).forEach((f) => items.push(`<li><span class="al-flag">●</span> ${esc(f.text)}</li>`));
  const body = items.length
    ? `<ul class="attn">${items.join("")}</ul>`
    : `<p class="muted">Nothing flagged today — past due steady and analysts on target.</p>`;
  return `<div class="card attn-card"><div class="card-head"><h3>Needs attention</h3><span class="muted">what to chase today</span></div>${body}</div>`;
}

/* Promise to pay: commitments a collector recorded in the status/notes column, surfaced by
   account, customer and analyst so a team can chase (and bank) what was promised. */
function ptpCard(r) {
  if (!r.has_ptp) return "";
  const t = r.team, items = r.ptp_items || [];
  if (!(t.ptp > 0) && !items.length) {
    return `<div class="card"><div class="card-head"><h3>Promise to pay</h3>
      <span class="muted">from the status column</span></div>
      <p class="muted">No open promises to pay right now. When a collector marks an item “Set to pay”, “PTP”, etc., it shows here.</p></div>`;
  }
  const byDim = (r.rows || []).filter((x) => x.ptp > 0).sort((a, b) => b.ptp - a.ptp);
  const byCust = (r.customers || []).filter((x) => x.ptp > 0).sort((a, b) => b.ptp - a.ptp);
  const rows = items.map((it) => `<tr>
      <td class="l">${esc(it.customer || it.customer_no)}</td>
      <td class="l">${esc(it.credit_analyst)}</td>
      <td>${money(it.amount)}</td>
      <td class="l">${esc(it.aging_bucket)}</td>
      <td class="l"><span class="ptp-tag">${esc(it.status)}</span></td></tr>`).join("");
  const table = `<table class="data-table"><thead><tr>
      <th class="l">Customer</th><th class="l">Credit analyst</th><th>Promised</th><th class="l">Aging</th><th class="l">Status</th>
    </tr></thead><tbody>${rows}</tbody></table>`;
  const charts = ptpBucketBlock(r.ptp) + `<div class="grid-2e">
      <div><div class="sub-h">By ${esc(dimLabel(state.dimension))}</div>${hbars(byDim, { value: "ptp", color: C_COLLECT, top: 6, drill: (row) => dimDrill(row, state.dimension) })}</div>
      <div><div class="sub-h">By customer</div>${hbars(byCust, { value: "ptp", color: C_AR, top: 6, drill: (row) => dimDrill(row, "customer") })}</div>
    </div>`;
  return tableCard(`Promise to pay <span class="ptp-sum">${money(t.ptp)} · ${num(t.ptp_accounts)} account${t.ptp_accounts === 1 ? "" : "s"}</span>`,
    "what customers committed to pay — read from the status column. Click for every account.",
    charts, table, { count: items.length, cls: "ptp-card" });
}

/* reconciliation: tie Total AR back to the raw Amount column so the number is verifiable */
function reconCard(rec) {
  if (!rec) return "";
  const line = (x) => `<div class="recon-line"><span class="recon-lbl">${esc(x.label)}</span>
    <span class="recon-amt">${moneyExact(x.amount)}</span><span class="recon-rows">${num(x.rows)} rows</span></div>`;
  const book = rec.types.filter((x) => x.in_book), nonbook = rec.types.filter((x) => !x.in_book);
  return `<details class="recon-card" open><summary>
      <span class="recon-title">How Total AR ties to your Amount column</span>
      <span class="recon-head">Amount column ${moneyExact(rec.amount_total)} &nbsp;·&nbsp; Total AR ${moneyExact(rec.book)}</span>
    </summary>
    <div class="recon-body">
      <div class="recon-grp"><div class="recon-cap">Counted in Total AR</div>${book.map(line).join("")}</div>
      ${nonbook.length ? `<div class="recon-grp"><div class="recon-cap">Excluded from Total AR (reported separately)</div>${nonbook.map(line).join("")}</div>` : ""}
      <div class="recon-total"><span>Amount column total (all ${num(rec.total_rows)} rows)</span><span class="recon-amt">${moneyExact(rec.amount_total)}</span></div>
      <p class="recon-note">This is the figure you get summing the Amount column in your file. <b>Total AR</b> counts only the collectible <b>invoice</b> rows (${moneyExact(rec.book)}); credit memos and deductions are negative lines that net out here. If a type is classified wrong, fix its rule in <b>Columns &amp; rules</b>.</p>
    </div></details>`;
}

function panelOverview() {
  const r = state.report, t = r.team;
  const tp = r.trend.points, prev = tp.length > 1 ? tp[tp.length - 2] : null;
  const panel = $("#panel");
  const notes = (r.notes || []).map((n) => `<div class="chip warn">${esc(n)}</div>`).join("");
  const cbb = (r.collected_by_bucket || []).map((b) => ({ label: b.label, amount: b.amount }));
  panel.innerHTML = `
    ${notes ? `<div class="chips">${notes}</div>` : ""}
    ${insightsHeader(r)}
    <div class="kpis">
      ${kpi("Total AR", money(t.open), `${delta(t.open, prev ? prev.open : null)}${r.comparatives.prior ? `<span class="delta-ctx">vs ${esc(r.comparatives.prior)}</span>` : ""}`)}
      ${kpi("Current", money(t.current))}
      ${kpi("Past due", money(t.past_due), `<span class="delta ${t.pastdue_pct > 0.2 ? "bad" : "good"}">${pct(t.pastdue_pct)}</span>`)}
      ${kpi("Collected (day)", money(t.collected), `<span class="delta-ctx">${money(t.collected_pastdue, { compact: true })} past due</span>`)}
      ${kpi("Collected (MTD)", money(t.collected_mtd || 0), `<span class="delta-ctx">${money(t.collected_pastdue_mtd || 0, { compact: true })} past due · ${esc(monthLabel(t.month))} to date</span>`)}
      ${kpi("Baseline target", money(t.target), t.attainment != null ? `<span class="delta ${t.attainment >= 1 ? "good" : "bad"}">${pct(t.attainment)} attained</span>` : "")}
      ${kpi("Deductions open", money(t.deductions), `<span class="delta-ctx">${money(t.deductions_resolved, { compact: true })} resolved today</span>`)}
      ${r.has_ptp ? kpi("Promised to pay", money(t.ptp), `<span class="delta-ctx">${num(t.ptp_accounts)} item${t.ptp_accounts === 1 ? "" : "s"}${r.ptp ? ` · ${money(r.ptp.current || 0, { compact: true })} not yet due · ${money(r.ptp.past_due || 0, { compact: true })} past due` : ""}</span>`) : ""}
      ${kpi("Customers", num(t.customers), `<span class="delta-ctx">${num(t.accounts)} open items</span>`)}
      ${kpi("Analysts", num(t.groups), `<span class="delta-ctx">in this book</span>`)}
    </div>
    ${reconCard(r.reconciliation)}

    ${(movementCard(r) || attentionCard(r.insights && r.insights.risk))
      ? `<div class="grid-2">${movementCard(r)}${attentionCard(r.insights && r.insights.risk)}</div>` : ""}

    ${ptpCard(r)}

    <div class="sect-label">Trend over the last ${tp.length} days</div>
    <div class="grid-2">
      <div class="card"><div class="card-head"><h3>AR &amp; past due by day</h3></div>
        ${lineChart(tp, [{ key: "open", label: "Total AR", color: C_AR }, { key: "past_due", label: "Past due", color: C_PASTDUE }], { drill: (p, i) => dayDrill(p, i, tp) })}</div>
      <div class="card"><div class="card-head"><h3>Collected vs baseline by day</h3></div>
        ${lineChart(tp, [{ key: "collected", label: "Collected", color: C_COLLECT }, { key: "target", label: "Baseline target", color: C_TARGET, dash: true }], { drill: (p, i) => dayDrill(p, i, tp) })}</div>
    </div>
    <div class="card"><div class="card-head"><h3>Daily collections by aging bucket</h3>
      <span class="muted">where the cash came from, each day · click a day for detail</span></div>
      ${stackedDaily(tp, r.buckets, { drill: (p, i) => dayDrill(p, i, tp) })}</div>

    <div class="sect-label">As of ${esc(r.period_label || r.as_of)}</div>
    <div class="grid-2">
      <div class="card"><div class="card-head"><h3>Open AR by aging bucket</h3></div>${agingBar(r.aging)}</div>
      <div class="card"><div class="card-head"><h3>Today's collections by bucket</h3></div>
        ${cbb.length ? splitBar(cbb) : `<p class="muted">No collections recorded for this day.</p>`}</div>
    </div>
    <div class="grid-2">
      <div class="card"><div class="card-head"><h3>AR by region</h3><a class="link-btn" data-dim="region">Breakdown ›</a></div><div id="ov-region"><p class="muted">Loading…</p></div></div>
      <div class="card"><div class="card-head"><h3>AR by business unit</h3><a class="link-btn" data-dim="bu">Breakdown ›</a></div><div id="ov-bu"><p class="muted">Loading…</p></div></div>
    </div>
    <div class="grid-2">
      <div class="card"><div class="card-head"><h3>Top analysts by collectible AR</h3><a class="link-btn" data-tab="analysts">Contest ›</a></div>${hbars(r.rows, { top: 8, drill: (row) => dimDrill(row, state.dimension) })}</div>
      <div class="card"><div class="card-head"><h3>Top customers by AR</h3><a class="link-btn" data-tab="customers">See all ›</a></div>${hbars(r.customers, { top: 8, drill: (row) => dimDrill(row, "customer") })}</div>
    </div>`;
  fetchDim("region").then((rows) => { const el = $("#ov-region"); if (el) el.innerHTML = hbars(rows, { top: 6, drill: (row) => dimDrill(row, "region") }); });
  fetchDim("bu").then((rows) => { const el = $("#ov-bu"); if (el) el.innerHTML = hbars(rows, { top: 6, color: C_COLLECT, drill: (row) => dimDrill(row, "bu") }); });
  $$("[data-dim]", panel).forEach((a) => a.onclick = () => { state.dimension = a.dataset.dim; state.bdDim = a.dataset.dim; state.tab = "breakdown"; renderReport(); });
  $$("[data-tab]", panel).forEach((a) => a.onclick = () => { state.tab = a.dataset.tab; renderReport(); });
}

async function fetchDim(dim) {
  const params = new URLSearchParams({ dimension: dim });
  if (state.asOf) params.set("as_of", state.asOf);
  if (state.filters.length) params.set("filters", JSON.stringify(state.filters));
  const r = await getJSON(`/api/workspaces/${state.ws.id}/report?${params}`);
  return r.rows;
}

const METRICS = [
  ["open", "Total AR", money], ["current", "Current", money], ["past_due", "Past due", money],
  ["pastdue_pct", "Past due %", pct], ["collected", "Collected (day)", money],
  ["collected_pastdue", "Collected past due (day)", money],
  ["collected_mtd", "Collected (MTD)", money], ["collected_pastdue_mtd", "Collected past due (MTD)", money],
  ["deductions", "Deductions open", money],
  ["deductions_resolved", "Deductions resolved", money], ["deductions_resolved_mtd", "Deductions resolved (MTD)", money],
  ["credits", "Credit memos", money],
  ["ptp", "Promised to pay", money], ["accounts", "Open items", num], ["customers", "Customers", num],
];

function metricTable(rows, { sortKey = "open" } = {}) {
  const sorted = rows.slice().sort((a, b) => (b[sortKey] || 0) - (a[sortKey] || 0));
  const head = `<th class="l">${esc(dimLabel(state.dimension))}</th>` +
    METRICS.map(([k, lbl]) => `<th data-sort="${k}" class="${k === sortKey ? "sorted" : ""}">${esc(lbl)}</th>`).join("");
  const body = sorted.map((r) => `<tr><td class="l">${esc(r.name)}</td>` +
    METRICS.map(([k, , fmt]) => `<td>${k === "pastdue_pct" ? (r[k] == null ? "—" : pct(r[k])) : fmt(r[k])}</td>`).join("") + `</tr>`).join("");
  return `<div class="table-wrap"><table class="data-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

/* ------------------------------------------------------------------ month trend + leaders
   Both pages read the leader pack (/leaders), the same data the downloads carry, so the screen and
   the export always agree. Changes are shown against the last uploaded day and against the first
   uploaded day of the month. */
async function fetchLeaders() {
  const params = new URLSearchParams();
  if (state.asOf) params.set("as_of", state.asOf);
  return getJSON(`/api/workspaces/${state.ws.id}/leaders?${params}`);
}
/* a change in money, signed; "—" when there is no earlier day to compare with */
function signed(v) {
  if (v == null || Number.isNaN(v)) return `<span class="delta-ctx">—</span>`;
  const txt = (v > 0 ? "+" : v < 0 ? "−" : "") + money(Math.abs(v), { compact: true });
  return `<span class="delta-ctx">${txt}</span>`;
}

async function panelMonth() {
  const seq = PANEL_SEQ;
  const panel = $("#panel");
  panel.innerHTML = `<p class="muted">Loading the month…</p>`;
  let L;
  try { L = await fetchLeaders(); }
  catch (e) { if (panelStale(seq)) return; panel.innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
  if (panelStale(seq)) return;
  state.leaderCache = L;
  const m = L.month || {}, days = m.days || [], c = m.compare || {};
  const cur = c.open ? c.open.value : 0;
  const curDay = days[days.length - 1] || {};
  const head = `<th class="l">Date</th><th>Total AR</th><th>vs last day</th><th>vs month start</th>
    <th>Past due</th><th>Collected (day)</th><th>vs last day</th><th>vs month start</th>
    <th>Collected (MTD)</th><th>Collected past due (MTD)</th><th>Deductions resolved (MTD)</th>`;
  const body = days.slice().reverse().map((d) => `<tr>
    <td class="l strong">${esc((L.period_labels && L.period_labels[d.date]) || d.date)}</td>
    <td>${money(d.open)}</td><td>${signed(d.open_vs_prior)}</td><td>${signed(d.open_vs_start)}</td>
    <td>${money(d.past_due)}</td><td>${money(d.collected)}</td><td>${signed(d.collected_vs_prior)}</td>
    <td>${signed(d.collected_vs_start)}</td><td class="strong">${money(d.collected_mtd)}</td>
    <td>${money(d.collected_pastdue_mtd)}</td><td>${money(d.deductions_resolved_mtd)}</td></tr>`).join("");
  panel.innerHTML = `
    <div class="setup-row" style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:center;margin-bottom:14px">
      <div class="sub">${esc(monthLabel(m.month))} so far · <b>${num(m.days_uploaded || 0)}</b> day(s) uploaded, first upload ${esc(m.first_day || "—")}</div>
      <a class="link-btn" id="mo-export">Export this month ›</a>
    </div>
    <div class="kpis">
      ${kpi("Days uploaded", num(m.days_uploaded || 0), `<span class="delta-ctx">${esc(monthLabel(m.month))}</span>`)}
      ${kpi("Total AR", money(cur), `<span class="delta-ctx">${signed(c.open ? c.open.vs_prior : null)} vs last day · ${signed(c.open ? c.open.vs_start : null)} vs month start</span>`)}
      ${kpi("Past due", money(curDay.past_due || 0), `<span class="delta-ctx">${signed(curDay.past_due_vs_prior)} vs last day · ${signed(curDay.past_due_vs_start)} vs month start</span>`)}
      ${kpi("Collected (MTD)", money(c.collected_mtd ? c.collected_mtd.value : 0), `<span class="delta-ctx">${money(c.collected_pastdue_mtd ? c.collected_pastdue_mtd.value : 0, { compact: true })} past due</span>`)}
      ${kpi("Collected (day)", money(curDay.collected || 0), `<span class="delta-ctx">${signed(curDay.collected_vs_prior)} vs last day · ${signed(curDay.collected_vs_start)} vs month start</span>`)}
      ${kpi("Deductions resolved (MTD)", money(curDay.deductions_resolved_mtd || 0))}
    </div>
    <div class="grid-2">
      <div class="card"><div class="card-head"><h3>Total AR &amp; past due by day</h3></div>
        ${lineChart(days, [{ key: "open", label: "Total AR", color: C_AR }, { key: "past_due", label: "Past due", color: C_PASTDUE }], { drill: (p, i) => dayDrill(p, i, days), dated: true })}</div>
      <div class="card"><div class="card-head"><h3>Collected by day and month-to-date</h3></div>
        ${lineChart(days, [{ key: "collected_mtd", label: "Collected (MTD)", color: C_COLLECT }, { key: "collected", label: "Collected (day)", color: C_AR }], { drill: (p, i) => dayDrill(p, i, days), dated: true })}</div>
    </div>
    <div class="card"><div class="card-head"><div><h3>Day by day</h3>
      <p class="sub">Each day against the day before, and against the first day of the month.</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div></div>`;
  $("#mo-export", panel).onclick = () => exportXlsx();
}

/* Column sets shared by the Leaders, Breakdown and Contest tables. Each entry: [key, label, kind]
   kind: money | delta | pct | int. Dispute analysts are judged on deductions, not cash collected. */
const COLS_GENERAL = [
  ["open", "Total AR", "money"], ["open_vs_prior", "vs last day", "delta"], ["open_vs_start", "vs month start", "delta"],
  ["past_due", "Past due", "money"], ["past_due_vs_prior", "vs last day", "delta"],
  ["collected", "Collected (day)", "money"], ["collected_vs_prior", "vs last day", "delta"],
  ["collected_mtd", "Collected (MTD)", "money"], ["collected_pastdue_mtd", "Collected past due (MTD)", "money"],
  ["pastdue_collected_pct_mtd", "% of portfolio collected from past due (MTD)", "pct"],
  ["deductions_resolved_mtd", "Deductions resolved (MTD)", "money"], ["ptp", "Set to pay", "money"],
];
const COLS_DISPUTE = [
  ["deductions", "Deductions open", "money"], ["deductions_vs_prior", "vs last day", "delta"],
  ["deductions_vs_start", "vs month start", "delta"],
  ["deductions_resolved", "Resolved (day)", "money"], ["deductions_resolved_mtd", "Resolved (MTD)", "money"],
  ["deductions_resolved_pct_mtd", "% of deductions resolved (MTD)", "pct"], ["customers", "Customers", "int"],
];
function cell(r, k, kind) {
  const v = r[k];
  if (kind === "delta") return signed(v);
  if (kind === "pct") return v == null ? "—" : pct(v);
  if (kind === "int") return num(v || 0);
  return money(v || 0);
}
function leaderTable(rows, label, cols = COLS_GENERAL, { rank = false } = {}) {
  const head = (rank ? `<th class="l">#</th>` : "") + `<th class="l">${esc(label)}</th>` +
    cols.map(([, l]) => `<th>${esc(l)}</th>`).join("");
  const body = rows.map((r, i) => `<tr>${rank ? `<td class="l">${i + 1}</td>` : ""}<td class="l strong">${esc(r.name)}</td>` +
    cols.map(([k, , kind]) => `<td>${cell(r, k, kind)}</td>`).join("") + `</tr>`).join("");
  return `<table class="data-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}
function wrapTable(html) { return `<div class="table-wrap">${html}</div>`; }
function reasonTable(rows, cols) {
  const head = cols.map(([, l, k]) => `<th class="${k === "text" ? "l" : ""}">${esc(l)}</th>`).join("");
  const body = rows.map((r) => `<tr>${cols.map(([key, , k]) => k === "text"
    ? `<td class="l strong">${esc(r[key])}</td>` : `<td>${money(r[key] || 0)}</td>`).join("")}</tr>`).join("");
  return `<div class="table-wrap"><table class="data-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

async function panelLeaders() {
  const seq = PANEL_SEQ;
  const panel = $("#panel");
  panel.innerHTML = `<p class="muted">Loading the leaders…</p>`;
  let L;
  try { L = await fetchLeaders(); }
  catch (e) { if (panelStale(seq)) return; panel.innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
  if (panelStale(seq)) return;
  state.leaderCache = L;
  const section = (title, sub, rows, value, dim) => {
    if (!rows || !rows.length) return "";
    const dispute = dim === "dispute_analyst";
    const charts = dispute
      ? `<div class="grid-2e">
          <div><div class="sub-h">Deductions resolved this month</div>${hbars(rows, { value: "deductions_resolved_mtd", top: 12, color: C_COLLECT, drill: (row) => dimDrill(row, dim) })}</div>
          <div><div class="sub-h">Deductions still open</div>${hbars(rows, { value: "deductions", top: 12, drill: (row) => dimDrill(row, dim) })}</div></div>`
      : `<div class="grid-2e">
          <div><div class="sub-h">Collected month to date</div>${hbars(rows, { value: "collected_mtd", top: 12, color: C_COLLECT, drill: (row) => dimDrill(row, dim) })}</div>
          <div><div class="sub-h">Total AR</div>${hbars(rows, { value: "open", top: 12, drill: (row) => dimDrill(row, dim) })}</div></div>`;
    return `<div class="sect-label">${esc(title)}</div>` + tableCard(esc(title),
      "Click for the full table — each figure against the last day and the month start, plus month to date.",
      charts, leaderTable(rows, sub, dispute ? COLS_DISPUTE : COLS_GENERAL), { count: rows.length });
  };
  const reasons = L.has_reason ? `
    <div class="sect-label">Deductions resolved by reason</div>
    <div class="card"><div class="card-head"><h3>By reason code</h3></div>
      ${reasonTable(L.reasons || [], [["deduction_reason", "Deduction reason", "text"], ["resolved", "Resolved (day)", "money"], ["resolved_mtd", "Resolved (MTD)", "money"]])}</div>
    <div class="card"><div class="card-head"><h3>By dispute analyst and reason</h3></div>
      ${reasonTable(L.dispute_reasons || [], [["dispute_analyst", "Dispute analyst", "text"], ["deduction_reason", "Deduction reason", "text"], ["resolved", "Resolved (day)", "money"], ["resolved_mtd", "Resolved (MTD)", "money"]])}</div>` : "";
  panel.innerHTML = `
    <div class="setup-row" style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:center;margin-bottom:14px">
      <div class="sub">Who is performing how, as of <b>${esc((L.period_labels && L.period_labels[L.as_of]) || L.as_of)}</b> · month to date in ${esc(monthLabel((L.team || {}).month || (L.as_of || "").slice(0, 7)))}</div>
      <a class="link-btn" id="ld-export">Export all leader tables ›</a>
    </div>
    <div class="sect-label">Top 5 customers</div>
    <div class="card">${wrapTable(leaderTable(L.top_customers || [], "Customer", COLS_GENERAL, { rank: true }))}</div>
    ${section("Region", "Region", L.regions, "open", "region")}
    ${section("Country", "Country", L.countries, "open", "country")}
    ${section("Credit analyst", "Credit analyst", L.credit_analysts, "open", "credit_analyst")}
    ${section("Dispute analyst", "Dispute analyst", L.dispute_analysts, "open", "dispute_analyst")}
    ${section("Plant", "Plant", L.plants, "open", "plant")}
    ${reasons}`;
  $("#ld-export", panel).onclick = () => exportXlsx();
}

/* ------------------------------------------------------------------ promise to pay by aging bucket
   A promise sitting in "Current" should land by its due date; one 90+ days late is at risk. Splitting
   the promised amount by bucket tells a leader when the cash should actually arrive. */
function ptpBucketBlock(p, { title = "Promise to pay by aging bucket — when it should be collected" } = {}) {
  if (!p || !(p.total > 0)) return "";
  const rows = (p.by_bucket || []).map((b) => ({ ...b, name: b.bucket }));
  const tbl = `<table class="data-table"><thead><tr><th class="l">Aging bucket</th><th>Promised</th><th>Share</th>
      <th>Items</th><th>Customers</th><th class="l">When it should be collected</th></tr></thead><tbody>${rows.map((b) => `<tr>
      <td class="l strong">${esc(b.bucket)}</td><td>${money(b.amount)}</td><td>${b.share == null ? "—" : pct(b.share)}</td>
      <td>${num(b.accounts)}</td><td>${num(b.customers)}</td>
      <td class="l"><span class="when ${b.is_current ? "ok" : "late"}">${esc(b.when)}</span></td></tr>`).join("")}</tbody></table>`;
  return `<div class="sub-h">${esc(title)}</div>
    <div class="grid-2e"><div>${hbars(rows, { value: "amount", top: 10, color: C_COLLECT })}</div>
      <div class="ptp-split">
        <div><span class="muted">Not yet due</span><b>${money(p.current)}</b></div>
        <div><span class="muted">Already past due</span><b>${money(p.past_due)}</b></div>
        <div><span class="muted">Items · customers</span><b>${num(p.accounts)} · ${num(p.customers)}</b></div>
      </div></div>
    <div class="table-wrap">${tbl}</div>`;
}
function ptpAnalystTable(p) {
  const bks = p.buckets || [];
  const head = `<th class="l">Credit analyst</th><th>Promised</th><th>Not yet due</th><th>Past due</th><th>Items</th>` +
    bks.map((b) => `<th>${esc(b)}</th>`).join("");
  const body = (p.by_analyst || []).map((a) => `<tr><td class="l strong">${esc(a.name)}</td><td>${money(a.amount)}</td>
      <td>${money(a.current)}</td><td>${money(a.past_due)}</td><td>${num(a.accounts)}</td>` +
    bks.map((b) => `<td>${a.by_bucket[b] ? money(a.by_bucket[b]) : "—"}</td>`).join("") + `</tr>`).join("");
  return `<table class="data-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

/* ------------------------------------------------------------------ leader view: collections
   Everything about this month's cash: how much, how much from past due, which aging buckets it came
   from, and which regions / plants / analysts / customers brought it in — plus what is promised next. */
const C_DAY = "#d97706";   // amber: per-upload figures, distinct from the green month-to-date line
const COLS_COLLECT = [
  ["collected_mtd", "Collected (MTD)", "money"], ["share_mtd", "Share of month", "pct"],
  ["collected_pastdue_mtd", "From past due (MTD)", "money"], ["collected", "Collected (day)", "money"],
  ["collected_vs_prior", "vs last day", "delta"], ["open", "Total AR now", "money"], ["past_due", "Past due now", "money"],
  ["pastdue_collected_pct_mtd", "% of portfolio collected from past due (MTD)", "pct"], ["ptp", "Promised to pay", "money"],
];
async function panelCollections() {
  const seq = PANEL_SEQ;
  const panel = $("#panel");
  panel.innerHTML = `<p class="muted">Loading collections…</p>`;
  let L;
  try { L = await fetchLeaders(); }
  catch (e) { if (panelStale(seq)) return; panel.innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
  if (panelStale(seq)) return;
  state.leaderCache = L;
  const C = L.collections || {}, k = C.kpis || {}, p = L.ptp || {};
  const days = C.days || [];
  const last = days[days.length - 1] || {};
  const multi = (d) => d && d.gap_days > 1;
  const span = (d) => `covers ${d.gap_days} days of collections (${(d.since || "").slice(5)} → ${(d.date || "").slice(5)}), no uploads in between`;
  const gaps = days.filter(multi);
  const op = C.opening_pastdue || {};
  const timing = C.timing || [];
  const mon = monthLabel((L.month || {}).month || (L.as_of || "").slice(0, 7));
  const dayLbl = esc((L.period_labels && L.period_labels[L.as_of]) || L.as_of);
  const buckets = (C.by_bucket || []).map((b) => ({ ...b, name: b.bucket }));
  const section = (d) => tableCard(`Collected by ${esc(d.label.toLowerCase())}`,
    `Who brought in this month's cash. Click for the full table (share of month, past due, day, promises).`,
    hbars(d.rows, { value: "collected_mtd", top: 12, color: C_COLLECT, drill: (row) => dimDrill(row, d.key) }),
    leaderTable(d.rows, d.label, COLS_COLLECT, { rank: true }), { count: d.rows.length });
  const pairs = [];
  const dims = C.dims || [];
  for (let i = 0; i < dims.length; i += 2) pairs.push(`<div class="grid-2e">${section(dims[i])}${dims[i + 1] ? section(dims[i + 1]) : ""}</div>`);

  panel.innerHTML = `
    <div class="setup-row" style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:center;margin-bottom:14px">
      <div class="sub">Collections in <b>${esc(mon)}</b> · ${num(k.days || 0)} day(s) uploaded · as of <b>${dayLbl}</b></div>
      <a class="link-btn" id="co-export">Export the collections report ›</a>
    </div>
    <div class="kpis">
      ${kpi("Collected this month", money(k.collected_mtd || 0), `<span class="delta-ctx">${money(k.collected_pastdue_mtd || 0, { compact: true })} from past due${k.pastdue_share_mtd != null ? ` (${pct(k.pastdue_share_mtd)})` : ""}</span>`)}
      ${kpi(multi(last) ? `Collected since ${esc((last.since || "").slice(5))} (${last.gap_days} days)` : "Collected today", money(k.collected || 0), `<span class="delta-ctx">${money(k.collected_pastdue || 0, { compact: true })} from past due${multi(last) ? ` · ${last.gap_days} days of collections in one upload` : ""}</span>`)}
      ${kpi("Month-start past due cleared", op.pct == null ? "—" : pct(op.pct), op.pct == null ? `<span class="delta-ctx">needs an earlier upload this month</span>` : `<span class="delta-ctx">${money(op.cleared || 0, { compact: true })} of the ${money(op.opening_past_due || 0, { compact: true })} past due at month start</span>`)}
      ${kpi("Past due still open", money(k.past_due || 0), `<span class="delta-ctx">of ${money(k.open || 0, { compact: true })} Total AR</span>`)}
      ${L.has_ptp ? kpi("Promised to pay", money(p.total || 0), `<span class="delta-ctx">${money(p.current || 0, { compact: true })} not yet due · ${money(p.past_due || 0, { compact: true })} past due</span>`) : ""}
      ${kpi("Customers who paid", num(k.paying_customers || 0), `<span class="delta-ctx">this month</span>`)}
    </div>
    <div class="card chart-wide"><div class="card-head"><div><h3>Collected per upload and month to date</h3>
      <p class="sub">Each point is the cash collected since the previous upload, placed on its real date.</p></div></div>
      ${lineChart(days, [{ key: "collected_mtd", label: "Collected (MTD)", color: C_COLLECT },
        { key: "collected", label: "Collected since previous upload", color: C_DAY, dash: true, note: (d) => (multi(d) ? span(d) : "") }], { dated: true })}
      ${gaps.length ? `<p class="gap-note">⚠ ${gaps.map((d) => `<b>${esc(d.date.slice(5))}</b> ${esc(span(d))}`).join("; ")}. Upload every working day to see true daily figures.</p>` : ""}
      ${days.length && days[0].baseline ? `<p class="gap-note">${esc(days[0].date.slice(5))} is the first upload, so there is nothing to compare it with yet.</p>` : ""}</div>
    <div class="grid-2e">
      ${tableCard("How the cash came in — against the due date",
        "Paid from past due, paid as it fell due, or paid early. Click for the table.",
        hbars(timing, { value: "amount", top: 6, color: C_COLLECT }) + `<ul class="timing-notes">${timing.map((t) => `<li><b>${esc(t.name)}</b> — ${esc(t.note)}</li>`).join("")}</ul>`,
        `<table class="data-table"><thead><tr><th class="l">How it was paid</th><th>Collected (MTD)</th><th>Share</th><th class="l">Meaning</th></tr></thead><tbody>${timing.map((t) =>
          `<tr><td class="l strong">${esc(t.name)}</td><td>${money(t.amount)}</td><td>${t.share == null ? "—" : pct(t.share)}</td><td class="l">${esc(t.note)}</td></tr>`).join("")}</tbody></table>`,
        { count: timing.length })}
      ${tableCard("Aging bucket on the previous upload",
        "The bucket each collected item sat in on the upload before it was paid. After a gap in uploads, “Future” here can include invoices that fell due and were paid on time. Click for the table.",
        hbars(buckets, { value: "amount", top: 10, color: C_COLLECT }),
        `<table class="data-table"><thead><tr><th class="l">Aging bucket</th><th>Collected (MTD)</th><th>Share</th></tr></thead><tbody>${buckets.map((b) =>
          `<tr><td class="l strong">${esc(b.bucket)}</td><td>${money(b.amount)}</td><td>${b.share == null ? "—" : pct(b.share)}</td></tr>`).join("")}</tbody></table>`,
        { count: buckets.length })}
    </div>
    ${pairs.join("")}
    ${tableCard("Customers who paid the most this month", "Top 15 by collected month to date. Click for the table.",
      `<div class="grid-2e"><div><div class="sub-h">Collected this month</div>${hbars(C.customers || [], { value: "collected_mtd", top: 10, color: C_COLLECT, drill: (row) => dimDrill(row, "customer") })}</div>
        <div><div class="sub-h">Of which from past due</div>${hbars((C.customers || []).slice().sort((a, b) => b.collected_pastdue_mtd - a.collected_pastdue_mtd), { value: "collected_pastdue_mtd", top: 10, color: C_AR, drill: (row) => dimDrill(row, "customer") })}</div></div>`,
      leaderTable(C.customers || [], "Customer", COLS_COLLECT, { rank: true }), { count: (C.customers || []).length })}
    ${L.has_ptp ? `<div class="sect-label">What's promised next</div>
      ${tableCard(`Promise to pay <span class="ptp-sum">${money(p.total || 0)}</span>`,
        "Split by aging bucket, so you can see when it should turn into cash. Click for each credit analyst's promises by bucket.",
        ptpBucketBlock(p, { title: "By aging bucket" }) || `<p class="muted">No open promises to pay right now.</p>`,
        ptpAnalystTable(p), { count: (p.by_analyst || []).length, cls: "ptp-bucket-card" })}` : ""}`;
  $("#co-export", panel).onclick = () => exportXlsx();
}

/* ------------------------------------------------------------------ leader view: disputes
   Deductions only: what is open, what the dispute team cleared (day and month), on which reasons,
   customers and plants, how old the open ones are, and how each dispute analyst is doing. */
const COLS_DISP_GROUP = [
  ["deductions_resolved_mtd", "Resolved (MTD)", "money"], ["deductions_resolved", "Resolved (day)", "money"],
  ["deductions", "Still open", "money"], ["deductions_vs_prior", "Open vs last day", "delta"],
  ["deductions_vs_start", "Open vs month start", "delta"],
  ["deductions_resolved_pct_mtd", "% resolved (MTD)", "pct"], ["customers", "Customers", "int"],
];
const COLS_REASON_FULL = [
  ["deductions_resolved_mtd", "Resolved (MTD)", "money"], ["deductions_resolved", "Resolved (day)", "money"],
  ["deductions", "Still open", "money"], ["items", "Open items", "int"],
  ["deductions_resolved_pct_mtd", "% resolved (MTD)", "pct"],
];
async function panelDisputes() {
  const seq = PANEL_SEQ;
  const panel = $("#panel");
  panel.innerHTML = `<p class="muted">Loading disputes…</p>`;
  let L;
  try { L = await fetchLeaders(); }
  catch (e) { if (panelStale(seq)) return; panel.innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
  if (panelStale(seq)) return;
  state.leaderCache = L;
  const D = L.disputes || {}, k = D.kpis || {};
  const mon = monthLabel((L.month || {}).month || (L.as_of || "").slice(0, 7));
  const dayLbl = esc((L.period_labels && L.period_labels[L.as_of]) || L.as_of);
  const rate = (v) => v == null ? "—" : pct(v);
  const analysts = D.analysts || [];
  const section = (d) => tableCard(`Deductions by ${esc(d.label.toLowerCase())}`,
    "Cleared this month and still open. Click for the full table.",
    `<div class="sub-h">Resolved this month</div>${hbars(d.rows, { value: "deductions_resolved_mtd", top: 10, color: C_COLLECT, drill: (row) => dimDrill(row, d.key) })}`,
    leaderTable(d.rows, d.label, COLS_DISP_GROUP, { rank: true }), { count: d.rows.length });
  const dims = D.dims || [];
  const pairs = [];
  for (let i = 0; i < dims.length; i += 2) pairs.push(`<div class="grid-2e">${section(dims[i])}${dims[i + 1] ? section(dims[i + 1]) : ""}</div>`);
  const openB = (D.open_by_bucket || []).map((b) => ({ ...b, name: b.bucket }));
  const reasons = D.reasons || [];

  panel.innerHTML = `
    <div class="setup-row" style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:center;margin-bottom:14px">
      <div class="sub">Deductions in <b>${esc(mon)}</b> · ${num(k.days || 0)} day(s) uploaded · as of <b>${dayLbl}</b></div>
      <a class="link-btn" id="di-export">Export the disputes report ›</a>
    </div>
    <div class="kpis">
      ${kpi("Resolved this month", money(k.resolved_mtd || 0), `<span class="delta-ctx">${money(k.resolved || 0, { compact: true })} today</span>`)}
      ${kpi("% of deductions resolved", rate(k.resolved_pct_mtd), `<span class="delta-ctx">resolved ÷ (resolved + still open)</span>`)}
      ${kpi("Still open", money(k.deductions || 0), `<span class="delta-ctx">${num(k.items || 0)} items · ${num(k.customers || 0)} customers</span>`)}
      ${kpi("New this month", money(k.new_mtd || 0), `<span class="delta-ctx">raised since month start</span>`)}
      ${kpi("Open at month start", money(k.opening || 0))}
    </div>
    <div class="grid-2e">
      <div class="card"><div class="card-head"><h3>Deductions resolved and still open, by day</h3></div>
        ${lineChart(D.days || [], [{ key: "deductions_resolved_mtd", label: "Resolved (MTD)", color: C_COLLECT }, { key: "deductions", label: "Still open", color: C_PASTDUE }], { dated: true })}</div>
      ${tableCard("How old the open deductions are", "Open deductions by aging bucket. Click for the table.",
        hbars(openB, { value: "amount", top: 10, color: C_PASTDUE }),
        `<table class="data-table"><thead><tr><th class="l">Aging bucket</th><th>Still open</th><th>Share</th></tr></thead><tbody>${openB.map((b) =>
          `<tr><td class="l strong">${esc(b.bucket)}</td><td>${money(b.amount)}</td><td>${b.share == null ? "—" : pct(b.share)}</td></tr>`).join("")}</tbody></table>`,
        { count: openB.length })}
    </div>
    ${analysts.length ? `<div class="sect-label">Dispute analysts — ranked by % of deductions resolved this month</div>
      ${tableCard("Dispute analysts", "Resolved this month ÷ (resolved this month + still open). Click for the full table.",
        `<div class="grid-2e"><div><div class="sub-h">% resolved this month</div>${hbars(analysts, { value: "deductions_resolved_pct_mtd", fmt: rate, top: 12, color: C_COLLECT, drill: (row) => dimDrill(row, "dispute_analyst") })}</div>
          <div><div class="sub-h">Still open</div>${hbars(analysts, { value: "deductions", top: 12, color: C_PASTDUE, drill: (row) => dimDrill(row, "dispute_analyst") })}</div></div>`,
        leaderTable(analysts, "Dispute analyst", COLS_DISP_GROUP, { rank: true }), { count: analysts.length })}` : ""}
    ${reasons.length ? tableCard("By deduction reason", D.has_reason
        ? "What kind of deductions were cleared and what is still open. Click for the table."
        : "Map the reason / deduction code column under Columns & rules to split this by reason.",
      `<div class="grid-2e"><div><div class="sub-h">Resolved this month</div>${hbars(reasons, { value: "deductions_resolved_mtd", top: 10, color: C_COLLECT })}</div>
        <div><div class="sub-h">Still open</div>${hbars(reasons.slice().sort((a, b) => b.deductions - a.deductions), { value: "deductions", top: 10, color: C_PASTDUE })}</div></div>`,
      leaderTable(reasons, "Deduction reason", COLS_REASON_FULL), { count: reasons.length }) : ""}
    ${pairs.join("")}
    ${tableCard("Customers with the most deductions", "Top 15 by resolved this month, then still open. Click for the table.",
      `<div class="grid-2e"><div><div class="sub-h">Resolved this month</div>${hbars((D.customers || []).filter((c) => c.deductions_resolved_mtd > 0), { value: "deductions_resolved_mtd", top: 10, color: C_COLLECT, drill: (row) => dimDrill(row, "customer") })}</div>
        <div><div class="sub-h">Still open</div>${hbars((D.customers || []).filter((c) => c.deductions > 0).sort((a, b) => b.deductions - a.deductions), { value: "deductions", top: 10, color: C_PASTDUE, drill: (row) => dimDrill(row, "customer") })}</div></div>`,
      leaderTable(D.customers || [], "Customer", COLS_DISP_GROUP, { rank: true }), { count: (D.customers || []).length })}`;
  $("#di-export", panel).onclick = () => exportXlsx();
}

/* ------------------------------------------------------------------ breakdown
   Any dimension on the selected day, each figure against the last uploaded day, the first uploaded
   day of the month, and any earlier day the user picks — plus month to date. */
const BD_METRICS = [["open", "Total AR"], ["past_due", "Past due"], ["collected", "Collected"],
  ["collected_pastdue", "Collected past due"], ["deductions", "Deductions open"], ["deductions_resolved", "Deductions resolved"]];
async function panelBreakdown() {
  const seq = PANEL_SEQ;
  const panel = $("#panel");
  panel.innerHTML = `<p class="muted">Loading the breakdown…</p>`;
  const params = new URLSearchParams({ dimension: state.bdDim || "credit_analyst" });
  if (state.asOf) params.set("as_of", state.asOf);
  if (state.bdCompare) params.set("compare", state.bdCompare);
  if (state.filters.length) params.set("filters", JSON.stringify(state.filters));
  let B;
  try { B = await getJSON(`/api/workspaces/${state.ws.id}/breakdown?${params}`); }
  catch (e) { if (panelStale(seq)) return; panel.innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
  if (panelStale(seq)) return;
  state.bdDim = B.dimension;
  const labels = (state.report && state.report.period_labels) || {};
  const plain = (d) => labels[d] || d;
  const lbl = (d) => esc(plain(d));
  const metric = BD_METRICS.some(([k]) => k === state.bdMetric) ? state.bdMetric : "open";
  const mLabel = BD_METRICS.find(([k]) => k === metric)[1];
  const rows = B.rows.slice().sort((a, b) => (b[metric] || 0) - (a[metric] || 0));
  const earlier = B.periods.filter((d) => d < B.as_of).reverse();
  const dims = (B.dimensions || []).map((d) =>
    `<option value="${esc(d.key)}"${d.key === B.dimension ? " selected" : ""}>${esc(d.label)}</option>`).join("");
  const cmpOpts = `<option value="">— none —</option>` + earlier.map((d) =>
    `<option value="${esc(d)}"${d === B.compare ? " selected" : ""}>${lbl(d)}</option>`).join("");
  const metOpts = BD_METRICS.map(([k, l]) =>
    `<button class="seg-b" data-bdm="${k}" aria-pressed="${k === metric}">${esc(l)}</button>`).join("");
  const sum = (k) => rows.reduce((t, r) => t + (r[k] || 0), 0);
  const sumD = (k) => rows.some((r) => r[k] != null) ? sum(k) : null;
  const cmpLabel = B.compare ? `vs ${plain(B.compare)}` : "";

  // full table (behind the chart card): every metric with all its changes, then month to date
  const cols = [];
  for (const [k, l] of BD_METRICS) {
    cols.push([k, l, "money"], [`${k}_vs_prior`, "vs last day", "delta"], [`${k}_vs_start`, "vs month start", "delta"]);
    if (B.compare) cols.push([`${k}_vs_compare`, cmpLabel, "delta"]);
  }
  cols.push(["collected_mtd", "Collected (MTD)", "money"], ["collected_pastdue_mtd", "Collected past due (MTD)", "money"],
    ["deductions_resolved_mtd", "Deductions resolved (MTD)", "money"],
    ["pastdue_collected_pct_mtd", "% of portfolio collected from past due (MTD)", "pct"],
    ["deductions_resolved_pct_mtd", "% of deductions resolved (MTD)", "pct"], ["customers", "Customers", "int"]);
  // short on-page table: the chosen figure and its changes
  const shortCols = [[metric, mLabel, "money"], [`${metric}_vs_prior`, "vs last day", "delta"],
    [`${metric}_vs_start`, "vs month start", "delta"]];
  if (B.compare) shortCols.push([`${metric}_vs_compare`, cmpLabel, "delta"]);
  shortCols.push(["collected_mtd", "Collected (MTD)", "money"], ["collected_pastdue_mtd", "Collected past due (MTD)", "money"],
    ["deductions_resolved_mtd", "Deductions resolved (MTD)", "money"]);

  // "biggest moves": groups ranked by the size of their change, signed (a fall in AR / past due /
  // open deductions is good; a fall in collected / resolved is not)
  const goodDown = ["open", "past_due", "deductions"].includes(metric);
  const moves = (suffix, title) => {
    const key = `${metric}_${suffix}`;
    const mv = rows.filter((r) => r[key]).sort((a, b) => Math.abs(b[key]) - Math.abs(a[key]));
    return `<div><div class="sub-h">${esc(title)}</div>${divBars(mv, { value: key, goodDown, top: 10 })}</div>`;
  };
  const moveCharts = [B.prior && moves("vs_prior", "Biggest moves vs last day"),
    B.month_start && moves("vs_start", "Biggest moves vs month start"),
    B.compare && moves("vs_compare", `Biggest moves ${cmpLabel}`)].filter(Boolean);

  panel.innerHTML = `
    <div class="card"><div class="baseline-row" style="flex-wrap:wrap">
      <label class="field inline"><span>Break down by</span><select id="bd-dim">${dims}</select></label>
      <label class="field inline"><span>Compare with</span><select id="bd-cmp">${cmpOpts}</select></label>
      <span class="seg">${metOpts}</span>
      <a class="link-btn" id="bd-export" style="margin-left:auto">Export ›</a></div>
      <p class="sub" style="margin:8px 0 0">${esc(B.dim_label)} on <b>${lbl(B.as_of)}</b> · last day ${B.prior ? lbl(B.prior) : "—"} ·
        month start ${B.month_start ? lbl(B.month_start) : "— (this is the month's first upload)"}${B.compare ? ` · compared with <b>${lbl(B.compare)}</b>` : ""}</p></div>
    <div class="kpis">
      ${kpi(mLabel, money(sum(metric)), `<span class="delta-ctx">${signed(sumD(`${metric}_vs_prior`))} vs last day · ${signed(sumD(`${metric}_vs_start`))} vs month start</span>`)}
      ${B.compare ? kpi(`${mLabel} ${cmpLabel}`, signed(sumD(`${metric}_vs_compare`))) : ""}
      ${kpi("Collected (MTD)", money(sum("collected_mtd")), `<span class="delta-ctx">${money(sum("collected_pastdue_mtd"), { compact: true })} from past due</span>`)}
      ${kpi("Deductions resolved (MTD)", money(sum("deductions_resolved_mtd")))}
    </div>
    ${tableCard(`${esc(B.dim_label)} · ${esc(mLabel)}`,
      "Click for the full table: every figure against the last day, the month start" + (B.compare ? " and the chosen day" : "") + ", plus month to date.",
      `<div class="grid-2e"><div><div class="sub-h">${esc(mLabel)} on the day</div>${hbars(rows, { value: metric, top: 12, drill: (row) => dimDrill(row, B.dimension) })}</div>
        ${moveCharts[0] || ""}</div>
       ${moveCharts.length > 1 ? `<div class="grid-2e">${moveCharts.slice(1).join("")}</div>` : ""}`,
      leaderTable(rows, B.dim_label, cols), { count: rows.length })}
    <div class="card"><div class="card-head"><div><h3>${esc(mLabel)} by ${esc(B.dim_label.toLowerCase())}</h3>
      <p class="sub">The chosen figure against the last day, the month start${B.compare ? " and " + lbl(B.compare) : ""}, plus month to date.</p></div></div>
      ${wrapTable(leaderTable(rows, B.dim_label, shortCols))}</div>`;
  $("#bd-dim", panel).onchange = (e) => { state.bdDim = e.target.value; panelBreakdown(); };
  $("#bd-cmp", panel).onchange = (e) => { state.bdCompare = e.target.value || null; panelBreakdown(); };
  $$("[data-bdm]", panel).forEach((b) => b.onclick = () => { state.bdMetric = b.dataset.bdm; panelBreakdown(); });
  $("#bd-export", panel).onclick = () => exportXlsx();
}

function panelCustomers() {
  const r = state.report, panel = $("#panel");
  const rows = r.customers || [];
  const mon = monthLabel((r.team && r.team.month) || (r.as_of || "").slice(0, 7));
  const head = `<th class="l">Customer</th><th>Total AR</th><th>Past due</th><th>Past due %</th><th>Collected (day)</th>
    <th>Collected (MTD ${esc(mon)})</th><th>Collected past due (MTD)</th><th>Deductions</th><th>Open items</th>`;
  const body = rows.map((c) => `<tr><td class="l">${esc(c.name)}</td><td>${money(c.open)}</td><td>${money(c.past_due)}</td>
    <td>${c.pastdue_pct == null ? "—" : pct(c.pastdue_pct)}</td><td>${money(c.collected)}</td>
    <td class="strong">${money(c.collected_mtd || 0)}</td><td>${money(c.collected_pastdue_mtd || 0)}</td>
    <td>${money(c.deductions)}</td><td>${num(c.accounts)}</td></tr>`).join("");
  panel.innerHTML = `
    <div class="grid-2">
      <div class="card"><div class="card-head"><h3>Top customers by AR</h3></div>${hbars(rows, { top: 10, drill: (row) => dimDrill(row, "customer") })}</div>
      <div class="card"><div class="card-head"><h3>Top customers by past due</h3></div>${hbars(rows.slice().sort((a, b) => b.past_due - a.past_due), { value: "past_due", top: 10, color: PALETTE[5], drill: (row) => dimDrill(row, "customer") })}</div>
    </div>
    <div class="card" style="margin-top:16px"><div class="card-head"><h3>All customers</h3><span class="muted">${rows.length} shown</span></div>
      <div class="table-wrap"><table class="data-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div></div>`;
}

/* ------------------------------------------------------------------ analysts (contest + baseline + drill-down) */
async function fetchReport(dim) {
  const params = new URLSearchParams({ dimension: dim });
  if (state.asOf) params.set("as_of", state.asOf);
  if (state.filters.length) params.set("filters", JSON.stringify(state.filters));
  return getJSON(`/api/workspaces/${state.ws.id}/report?${params}`);
}
function curBaseline() {
  return Object.assign({ basis: "open", pct: 0.1, overrides: {} },
    (state.report && state.report.baseline) || state.meta.default_baseline || {});
}
async function saveBaseline(patch) {
  const base = Object.assign({}, curBaseline(), patch);
  base.overrides = patch.overrides != null ? patch.overrides : (curBaseline().overrides || {});
  try {
    await sendJSON(`/api/workspaces/${state.ws.id}`, "PATCH", { settings: { baseline: base } });
    await loadReport();
    renderPanel();
    toast("Baseline updated", "good");
  } catch (e) { toast(e.message, "err"); }
}

const ANALYST_DIMS = ["credit_analyst", "dispute_analyst", "analyst", "team", "leader"];

function baselineControls(base, dimLbl) {
  const basisOpts = (state.meta.baseline_bases || [{ key: "open", label: "Total AR" }, { key: "past_due", label: "Past due" }])
    .map((b) => `<button class="seg-b" data-basis="${b.key}" aria-pressed="${base.basis === b.key}">${esc(b.label)}</button>`).join("");
  return `<div class="card baseline-card"><div class="card-head">
      <div><h3>Performance baseline</h3><p class="sub">Each ${esc(dimLbl.toLowerCase())}'s daily target is a share of their portfolio, so performance is judged against book size — not absolute cash. Click anyone to set a custom target.</p></div></div>
    <div class="baseline-row">
      <label class="field inline"><span>Target = % of</span><span class="seg">${basisOpts}</span></label>
      <label class="field inline"><span>Rate</span><input type="number" id="bl-pct" min="0" max="100" step="0.5" value="${(base.pct * 100).toFixed(1)}"><span>%</span></label>
      <span class="muted bl-eg" id="bl-eg"></span>
    </div></div>`;
}
function wireBaseline(panel, dimLbl) {
  $$("[data-basis]", panel).forEach((b) => b.onclick = () => saveBaseline({ basis: b.dataset.basis }));
  const pctIn = $("#bl-pct", panel);
  if (pctIn) pctIn.onchange = () => { const v = Math.max(0, parseFloat(pctIn.value) || 0) / 100; saveBaseline({ pct: v }); };
}

async function panelAnalysts() {
  if (state.analyst) return analystDetail(state.analyst);
  const seq = PANEL_SEQ;
  const panel = $("#panel");
  panel.innerHTML = `<p class="muted">Loading analysts…</p>`;
  const rep = await fetchReport(state.analystDim);
  if (panelStale(seq)) return;   // a later tab switch owns the panel now
  const base = rep.baseline || curBaseline();
  const dimLbl = rep.dim_label || dimLabel(state.analystDim);
  const dispute = state.analystDim === "dispute_analyst";
  /* Ranking is month to date, never a single day, and relative to the portfolio so a small book can
     out-rank a big one:
       credit (and other) analysts: collected from past due this month ÷ their Total AR at the start of the month
       dispute analysts: deductions resolved this month ÷ (resolved this month + still open) */
  const rateKey = dispute ? "deductions_resolved_pct_mtd" : "pastdue_collected_pct_mtd";
  const amtKey = dispute ? "deductions_resolved_mtd" : "collected_pastdue_mtd";
  const rows = rep.rows.slice().sort((a, b) => (b[rateKey] == null) - (a[rateKey] == null)
    || (b[rateKey] || 0) - (a[rateKey] || 0) || (b[amtKey] || 0) - (a[amtKey] || 0));
  const dimChips = ANALYST_DIMS.filter((k) => (state.meta.dimensions || []).some((d) => d.key === k))
    .map((k) => `<button class="pill${k === state.analystDim ? " on" : ""}" data-adim="${k}">${esc(dimLabel(k))}</button>`).join("");
  const mon = monthLabel((rep.team && rep.team.month) || (rep.as_of || "").slice(0, 7));
  const rate = (v) => v == null ? "—" : pct(v);

  const medals = ["🥇", "🥈", "🥉"];
  const podium = rows.slice(0, 3).map((r, i) => `<button class="podium p${i}" data-open="${esc(r.name)}">
      <div class="medal">${medals[i]}</div><div class="pname">${esc(r.name)}</div>
      <div class="pamt">${rate(r[rateKey])}</div>
      ${dispute
        ? `<div class="muted">${money(r.deductions_resolved_mtd || 0, { compact: true })} resolved · ${money(r.deductions || 0, { compact: true })} still open</div>`
        : `<div class="muted">${money(r.collected_pastdue_mtd || 0, { compact: true })} past due collected (MTD)</div>
           <div class="muted">${money(r.opening_open || 0, { compact: true })} portfolio at month start</div>`}</button>`).join("");

  const showPtp = !!rep.has_ptp && state.analystDim === "credit_analyst";
  let head, body, rankNote;
  if (dispute) {
    rankNote = `Ranked by <b>% of deductions resolved this month</b> = deductions resolved in ${esc(mon)} ÷ (resolved in ${esc(mon)} + still open). Cash collected doesn't count here — a dispute analyst's job is clearing deductions.`;
    head = `<th class="l">#</th><th class="l">${esc(dimLbl)}</th><th class="l">% of deductions resolved (MTD)</th>
      <th>Resolved (MTD ${esc(mon)})</th><th>Resolved (day)</th><th>Deductions still open</th><th>Customers</th>`;
    body = rows.map((r, i) => `<tr data-open="${esc(r.name)}">
      <td class="l">${i + 1}</td><td class="l strong">${esc(r.name)}</td>
      <td class="l">${r[rateKey] == null ? "—" : rateBar(r[rateKey])}</td>
      <td class="strong">${money(r.deductions_resolved_mtd || 0)}</td><td>${money(r.deductions_resolved || 0)}</td>
      <td>${money(r.deductions || 0)}</td><td>${num(r.customers || 0)}</td></tr>`).join("");
  } else {
    rankNote = `Ranked by <b>% of portfolio collected from past due this month</b> = past due collected in ${esc(mon)} ÷ the analyst's Total AR at the start of the month. A $50M book that collects $20M (40%) ranks above a $100M book that collects $20M (20%).`;
    head = `<th class="l">#</th><th class="l">${esc(dimLbl)}</th><th class="l">% of portfolio collected from past due (MTD)</th>
      <th>Collected past due (MTD ${esc(mon)})</th><th>Portfolio at month start</th><th>Collectible AR</th><th>Past due</th>
      <th>Collected (MTD)</th><th>Collected (day)</th><th>Collected past due (day)</th>
      <th>Baseline target (day)</th>${showPtp ? `<th>Set to pay</th>` : ""}`;
    body = rows.map((r, i) => `<tr data-open="${esc(r.name)}">
      <td class="l">${i + 1}</td><td class="l strong">${esc(r.name)}${(base.overrides || {})[r.name] != null ? ` <span class="tag">custom</span>` : ""}</td>
      <td class="l">${r[rateKey] == null ? "—" : rateBar(r[rateKey])}</td>
      <td class="strong">${money(r.collected_pastdue_mtd || 0)}</td><td>${money(r.opening_open || 0)}</td>
      <td>${money(r.open)}</td><td>${money(r.past_due)} <small class="muted">${r.pastdue_pct == null ? "" : pct(r.pastdue_pct)}</small></td>
      <td>${money(r.collected_mtd || 0)}</td><td>${money(r.collected)}</td><td>${money(r.collected_pastdue)}</td>
      <td>${money(r.target)}</td>
      ${showPtp ? `<td>${money(r.ptp || 0)} <small class="muted">${num(r.ptp_accounts || 0)} acct${(r.ptp_accounts || 0) === 1 ? "" : "s"}</small></td>` : ""}</tr>`).join("");
  }
  const charts = dispute
    ? `<div class="card"><div class="card-head"><h3>% of deductions resolved this month</h3></div>
        ${hbars(rows, { value: rateKey, fmt: rate, color: C_COLLECT, top: 12, drill: (row) => dimDrill(row, state.analystDim) })}</div>
       <div class="card"><div class="card-head"><h3>Deductions resolved (MTD)</h3></div>
        ${hbars(rows.slice().sort((a, b) => (b.deductions_resolved_mtd || 0) - (a.deductions_resolved_mtd || 0)), { value: "deductions_resolved_mtd", top: 12, drill: (row) => dimDrill(row, state.analystDim) })}</div>`
    : `<div class="card"><div class="card-head"><h3>% of portfolio collected from past due this month</h3></div>
        ${hbars(rows, { value: rateKey, fmt: rate, color: C_COLLECT, top: 12, drill: (row) => dimDrill(row, state.analystDim) })}</div>
       <div class="card"><div class="card-head"><h3>Portfolio at month start (book size)</h3></div>
        ${hbars(rows.slice().sort((a, b) => (b.opening_open || 0) - (a.opening_open || 0)), { value: "opening_open", top: 12, drill: (row) => dimDrill(row, state.analystDim) })}</div>`;

  panel.innerHTML = `
    <div class="an-top">
      <div class="pill-row">${dimChips}</div>
    </div>
    ${dispute ? "" : baselineControls(base, dimLbl)}
    <div class="sect-label">${dispute ? "Deductions contest" : "Collections contest"} · month to date, ${esc(mon)} · as of ${esc(rep.period_label || rep.as_of)}</div>
    <p class="rank-note">${rankNote}</p>
    <div class="podium-row">${podium}</div>
    <div class="grid-2e">${charts}</div>
    <div class="card"><div class="card-head"><div><h3>Leaderboard</h3><p class="sub">Click anyone for their daily collections, aging and customers.</p></div></div>
      <div class="table-wrap"><table class="data-table rowlink"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div></div>`;

  if (!dispute) wireBaseline(panel, dimLbl);
  $$("[data-adim]", panel).forEach((b) => b.onclick = () => { state.analystDim = b.dataset.adim; panelAnalysts(); });
  $$("[data-open]", panel).forEach((el) => el.onclick = () => { state.analyst = el.dataset.open; analystDetail(state.analyst); });
  const eg = $("#bl-eg", panel);
  if (eg && rows[0]) { const basisV = base.basis === "past_due" ? rows[0].past_due : rows[0].open;
    eg.textContent = `e.g. ${rows[0].name}: ${pct(base.pct)} × ${money(basisV, { compact: true })} = ${money(rows[0].target, { compact: true })}/day`; }
}

async function analystDetail(name) {
  const seq = PANEL_SEQ;
  const panel = $("#panel");
  panel.innerHTML = `<p class="muted">Loading ${esc(name)}…</p>`;
  const params = new URLSearchParams({ name, dimension: state.analystDim });
  if (state.asOf) params.set("as_of", state.asOf);
  let d;
  try { d = await getJSON(`/api/workspaces/${state.ws.id}/analyst?${params}`); }
  catch (e) { if (panelStale(seq)) return; toast(e.message, "err"); state.analyst = null; return panelAnalysts(); }
  if (panelStale(seq)) return;   // tab switched while loading this analyst
  const s = d.summary, base = d.baseline || curBaseline();
  const ov = (base.overrides || {})[name];
  const custHead = `<th class="l">Customer</th><th>Open AR</th><th>Past due</th><th>Past due %</th><th>Collected</th><th>Deductions</th><th>Open items</th>`;
  const custBody = d.customers.map((c) => `<tr><td class="l">${esc(c.name)}</td><td>${money(c.open)}</td><td>${money(c.past_due)}</td>
    <td>${c.pastdue_pct == null ? "—" : pct(c.pastdue_pct)}</td><td>${money(c.collected)}</td><td>${money(c.deductions)}</td><td>${num(c.accounts)}</td></tr>`).join("");
  const dailyHead = `<th class="l">Date</th><th>Collected</th><th>Target</th><th class="l">Attainment</th><th>Open AR</th><th>Past due</th>`;
  const dailyBody = d.daily.slice().reverse().map((p) => `<tr><td class="l">${esc((d.period_labels && d.period_labels[p.date]) || p.date)}</td>
    <td>${money(p.collected)}</td><td>${money(p.target)}</td><td class="l">${p.attainment == null ? "—" : attBar(p.attainment)}</td>
    <td>${money(p.open)}</td><td>${money(p.past_due)}</td></tr>`).join("");

  panel.innerHTML = `
    <div class="an-head">
      <button class="btn btn-sm" id="an-back">‹ All analysts</button>
      <div class="an-name"><h2>${esc(name)}</h2><span class="muted">${esc(d.dim_label)} · as of ${esc((d.period_labels && d.period_labels[d.as_of]) || d.as_of)}</span></div>
    </div>
    <div class="an-hero">
      <div class="card hero-ring">${ring(s.attainment || 0, { label: "Attainment", sub: "collected ÷ target" })}</div>
      <div class="kpis an-kpis">
        ${kpi("Collectible AR", money(s.open), `<span class="delta-ctx">${num(s.customers)} customers · ${num(s.accounts)} items</span>`)}
        ${kpi("Past due", money(s.past_due), `<span class="delta ${s.pastdue_pct > 0.2 ? "bad" : "good"}">${pct(s.pastdue_pct)}</span>`)}
        ${kpi("Collected (day)", money(s.collected), `<span class="delta-ctx">${money(s.collected_pastdue, { compact: true })} past due</span>`)}
        ${kpi("Baseline target", money(s.target), `<span class="delta-ctx">${ov != null ? "custom" : pct(base.pct) + " of " + (base.basis === "past_due" ? "past due" : "AR")}</span>`)}
        ${kpi("Deductions open", money(s.deductions), `<span class="delta-ctx">${money(s.deductions_resolved, { compact: true })} resolved</span>`)}
        ${kpi("Credit memos", money(s.credits))}
      </div>
    </div>
    <div class="card target-card"><div class="card-head"><div><h3>Custom target</h3><p class="sub">Override the baseline for ${esc(name)} with a fixed daily collection target.</p></div></div>
      <div class="baseline-row">
        <label class="field inline"><span>Daily target</span><input type="number" id="ov-val" min="0" step="1000" placeholder="${Math.round(s.target)}" value="${ov != null ? Math.round(ov) : ""}"></label>
        <button class="btn btn-sm btn-primary" id="ov-save">Set target</button>
        ${ov != null ? `<button class="btn btn-sm" id="ov-clear">Reset to baseline</button>` : ""}
      </div></div>

    <div class="card"><div class="card-head"><h3>Daily collections by aging bucket</h3>
      <span class="muted">which bucket the cash came from, each day</span></div>
      ${stackedDaily(d.daily, d.buckets, { drill: (p, i) => dayDrill(p, i, d.daily) })}</div>
    <div class="grid-2">
      <div class="card"><div class="card-head"><h3>Collected vs baseline by day</h3></div>
        ${lineChart(d.daily, [{ key: "collected", label: "Collected", color: C_COLLECT }, { key: "target", label: "Target", color: C_TARGET, dash: true }], { drill: (p, i) => dayDrill(p, i, d.daily) })}</div>
      <div class="card"><div class="card-head"><h3>Open AR &amp; past due by day</h3></div>
        ${lineChart(d.daily, [{ key: "open", label: "Open AR", color: C_AR }, { key: "past_due", label: "Past due", color: C_PASTDUE }], { drill: (p, i) => dayDrill(p, i, d.daily) })}</div>
    </div>
    <div class="grid-2">
      <div class="card"><div class="card-head"><h3>Current book by aging bucket</h3></div>${agingBar(d.aging)}</div>
      <div class="card"><div class="card-head"><h3>Customers</h3><span class="muted">${d.customers.length} shown</span></div>
        <div class="table-wrap short"><table class="data-table"><thead><tr>${custHead}</tr></thead><tbody>${custBody}</tbody></table></div></div>
    </div>
    <div class="card"><div class="card-head"><h3>Day-by-day detail</h3></div>
      <div class="table-wrap"><table class="data-table"><thead><tr>${dailyHead}</tr></thead><tbody>${dailyBody}</tbody></table></div></div>`;

  $("#an-back", panel).onclick = () => { state.analyst = null; panelAnalysts(); };
  $("#ov-save", panel).onclick = () => {
    const v = parseFloat($("#ov-val", panel).value);
    const overrides = Object.assign({}, base.overrides || {});
    if (isNaN(v)) { delete overrides[name]; } else overrides[name] = v;
    saveBaseline({ overrides });
  };
  const clr = $("#ov-clear", panel);
  if (clr) clr.onclick = () => { const overrides = Object.assign({}, base.overrides || {}); delete overrides[name]; saveBaseline({ overrides }); };
}

/* ------------------------------------------------------------------ analyst mapping */
async function panelMapping() {
  const seq = PANEL_SEQ;
  const panel = $("#panel");
  panel.innerHTML = `<p class="muted">Loading mapping…</p>`;
  const data = await getJSON(`/api/workspaces/${state.ws.id}/analysts`);
  if (panelStale(seq)) return;
  const rows = data.rows;
  const head = `<th class="l">Customer #</th><th class="l">Name</th><th class="l">Credit analyst</th><th class="l">Dispute analyst</th><th class="l">Email</th>`;
  const body = rows.map((r, i) => `<tr data-i="${i}">
    <td class="l">${esc(r.customer_no)}</td>
    <td class="l" contenteditable data-f="customer">${esc(r.customer || "")}</td>
    <td class="l" contenteditable data-f="credit_analyst">${esc(r.credit_analyst || "")}</td>
    <td class="l" contenteditable data-f="dispute_analyst">${esc(r.dispute_analyst || "")}</td>
    <td class="l" contenteditable data-f="email">${esc(r.email || "")}</td></tr>`).join("");
  panel.innerHTML = `
    <div class="card"><div class="card-head">
      <div><h3>Customer → analyst mapping</h3><p class="sub">${data.count} customers${data.filename ? " · from " + esc(data.filename) : ""}. Each customer is credited to its credit analyst; disputes to its dispute analyst. Edit cells inline, or upload a new file.</p></div>
      <div class="modal-actions">
        <label class="btn btn-sm"><input type="file" id="amap-file" accept=".csv,.tsv,.txt,.xlsx,.xls" hidden>Upload mapping</label>
        <button class="btn btn-sm btn-primary" id="amap-save">Save edits</button>
      </div></div>
      ${rows.length ? `<div class="table-wrap"><table class="data-table amap"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`
      : `<p class="muted">No mapping yet. Upload a file with Customer, Credit Analyst and Dispute Analyst columns.</p>`}
    </div>`;
  $("#amap-file", panel).onchange = async (e) => {
    const f = e.target.files[0]; if (!f) return;
    try { const res = await upload(`/api/workspaces/${state.ws.id}/analysts/upload`, f);
      toast(`Mapping updated: ${res.count} customers`, "good"); panelMapping(); loadReport();
    } catch (err) { toast(err.message, "err"); }
  };
  $("#amap-save", panel).onclick = async () => {
    const out = $$("tr[data-i]", panel).map((tr) => {
      const o = { customer_no: tr.children[0].textContent.trim() };
      $$("[data-f]", tr).forEach((td) => o[td.dataset.f] = td.textContent.trim());
      return o;
    });
    try { await sendJSON(`/api/workspaces/${state.ws.id}/analysts`, "PUT", { rows: out });
      toast("Mapping saved", "good"); loadReport();
    } catch (err) { toast(err.message, "err"); }
  };
}

/* ------------------------------------------------------------------ columns & rules */
let setupMapping = null;
async function panelSetup() {
  const seq = PANEL_SEQ;
  const panel = $("#panel");
  panel.innerHTML = `<p class="muted">Loading mapping…</p>`;
  const data = await getJSON(`/api/workspaces/${state.ws.id}/mapping`);
  if (panelStale(seq)) return;
  setupMapping = JSON.parse(JSON.stringify(data.mapping));
  renderSetup(data);
}
function renderSetup(data) {
  const panel = $("#panel");
  const cols = data.columns;
  const colOpts = (sel) => `<option value="">— none —</option>` +
    cols.map((c) => `<option value="${esc(c)}"${c === sel ? " selected" : ""}>${esc(c)}</option>`).join("");
  const mapped = data.roles.filter((role) => setupMapping[role.key]).length;
  const roleRows = data.roles.map((role) => `<label class="bind-cell${setupMapping[role.key] ? " set" : role.req ? " req" : ""}">
    <span class="bind-name">${esc(role.label)}${role.req ? " *" : ""}${role.hint ? `<small>${esc(role.hint)}</small>` : ""}</span>
    <select data-role="${role.key}">${colOpts(setupMapping[role.key])}</select></label>`).join("");
  const dtypeOpts = state.meta.types.map((t) =>
    `<option value="${t.type}"${t.type === (setupMapping.default_type || "invoice") ? " selected" : ""}>${esc(t.label)}</option>`).join("");
  const notice = state.setupNotice
    ? `<div class="setup-alert"><b>One quick step:</b> ${esc(state.setupNotice)} Pick it under <b>Open item amount</b> below, then <b>Save &amp; apply</b>.</div>` : "";
  panel.innerHTML = `
    <div class="setup-intro">
      <div><p class="eyebrow">Columns &amp; rules</p><h2 class="setup-h">How CloseLoop reads your report</h2>
        <p class="muted setup-lede">Two steps: map the columns that carry each role, then set the rules that decide which rows are collectible invoices versus credits, deductions and payments. Only <b>invoices</b> count toward AR and collections.</p></div>
      <button class="btn btn-primary" id="setup-save">Save &amp; apply</button>
    </div>
    ${notice}

    <div class="card">
      <details class="setup-det"${mapped <= data.roles.filter((r) => r.req).length ? " open" : ""}>
        <summary><h3>1 · Column mapping</h3><span class="det-note muted">${mapped} of ${data.roles.length} mapped — usually auto-detected</span></summary>
        <div class="binds-grid">${roleRows}</div>
      </details>
    </div>

    <div class="card">
      <div class="card-head"><div><h3>2 · Row classification rules</h3>
        <p class="sub">Checked top to bottom — the first rule a row matches wins. Anything unmatched becomes the fallback type below.</p></div>
        <button class="btn btn-sm" id="rule-add">+ Add rule</button></div>
      <div id="rules"></div>
      <label class="field inline fallback"><span>Unmatched rows are</span>
        <select id="default-type">${dtypeOpts}</select></label>
    </div>

    <div class="card"><div class="card-head"><div><h3>3 · Preview</h3>
      <p class="sub">How today's rows classify with these settings.</p></div></div>
      <div id="setup-preview"></div></div>`;
  $$("[data-role]", panel).forEach((s) => s.onchange = () => { setupMapping[s.dataset.role] = s.value || undefined; });
  $("#default-type", panel).onchange = (e) => { setupMapping.default_type = e.target.value; };
  $("#rule-add", panel).onclick = () => { (setupMapping.rules = setupMapping.rules || []).push({ label: "New rule", type: "deduction", match: "any", when: [{ column: cols[0], op: "in", value: "" }] }); renderRules(data); };
  $("#setup-save", panel).onclick = () => saveSetup();
  renderRules(data);
  renderSetupPreview(data.preview);
}
function renderRules(data) {
  const host = $("#rules"); if (!host) return;
  const cols = data.columns, types = state.meta.types, ops = state.meta.ops;
  const rules = setupMapping.rules || [];
  host.innerHTML = rules.map((rule, ri) => {
    const conds = (rule.when || []).map((c, ci) => `<div class="cond">
      <select data-ccol data-r="${ri}" data-c="${ci}" data-k="column">${cols.map((col) => `<option${col === c.column ? " selected" : ""}>${esc(col)}</option>`).join("")}</select>
      <select data-cop data-r="${ri}" data-c="${ci}" data-k="op">${ops.map((o) => `<option value="${o.op}"${o.op === c.op ? " selected" : ""}>${esc(o.label)}</option>`).join("")}</select>
      <input data-cval data-r="${ri}" data-c="${ci}" data-k="value" value="${esc([].concat(c.value).join(", "))}" placeholder="e.g. DG, DA">
      <button class="icon-btn" data-cdel data-rmcond="${ri}.${ci}" title="Remove condition">✕</button></div>`).join("");
    return `<div class="rule">
      <div class="rule-top"><span class="rule-n">${ri + 1}</span>
        <input class="rule-label" data-r="${ri}" data-k="label" value="${esc(rule.label || "")}" placeholder="Rule name">
        <span class="rule-then">→ classify as</span>
        <select class="rule-type" data-r="${ri}" data-k="type">${types.map((t) => `<option value="${t.type}"${t.type === rule.type ? " selected" : ""}>${esc(t.label)}</option>`).join("")}</select>
        <button class="icon-btn" data-rdel data-rmrule="${ri}" title="Delete rule">🗑</button></div>
      <div class="rule-when"><span class="when-lead">when <select class="rule-match" data-r="${ri}" data-k="match"><option value="any"${rule.match === "any" ? " selected" : ""}>any</option><option value="all"${rule.match === "all" ? " selected" : ""}>all</option></select> of:</span>
        <div class="rule-conds">${conds}</div>
        <button class="link-btn" data-addcond="${ri}">+ condition</button></div></div>`;
  }).join("") || `<p class="muted rule-empty">No rules yet — every row is treated as an invoice. Add a rule to carve out credits, deductions or payments.</p>`;
  $$("[data-k]", host).forEach((el) => el.onchange = el.oninput = () => {
    const ri = +el.dataset.r, k = el.dataset.k;
    if (el.dataset.c != null) {
      const ci = +el.dataset.c;
      let v = el.value;
      if (k === "value" && v.includes(",")) v = v.split(",").map((x) => x.trim()).filter(Boolean);
      setupMapping.rules[ri].when[ci][k] = v;
    } else setupMapping.rules[ri][k] = el.value;
  });
  $$("[data-rmrule]", host).forEach((b) => b.onclick = () => { setupMapping.rules.splice(+b.dataset.rmrule, 1); renderRules(data); });
  $$("[data-addcond]", host).forEach((b) => b.onclick = () => { setupMapping.rules[+b.dataset.addcond].when.push({ column: cols[0], op: "in", value: "" }); renderRules(data); });
  $$("[data-rmcond]", host).forEach((b) => b.onclick = () => { const [ri, ci] = b.dataset.rmcond.split("."); setupMapping.rules[+ri].when.splice(+ci, 1); renderRules(data); });
}
function renderSetupPreview(preview) {
  const host = $("#setup-preview"); if (!host) return;
  if (preview && preview.error) {       // couldn't classify with this mapping — show why, plainly
    host.innerHTML = `<p class="preview-warn">${esc(preview.error)}</p>`; return;
  }
  if (!preview || !preview.types.length) { host.innerHTML = `<p class="muted">Save to see how rows classify.</p>`; return; }
  host.innerHTML = `<div class="chips">${preview.types.map((t) =>
    `<span class="chip ${t.collectible ? "good" : ""}">${esc(t.label)}: ${num(t.rows)} rows · ${money(t.amount, { compact: true })}${t.collectible ? " · counts as AR" : ""}</span>`).join("")}</div>`;
}
async function saveSetup() {
  if (!setupMapping.amount) { toast("Choose the open item amount column first.", "err"); return; }
  try {
    const res = await sendJSON(`/api/workspaces/${state.ws.id}/mapping`, "PUT", { mapping: setupMapping });
    renderSetupPreview(res.preview);
    if (res.preview && res.preview.error) { toast("Saved, but rows didn't classify — see the preview.", "err"); return; }
    state.setupNotice = null;
    toast("Mapping saved", "good");
    loadReport();
  } catch (e) { toast(e.message, "err"); }
}

/* ------------------------------------------------------------------ daily uploads */
async function panelUploads() {
  const seq = PANEL_SEQ;
  const panel = $("#panel");
  panel.innerHTML = `<p class="muted">Loading…</p>`;
  const [ps, ai] = await Promise.all([
    getJSON(`/api/workspaces/${state.ws.id}/periods`),
    getJSON(`/api/workspaces/${state.ws.id}/auto-import`),
  ]);
  if (panelStale(seq)) return;
  const rows = ps.slice().reverse().map((p) => `<tr>
    <td class="l">${esc(p.label)}</td><td class="l">${esc(p.filename || "")}</td><td>${num(p.row_count)}</td>
    <td class="l">${p.warnings && p.warnings.length ? `<span class="chip warn">${esc(p.warnings[0])}</span>` : "<span class='muted'>ok</span>"}</td>
    <td><button class="icon-btn" data-del="${esc(p.period)}" title="Delete this day">🗑</button></td></tr>`).join("");
  const mins = Math.round((ai.interval_secs || 120) / 60 * 10) / 10;
  const every = ai.interval_secs >= 90 ? `${mins} min` : `${ai.interval_secs}s`;
  panel.innerHTML = `
    <div class="card auto-card">
      <div class="card-head"><div>
        <h3>Auto-import from a synced folder <span class="chip ${ai.enabled ? "live" : "off"}" id="ai-badge">${ai.enabled ? "● Watching" : "Off"}</span></h3>
        <p class="sub">Point CloseLoop at the folder your daily <b>Global AR report</b> lands in — a OneDrive- or SharePoint-synced folder on this PC works perfectly. It rescans every <b>${every}</b> and imports any new day on its own. No sign-in, nothing leaves this machine.</p>
      </div></div>
      <div class="auto-grid">
        <label class="field col-wide"><span>Folder (or single file) path</span>
          <input id="ai-path" placeholder="e.g. C:\\Users\\you\\Halcyon Cloud\\Shared Documents\\AR Reports" value="${esc(ai.path || "")}" spellcheck="false"></label>
        <label class="field"><span>File-name pattern</span>
          <input id="ai-pattern" placeholder="*.csv;*.xlsx" value="${esc(ai.pattern || "")}" spellcheck="false"></label>
      </div>
      <div class="auto-actions">
        <label class="toggle"><input type="checkbox" id="ai-enabled"${ai.enabled ? " checked" : ""}><span>Watch this folder</span></label>
        <button class="btn btn-sm" id="ai-save">Save</button>
        <button class="btn btn-primary btn-sm" id="ai-scan">Scan now</button>
        <span class="muted auto-hint">Put the date in each file name (<code>Global_AR_Report_2026-12-11.csv</code>) so days line up.</span>
      </div>
      <div id="ai-status" class="auto-status">${autoStatus(ai)}</div>
    </div>
    <div class="card"><div class="card-head"><div><h3>Daily uploads</h3><p class="sub">Each day's global AR report. Collections and deduction-resolution come from the change between consecutive days.</p></div>
      <label class="btn btn-primary btn-sm"><input type="file" id="up-file" accept=".csv,.tsv,.txt,.xlsx,.xls" hidden>Upload a day</label></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th class="l">Date</th><th class="l">File</th><th>Rows</th><th class="l">Status</th><th></th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
  $("#up-file", panel).onchange = (e) => { if (e.target.files[0]) promptUpload(e.target.files[0]); e.target.value = ""; };
  $$("[data-del]", panel).forEach((b) => b.onclick = async () => {
    if (!confirm("Delete this day's snapshot?")) return;
    await api(`/api/workspaces/${state.ws.id}/periods/${b.dataset.del}`, { method: "DELETE" });
    toast("Snapshot deleted"); await loadWorkspaces(); state.ws = await getJSON(`/api/workspaces/${state.ws.id}`); loadReport(); panelUploads();
  });
  wireAutoImport(panel);
}

function autoStatus(ai) {
  if (!ai.last_scan) {
    return ai.enabled
      ? `<span class="muted">Watching — waiting for the first scan. Press <b>Scan now</b> to import immediately.</span>`
      : `<span class="muted">Not watching yet. Paste a path, tick <b>Watch this folder</b>, and Save.</span>`;
  }
  const r = ai.last_result || {};
  const when = fmtWhen(ai.last_scan);
  const imp = (r.imported || []);
  const errs = (r.errors || []);
  let head;
  if (!r.ok) head = `<span class="chip warn">${esc(r.error || "Scan failed")}</span>`;
  else if (imp.length) head = `<span class="chip live">Imported ${imp.length} new file${imp.length === 1 ? "" : "s"}</span>`;
  else head = `<span class="chip ok">Up to date — no new files</span>`;
  const list = imp.length
    ? `<ul class="auto-list">${imp.map((i) => `<li>✓ <b>${esc(i.file)}</b> → ${esc(i.period)} · ${num(i.rows)} rows</li>`).join("")}</ul>` : "";
  const elist = errs.length
    ? `<ul class="auto-list err">${errs.map((e) => `<li>⚠ <b>${esc(e.file)}</b>: ${esc(e.error)}</li>`).join("")}</ul>` : "";
  return `<div class="auto-status-line">${head}<span class="muted">${ai.ingested} file${ai.ingested === 1 ? "" : "s"} imported in total · last checked ${esc(when)}</span></div>${list}${elist}`;
}

function fmtWhen(iso) {
  const d = new Date(iso); if (isNaN(d)) return iso;
  const s = Math.round((Date.now() - d.getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return d.toLocaleString();
}

async function putAutoImport(body) {
  return sendJSON(`/api/workspaces/${state.ws.id}/auto-import`, "PUT", body);
}

function wireAutoImport(panel) {
  const path = $("#ai-path", panel), pattern = $("#ai-pattern", panel), enabled = $("#ai-enabled", panel);
  const save = async (extra) => {
    const ai = await putAutoImport({ path: path.value.trim(), pattern: pattern.value.trim() || "*.csv;*.xlsx;*.xls", enabled: enabled.checked, ...extra });
    $("#ai-status", panel).innerHTML = autoStatus(ai);
    $("#ai-badge", panel).className = `chip ${ai.enabled ? "live" : "off"}`;
    $("#ai-badge", panel).textContent = ai.enabled ? "● Watching" : "Off";
    return ai;
  };
  $("#ai-save", panel).onclick = async () => { await save(); toast("Auto-import settings saved", "good"); };
  $("#ai-enabled", panel).onchange = async () => { await save(); toast(enabled.checked ? "Watching this folder" : "Auto-import paused", enabled.checked ? "good" : ""); };
  $("#ai-scan", panel).onclick = async (e) => {
    const btn = e.currentTarget; btn.disabled = true; btn.textContent = "Scanning…";
    try {
      if (path.value.trim()) await save({});   // persist the typed path before scanning
      const out = await api(`/api/workspaces/${state.ws.id}/auto-import/scan`, { method: "POST" });
      $("#ai-status", panel).innerHTML = autoStatus(out.config);
      const n = (out.result.imported || []).length;
      toast(out.result.ok ? (n ? `Imported ${n} new file${n === 1 ? "" : "s"}` : "Up to date — no new files") : out.result.error, out.result.ok ? "good" : "err", 5000);
      if (n) { await loadWorkspaces(); state.ws = await getJSON(`/api/workspaces/${state.ws.id}`); loadReport(); }
    } catch (err) { toast(err.message, "err"); }
    finally { btn.disabled = false; btn.textContent = "Scan now"; }
  };
}

/* ------------------------------------------------------------------ upload + export */
const DATE_IN_NAME = /(\d{4})[-_]?(\d{2})[-_]?(\d{2})/;    // 2026-12-11, 2026_12_11, 20261211
function dateFromName(name) {
  const m = DATE_IN_NAME.exec(name || "");
  if (!m) return "";
  const iso = `${m[1]}-${m[2]}-${m[3]}`;
  const d = new Date(iso + "T00:00:00");
  return isNaN(d) ? "" : iso;
}
let pendingFile = null;
function promptUpload(file) {
  if (!file) return;
  pendingFile = file;
  const guess = dateFromName(file.name) || new Date().toISOString().slice(0, 10);
  $("#up-file-line").innerHTML = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M13 2v7h7"/></svg> <b>${esc(file.name)}</b> <span class="muted">${(file.size / 1048576).toFixed(1)} MB</span>`;
  const inp = $("#up-date");
  inp.value = guess;
  $("#up-date-hint").textContent = dateFromName(file.name)
    ? "Date read from the file name — change it if the report is as of a different day."
    : "No date in the file name — defaulting to today. Set the day this report is as of.";
  $("#modal-upload").showModal();
  setTimeout(() => inp.focus(), 30);
}
async function doUpload(file, period) {
  toast(`Uploading ${file.name}…`);
  try {
    const res = await upload(`/api/workspaces/${state.ws.id}/upload`, file, period ? { period } : null);
    toast(`Loaded ${res.rows} rows for ${res.period}`, "good");
    await loadWorkspaces();
    state.ws = await getJSON(`/api/workspaces/${state.ws.id}`);
    state.asOf = res.period;
    loadReport();
    if (state.tab === "uploads") panelUploads();
  } catch (e) { toast(e.message, "err"); }
}
function exportUrl(kind) {
  // The leadership export is the whole pack (overall + every breakdown), so it ignores the on-screen
  // dimension/filters. _t busts any stale cached copy so a fresh upload always re-exports.
  const p = new URLSearchParams();
  if (state.asOf) p.set("as_of", state.asOf);
  p.set("_t", Date.now());
  return `/api/workspaces/${state.ws.id}/export.${kind}?${p}`;
}
async function exportXlsx() {
  // A packaged webview (and some locked-down corporate browsers) ignore <a download> links, so the
  // file never appears. CloseLoop runs locally, so the server writes the workbook to the Downloads
  // folder itself and tells us exactly where — reliable everywhere, no browser download bar needed.
  const p = new URLSearchParams();
  if (state.asOf) p.set("as_of", state.asOf);
  toast("Saving Excel…", "", 2000);
  try {
    const r = await sendJSON(`/api/workspaces/${state.ws.id}/save.xlsx?${p}`, "POST", {});
    toast(`Saved to ${r.folder} — ${r.filename}`, "good", 9000);
  } catch (err) {
    toast("Couldn't save the Excel file: " + err.message, "bad", 8000);
  }
}

/* ------------------------------------------------------------------ router */
async function route() {
  // The launcher opens the app at the root with no hash (run.bat / run.sh / desktop all open
  // http://127.0.0.1:PORT/). Without this, every reopen lands on the portfolio grid instead of the
  // dashboard you were last on — which reads as "it lost my data". Restore the last view instead.
  if (!location.hash) {
    const last = localStorage.getItem("cl-last-route");
    if (last) {
      history.replaceState(null, "", last);           // no hashchange — route() continues below
    } else {
      // Fresh browser profile (e.g. a packaged webview that doesn't keep localStorage between launches):
      // ask the server which portfolio to open so we still land on the dashboard, not the grid.
      try {
        const s = await getJSON("/api/start");
        if (s && s.workspace) history.replaceState(null, "", "#/w/" + s.workspace);
      } catch (_) { /* fall through to the home grid */ }
    }
  }
  const hash = location.hash || "#/home";
  const m = hash.match(/^#\/w\/([a-z0-9]+)/i);
  if (m) {
    const wid = m[1];
    if (!state.ws || state.ws.id !== wid) {
      try { state.ws = await getJSON(`/api/workspaces/${wid}`); }
      catch (_) { localStorage.removeItem("cl-last-route"); location.hash = "#/home"; return; }
      state.asOf = null; state.filters = []; state.dimension = "credit_analyst"; state.tab = "overview"; state.topN = null;
      state.analyst = null; state.analystDim = "credit_analyst";
    }
    localStorage.setItem("cl-last-route", "#/w/" + wid);   // remember where to reopen (browser)
    fetch(`/api/workspaces/${wid}/opened`, { method: "POST" }).catch(() => {});  // and server-side (exe)
    renderSidebar();
    loadReport();
  } else {
    localStorage.setItem("cl-last-route", "#/home");
    renderHome();
  }
}

/* ------------------------------------------------------------------ boot */
async function boot() {
  state.meta = await getJSON("/api/meta");
  $("#app-version").textContent = "v" + state.meta.version;
  await loadWorkspaces();
  window.addEventListener("hashchange", route);
  route();

  // click-to-drill: a mark carrying data-drill opens the figures behind it. Delegated so it covers
  // every chart (including ones re-rendered async), and works on SVG marks via closest().
  document.addEventListener("click", (e) => {
    if (!e.target.closest || e.target.closest(".drill-panel")) return;
    const m = e.target.closest("[data-drill]");
    if (m) {
      const d = DRILL[+m.dataset.drill];
      if (d) { e.preventDefault(); openDrill(d); }
      return;
    }
    const tb = e.target.closest("[data-table]") || e.target.closest("[data-table-card]");
    if (tb && !e.target.closest("a, input, select, label, button:not([data-table])")) {
      e.preventDefault();
      openTable(+(tb.dataset.table ?? tb.dataset.tableCard));
    }
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrill(); });

  $("#btn-theme").onclick = () => {
    const cur = document.documentElement.getAttribute("data-theme");
    const systemDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    const effective = cur || (systemDark ? "dark" : "light");
    const next = effective === "dark" ? "light" : "dark";   // always explicit, so it overrides the OS
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("cl-theme", next);
  };

  // Collapsible sidebar — full (248px) ⇄ rail (62px). Persisted, no-flash via the head script.
  const setNav = (rail, persist = true) => {
    document.documentElement.setAttribute("data-nav", rail ? "rail" : "full");
    const b = $("#btn-collapse");
    b.setAttribute("aria-expanded", String(!rail));
    b.setAttribute("aria-label", rail ? "Expand sidebar" : "Collapse sidebar");
    b.title = (rail ? "Expand sidebar ( \\ )" : "Collapse sidebar ( \\ )");
    if (persist) localStorage.setItem("cl-nav", rail ? "rail" : "full");
  };
  setNav(document.documentElement.getAttribute("data-nav") === "rail", false);
  $("#btn-collapse").onclick = () => setNav(document.documentElement.getAttribute("data-nav") !== "rail");

  const search = $("#ws-search");
  if (search) {
    search.oninput = filterSidebar;
    // In the rail there's no room to type — a click on the search area expands first.
    search.addEventListener("focus", () => { if (document.documentElement.getAttribute("data-nav") === "rail") setNav(false); });
  }

  const newws = () => $("#modal-new").showModal();
  $("#btn-new-ws").onclick = newws;
  $("#btn-new-hero").onclick = newws;
  $("#form-new").onsubmit = async (e) => {
    if (e.submitter && e.submitter.value === "cancel") return;
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const ws = await sendJSON("/api/workspaces", "POST", { name: fd.get("name"), currency: fd.get("currency") || "USD" });
      $("#modal-new").close(); e.target.reset();
      await loadWorkspaces(); location.hash = "#/w/" + ws.id;
    } catch (err) { toast(err.message, "err"); }
  };
  const demo = async (btn) => {
    toast("Building demo portfolio…");
    try { const ws = await api("/api/demo", { method: "POST" }); await loadWorkspaces(); location.hash = "#/w/" + ws.id; toast("Demo loaded", "good"); }
    catch (e) { toast(e.message, "err"); }
  };
  $("#btn-demo").onclick = demo;
  $("#btn-demo-hero").onclick = demo;

  $("#period-select").onchange = (e) => { state.asOf = e.target.value; loadReport(); };
  $("#prev-period").onclick = () => stepDay(-1);
  $("#next-period").onclick = () => stepDay(1);
  $("#file-upload").onchange = (e) => { if (e.target.files[0]) promptUpload(e.target.files[0]); e.target.value = ""; };
  $("#file-empty").onchange = (e) => { if (e.target.files[0]) promptUpload(e.target.files[0]); e.target.value = ""; };
  $("#form-upload").onsubmit = (e) => {
    if (e.submitter && e.submitter.value === "cancel") { pendingFile = null; return; }
    e.preventDefault();
    const period = $("#up-date").value;
    if (!period) return;
    $("#modal-upload").close();
    const f = pendingFile; pendingFile = null;
    if (f) doUpload(f, period);
  };

  const expBtn = $("#btn-export"), menu = $("#export-menu");
  expBtn.onclick = () => { menu.hidden = !menu.hidden; };
  document.addEventListener("click", (e) => { if (!e.target.closest(".menu")) menu.hidden = true; });
  // Excel is saved server-side to Downloads (webviews ignore <a download>); PDF/HTML are plain opens,
  // so set their href on the ANCHOR itself (currentTarget), always fresh for the day on screen — never
  // on e.target (the <small> when clicked there, which would leave a stale first-day href).
  $("#exp-xlsx").onclick = (e) => { e.preventDefault(); menu.hidden = true; exportXlsx(); };
  $("#exp-pdf").onclick = (e) => { e.currentTarget.href = exportUrl("html") + "&print=1"; menu.hidden = true; };
  $("#exp-html").onclick = (e) => { e.currentTarget.href = exportUrl("html"); menu.hidden = true; };

  // drag & drop
  let dragc = 0;
  window.addEventListener("dragenter", (e) => { if (state.ws && e.dataTransfer.types.includes("Files")) { dragc++; $("#drop-overlay").hidden = false; } });
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("dragleave", () => { if (--dragc <= 0) $("#drop-overlay").hidden = true; });
  window.addEventListener("drop", (e) => { e.preventDefault(); dragc = 0; $("#drop-overlay").hidden = true; if (state.ws && e.dataTransfer.files[0]) doUpload(e.dataTransfer.files[0]); });

  window.addEventListener("keydown", (e) => {
    if (e.target.matches("input,select,textarea,[contenteditable]")) return;
    if (e.key === "[") stepDay(-1); else if (e.key === "]") stepDay(1);
    else if (e.key === "\\") $("#btn-collapse").click();
    else if (e.key.toLowerCase() === "u" && state.ws) $("#file-upload").click();
  });
  window.addEventListener("resize", () => { if (state.report) moveInk(); });
}
function stepDay(d) {
  if (!state.report) return;
  const ps = state.report.periods, i = ps.indexOf(state.asOf) + d;
  if (i >= 0 && i < ps.length) { state.asOf = ps[i]; loadReport(); }
}

boot();
