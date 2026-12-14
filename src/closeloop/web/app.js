"use strict";
/* CloseLoop AR — single-page dashboard. Vanilla JS, no build step. */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const state = {
  meta: null, workspaces: [], ws: null, report: null,
  dimension: "credit_analyst", filters: [], asOf: null, tab: "overview", topN: null,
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
function money(v, opts = {}) {
  if (v == null || isNaN(v)) return "—";
  const cur = (state.report && state.report.workspace && state.report.workspace.currency) || "USD";
  const abs = Math.abs(v);
  const compact = opts.compact && abs >= 1000;
  try {
    return new Intl.NumberFormat("en-US", {
      style: "currency", currency: cur, notation: compact ? "compact" : "standard",
      maximumFractionDigits: compact ? 1 : 0,
    }).format(v);
  } catch (_) { return (compact ? (v / 1000).toFixed(1) + "k" : Math.round(v).toLocaleString()); }
}
const pct = (v) => (v == null || isNaN(v)) ? "—" : (v * 100).toFixed(1) + "%";
const num = (v) => (v == null || isNaN(v)) ? "—" : Math.round(v).toLocaleString();

function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = "toast" + (kind ? " " + kind : "");
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => { el.style.opacity = "0"; setTimeout(() => el.remove(), 300); }, 3200);
}

/* ------------------------------------------------------------------ charts (hand-built SVG) */
const PALETTE = ["#3b6fb6", "#38a169", "#d98c2b", "#9b5bb8", "#4aa3a3", "#c2556a", "#7a8699", "#b0893f"];

function hbars(rows, { value = "open", label = "name", fmt = money, max = null, color = null, top = 12 } = {}) {
  const data = rows.slice(0, top);
  if (!data.length) return `<p class="muted">No data.</p>`;
  const hi = max != null ? max : Math.max(1, ...data.map((r) => Math.abs(r[value] || 0)));
  const rowH = 30, w = 760, labelW = 150, barW = w - labelW - 92;
  const h = data.length * rowH + 6;
  let svg = `<svg viewBox="0 0 ${w} ${h}" role="img" preserveAspectRatio="xMidYMid meet">`;
  data.forEach((r, i) => {
    const y = i * rowH + 4, v = r[value] || 0, bw = Math.max(2, (Math.abs(v) / hi) * barW);
    const c = color || PALETTE[i % PALETTE.length];
    svg += `<text class="bl" x="0" y="${y + 19}">${esc(String(r[label]).slice(0, 22))}</text>`;
    svg += `<rect class="hb" x="${labelW}" y="${y + 8}" width="${bw}" height="13" rx="3" fill="${c}"><title>${esc(r[label])}: ${esc(fmt(v))}</title></rect>`;
    svg += `<text class="lbl" x="${labelW + bw + 8}" y="${y + 19}">${esc(fmt(v, { compact: true }))}</text>`;
  });
  return `<div class="hchart">${svg}</svg></div>`;
}

function lineChart(points, series) {
  if (!points.length) return `<p class="muted">No history yet.</p>`;
  const w = 760, h = 230, padL = 56, padR = 16, padT = 14, padB = 28;
  const xs = points.map((_, i) => padL + (i / Math.max(1, points.length - 1)) * (w - padL - padR));
  const allVals = series.flatMap((s) => points.map((p) => p[s.key] || 0));
  const hi = Math.max(1, ...allVals), lo = Math.min(0, ...allVals);
  const y = (v) => padT + (1 - (v - lo) / (hi - lo || 1)) * (h - padT - padB);
  let svg = `<svg viewBox="0 0 ${w} ${h}" role="img" preserveAspectRatio="xMidYMid meet">`;
  for (let g = 0; g <= 3; g++) {
    const gy = padT + (g / 3) * (h - padT - padB), gv = hi - (g / 3) * (hi - lo);
    svg += `<line x1="${padL}" y1="${gy}" x2="${w - padR}" y2="${gy}" stroke="var(--grid)" stroke-width="1"/>`;
    svg += `<text class="bl" x="0" y="${gy + 4}">${esc(money(gv, { compact: true }))}</text>`;
  }
  series.forEach((s, si) => {
    const c = s.color || PALETTE[si];
    const d = points.map((p, i) => `${i ? "L" : "M"}${xs[i].toFixed(1)},${y(p[s.key] || 0).toFixed(1)}`).join(" ");
    svg += `<path d="${d}" fill="none" stroke="${c}" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round"/>`;
    points.forEach((p, i) => {
      svg += `<circle cx="${xs[i].toFixed(1)}" cy="${y(p[s.key] || 0).toFixed(1)}" r="3" fill="${c}"><title>${esc(p.date)}: ${esc(money(p[s.key] || 0))}</title></circle>`;
    });
  });
  points.forEach((p, i) => {
    if (i % Math.ceil(points.length / 7) === 0 || i === points.length - 1)
      svg += `<text class="bl" x="${xs[i]}" y="${h - 8}" text-anchor="middle">${esc((p.date || "").slice(5))}</text>`;
  });
  svg += `</svg>`;
  const legend = series.map((s, si) => `<span class="lg"><i style="background:${s.color || PALETTE[si]}"></i>${esc(s.label)}</span>`).join("");
  return `<div class="hchart">${svg}</div><div class="chart-legend">${legend}</div>`;
}

function dailyBars(points, key, { color = PALETTE[1], fmt = money } = {}) {
  if (!points.length) return "";
  const w = 760, h = 150, padL = 56, padR = 16, padT = 10, padB = 26;
  const hi = Math.max(1, ...points.map((p) => p[key] || 0));
  const bw = (w - padL - padR) / points.length * 0.64;
  let svg = `<svg viewBox="0 0 ${w} ${h}" role="img" preserveAspectRatio="xMidYMid meet">`;
  for (let g = 0; g <= 2; g++) {
    const gy = padT + (g / 2) * (h - padT - padB), gv = hi - (g / 2) * hi;
    svg += `<line x1="${padL}" y1="${gy}" x2="${w - padR}" y2="${gy}" stroke="var(--grid)"/>`;
    svg += `<text class="bl" x="0" y="${gy + 4}">${esc(money(gv, { compact: true }))}</text>`;
  }
  points.forEach((p, i) => {
    const x = padL + (i + 0.5) / points.length * (w - padL - padR);
    const bh = ((p[key] || 0) / hi) * (h - padT - padB);
    svg += `<rect class="hb" x="${(x - bw / 2).toFixed(1)}" y="${(h - padB - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(0, bh).toFixed(1)}" rx="2" fill="${color}"><title>${esc(p.date)}: ${esc(fmt(p[key] || 0))}</title></rect>`;
    if (i % Math.ceil(points.length / 7) === 0 || i === points.length - 1)
      svg += `<text class="bl" x="${x}" y="${h - 8}" text-anchor="middle">${esc((p.date || "").slice(5))}</text>`;
  });
  return `<div class="hchart">${svg}</svg></div>`;
}

function agingBar(aging) {
  const total = aging.reduce((a, b) => a + Math.abs(b.amount), 0) || 1;
  const cols = ["#38a169", "#9eb43f", "#d9b02b", "#d98c2b", "#c2556a", "#a23b52"];
  const bar = aging.map((a, i) =>
    `<span style="flex:${Math.abs(a.amount)} 0 0;background:${cols[Math.min(i, cols.length - 1)]}" title="${esc(a.label)}: ${esc(money(a.amount))}"></span>`).join("");
  const legend = aging.map((a, i) =>
    `<span class="lg"><i style="background:${cols[Math.min(i, cols.length - 1)]}"></i>${esc(a.label)} · ${esc(money(a.amount, { compact: true }))} (${((Math.abs(a.amount) / total) * 100).toFixed(0)}%)</span>`).join("");
  return `<div class="aging-bar">${bar}</div><div class="chart-legend" style="margin-top:10px">${legend}</div>`;
}

/* ------------------------------------------------------------------ KPIs */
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
    showView("report");
    renderReport();
  } catch (e) {
    if (String(e.message).includes("Upload")) { showView("empty"); }
    else toast(e.message, "err");
  }
}

/* ------------------------------------------------------------------ sidebar */
function renderSidebar() {
  const list = $("#ws-list");
  list.innerHTML = state.workspaces.map((w) => {
    const active = state.ws && state.ws.id === w.id ? " active" : "";
    const sub = w.latest_period ? `${w.n_periods} day${w.n_periods === 1 ? "" : "s"} · to ${w.latest_period}` : "No data yet";
    return `<a class="ws-item${active}" href="#/w/${w.id}"><b>${esc(w.name)}</b><small>${esc(sub)}</small></a>`;
  }).join("") || `<p class="muted" style="padding:8px 12px;font-size:12.5px">No portfolios yet.</p>`;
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
    <div class="port-grid">${cards}</div>`;
  $$(".port-card[data-go]", host).forEach((b) => b.onclick = () => { location.hash = "#/w/" + b.dataset.go; });
  showView("home");
}

/* ------------------------------------------------------------------ report shell */
const TABS = [
  ["overview", "Overview"], ["breakdown", "Breakdown"], ["customers", "Customers"],
  ["analysts", "Analyst mapping"], ["setup", "Columns & rules"], ["uploads", "Daily uploads"],
];

function renderReport() {
  const r = state.report;
  // period picker
  const sel = $("#period-select");
  sel.innerHTML = r.periods.map((p) => `<option value="${p}"${p === r.as_of ? " selected" : ""}>${esc(r.period_labels[p] || p)}</option>`).join("");
  // tabs
  const tabs = $("#tabs");
  tabs.innerHTML = TABS.map(([k, lbl]) =>
    `<button role="tab" data-tab="${k}" aria-selected="${k === state.tab}">${esc(lbl)}</button>`).join("") + `<span class="tab-ink"></span>`;
  $$("#tabs button").forEach((b) => b.onclick = () => { state.tab = b.dataset.tab; renderReport(); });
  moveInk();
  renderFilterbar();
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
function renderPanel() {
  const fn = { overview: panelOverview, breakdown: panelBreakdown, customers: panelCustomers,
    analysts: panelAnalysts, setup: panelSetup, uploads: panelUploads }[state.tab];
  fn();
}

function panelOverview() {
  const r = state.report, t = r.team;
  const tp = r.trend.points, prev = tp.length > 1 ? tp[tp.length - 2] : null;
  const panel = $("#panel");
  const notes = (r.notes || []).map((n) => `<div class="chip warn">${esc(n)}</div>`).join("");
  panel.innerHTML = `
    ${notes ? `<div class="chips">${notes}</div>` : ""}
    <div class="kpis">
      ${kpi("Total AR", money(t.open), `${delta(t.open, prev ? prev.open : null)}${r.comparatives.prior ? `<span class="delta-ctx">vs ${esc(r.comparatives.prior)}</span>` : ""}`)}
      ${kpi("Current", money(t.current))}
      ${kpi("Past due", money(t.past_due), `<span class="delta ${t.pastdue_pct > 0.2 ? "bad" : "good"}">${pct(t.pastdue_pct)}</span>`)}
      ${kpi("Collected (day)", money(t.collected))}
      ${kpi("Collected past due", money(t.collected_pastdue))}
      ${kpi("Deductions open", money(t.deductions))}
      ${kpi("Deductions resolved", money(t.deductions_resolved))}
      ${kpi("Customers", num(t.customers), `<span class="delta-ctx">${num(t.accounts)} open items</span>`)}
    </div>
    <div class="grid-2">
      <div class="card"><div class="card-head"><h3>AR &amp; past due by day</h3></div>
        ${lineChart(tp, [{ key: "open", label: "Total AR", color: PALETTE[0] }, { key: "past_due", label: "Past due", color: PALETTE[5] }])}</div>
      <div class="card"><div class="card-head"><h3>Collected by day</h3></div>${dailyBars(tp, "collected")}</div>
    </div>
    <div class="grid-2">
      <div class="card"><div class="card-head"><h3>AR by region</h3></div><div id="ov-region"></div></div>
      <div class="card"><div class="card-head"><h3>Aging</h3></div>${agingBar(r.aging)}</div>
    </div>
    <div class="grid-2">
      <div class="card"><div class="card-head"><h3>Top analysts by AR</h3><a class="link-btn" data-dim="credit_analyst">See all ›</a></div>${hbars(r.rows, { top: 7 })}</div>
      <div class="card"><div class="card-head"><h3>Top 5 customers by AR</h3><a class="link-btn" data-tab="customers">See all ›</a></div>${hbars(r.customers, { top: 5 })}</div>
    </div>`;
  // region mini-chart needs its own query (independent dimension)
  fetchDim("region").then((rows) => { const el = $("#ov-region"); if (el) el.innerHTML = hbars(rows, { top: 6 }); });
  $$("[data-dim]", panel).forEach((a) => a.onclick = () => { state.dimension = a.dataset.dim; state.tab = "breakdown"; renderReport(); });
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
  ["pastdue_pct", "Past due %", pct], ["collected", "Collected", money],
  ["collected_pastdue", "Collected (past due)", money], ["deductions", "Deductions open", money],
  ["deductions_resolved", "Deductions resolved", money], ["credits", "Credit memos", money],
  ["accounts", "Open items", num], ["customers", "Customers", num],
];

function metricTable(rows, { sortKey = "open" } = {}) {
  const sorted = rows.slice().sort((a, b) => (b[sortKey] || 0) - (a[sortKey] || 0));
  const head = `<th class="l">${esc(dimLabel(state.dimension))}</th>` +
    METRICS.map(([k, lbl]) => `<th data-sort="${k}" class="${k === sortKey ? "sorted" : ""}">${esc(lbl)}</th>`).join("");
  const body = sorted.map((r) => `<tr><td class="l">${esc(r.name)}</td>` +
    METRICS.map(([k, , fmt]) => `<td>${k === "pastdue_pct" ? (r[k] == null ? "—" : pct(r[k])) : fmt(r[k])}</td>`).join("") + `</tr>`).join("");
  return `<div class="table-wrap"><table class="data-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

function panelBreakdown() {
  const r = state.report, panel = $("#panel");
  const dims = state.meta.dimensions.map((d) =>
    `<label><input type="radio" name="dim" value="${d.key}"${d.key === state.dimension ? " checked" : ""}><span>${esc(d.label)}</span></label>`).join("");
  const topSel = [["", "All"], ["5", "Top 5"], ["10", "Top 10"], ["20", "Top 20"]].map(([v, l]) =>
    `<option value="${v}"${String(state.topN || "") === v ? " selected" : ""}>${l}</option>`).join("");
  panel.innerHTML = `
    <div class="setup-row" style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:center;margin-bottom:14px">
      <div class="chip-pick" id="dim-pick">${dims}</div>
      <label class="field inline"><span>Show</span><select id="topn">${topSel}</select></label>
    </div>
    <div class="card"><div class="card-head"><h3>${esc(dimLabel(state.dimension))} by total AR</h3>
      <a class="link-btn" id="dl-xlsx">Export this view ›</a></div>${hbars(r.rows, { top: 14 })}</div>
    <div class="card" style="margin-top:16px">${metricTable(r.rows)}</div>`;
  $$("#dim-pick input", panel).forEach((inp) => inp.onchange = () => { state.dimension = inp.value; state.topN = state.topN; loadReport(); });
  $("#topn", panel).onchange = (e) => { state.topN = e.target.value || null; loadReport(); };
  $("#dl-xlsx", panel).onclick = () => exportXlsx();
  $$("#panel [data-sort]").forEach((th) => th.onclick = () => {
    panel.querySelector(".card:last-child").innerHTML = metricTable(r.rows, { sortKey: th.dataset.sort });
    $$("#panel [data-sort]").forEach((t) => t.onclick = th.onclick); // rebind
    bindSort(r.rows);
  });
  bindSort(r.rows);
}
function bindSort(rows) {
  $$("#panel [data-sort]").forEach((th) => th.onclick = () => {
    const card = $("#panel .card:last-child");
    card.innerHTML = metricTable(rows, { sortKey: th.dataset.sort });
    bindSort(rows);
  });
}

function panelCustomers() {
  const r = state.report, panel = $("#panel");
  const rows = r.customers || [];
  const head = `<th class="l">Customer</th><th>Total AR</th><th>Past due</th><th>Past due %</th><th>Collected</th><th>Deductions</th><th>Open items</th>`;
  const body = rows.map((c) => `<tr><td class="l">${esc(c.name)}</td><td>${money(c.open)}</td><td>${money(c.past_due)}</td>
    <td>${c.pastdue_pct == null ? "—" : pct(c.pastdue_pct)}</td><td>${money(c.collected)}</td><td>${money(c.deductions)}</td><td>${num(c.accounts)}</td></tr>`).join("");
  panel.innerHTML = `
    <div class="grid-2">
      <div class="card"><div class="card-head"><h3>Top customers by AR</h3></div>${hbars(rows, { top: 10 })}</div>
      <div class="card"><div class="card-head"><h3>Top customers by past due</h3></div>${hbars(rows.slice().sort((a, b) => b.past_due - a.past_due), { value: "past_due", top: 10, color: PALETTE[5] })}</div>
    </div>
    <div class="card" style="margin-top:16px"><div class="card-head"><h3>All customers</h3><span class="muted">${rows.length} shown</span></div>
      <div class="table-wrap"><table class="data-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div></div>`;
}

/* ------------------------------------------------------------------ analyst mapping */
async function panelAnalysts() {
  const panel = $("#panel");
  panel.innerHTML = `<p class="muted">Loading mapping…</p>`;
  const data = await getJSON(`/api/workspaces/${state.ws.id}/analysts`);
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
      toast(`Mapping updated: ${res.count} customers`, "good"); panelAnalysts(); loadReport();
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
  const panel = $("#panel");
  panel.innerHTML = `<p class="muted">Loading mapping…</p>`;
  const data = await getJSON(`/api/workspaces/${state.ws.id}/mapping`);
  setupMapping = JSON.parse(JSON.stringify(data.mapping));
  renderSetup(data);
}
function renderSetup(data) {
  const panel = $("#panel");
  const cols = data.columns;
  const colOpts = (sel) => `<option value="">— none —</option>` +
    cols.map((c) => `<option value="${esc(c)}"${c === sel ? " selected" : ""}>${esc(c)}</option>`).join("");
  const roleRows = data.roles.map((role) => `<label class="bind-row"><span>${esc(role.label)}${role.req ? " *" : ""}
    ${role.hint ? `<small class="muted">${esc(role.hint)}</small>` : ""}</span>
    <select data-role="${role.key}">${colOpts(setupMapping[role.key])}</select></label>`).join("");
  panel.innerHTML = `
    <div class="grid-2e">
      <div class="card"><div class="card-head"><h3>Column mapping</h3></div>
        <p class="sub">Tell CloseLoop which column plays each role in your AR report.</p>
        <div class="binds">${roleRows}</div></div>
      <div class="card"><div class="card-head"><h3>Row classification rules</h3><button class="btn btn-sm" id="rule-add">+ Rule</button></div>
        <p class="sub">First matching rule wins. Everything unmatched is <b>${esc(setupMapping.default_type || "invoice")}</b>. Only <b>invoices</b> count as collectible AR.</p>
        <div id="rules"></div></div>
    </div>
    <div class="card" style="margin-top:16px"><div class="card-head"><h3>Preview</h3>
      <button class="btn btn-primary btn-sm" id="setup-save">Save &amp; apply</button></div>
      <div id="setup-preview"></div></div>`;
  $$("[data-role]", panel).forEach((s) => s.onchange = () => { setupMapping[s.dataset.role] = s.value || undefined; });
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
      <input data-cval data-r="${ri}" data-c="${ci}" data-k="value" value="${esc([].concat(c.value).join(", "))}" placeholder="DG, DA…">
      <button class="icon-btn" data-cdel data-rmcond="${ri}.${ci}">✕</button></div>`).join("");
    return `<div class="rule">
      <div class="rule-head">
        <input class="rule-label" data-r="${ri}" data-k="label" value="${esc(rule.label || "")}">
        <select data-r="${ri}" data-k="type">${types.map((t) => `<option value="${t.type}"${t.type === rule.type ? " selected" : ""}>${esc(t.label)}</option>`).join("")}</select>
        <select data-r="${ri}" data-k="match"><option value="any"${rule.match === "any" ? " selected" : ""}>match any</option><option value="all"${rule.match === "all" ? " selected" : ""}>match all</option></select>
        <button class="icon-btn" data-rdel data-rmrule="${ri}">🗑</button></div>
      <div class="rule-conds">${conds}<button class="link-btn" data-addcond="${ri}">+ condition</button></div></div>`;
  }).join("") || `<p class="muted">No rules — every row is treated as an invoice.</p>`;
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
  if (!preview || !preview.types.length) { host.innerHTML = `<p class="muted">Save to see how rows classify.</p>`; return; }
  host.innerHTML = `<div class="chips">${preview.types.map((t) =>
    `<span class="chip ${t.collectible ? "good" : ""}">${esc(t.label)}: ${num(t.rows)} rows · ${money(t.amount, { compact: true })}${t.collectible ? " · counts as AR" : ""}</span>`).join("")}</div>`;
}
async function saveSetup() {
  try {
    const res = await sendJSON(`/api/workspaces/${state.ws.id}/mapping`, "PUT", { mapping: setupMapping });
    renderSetupPreview(res.preview);
    toast("Mapping saved", "good");
    loadReport();
  } catch (e) { toast(e.message, "err"); }
}

/* ------------------------------------------------------------------ daily uploads */
async function panelUploads() {
  const panel = $("#panel");
  panel.innerHTML = `<p class="muted">Loading…</p>`;
  const ps = await getJSON(`/api/workspaces/${state.ws.id}/periods`);
  const rows = ps.slice().reverse().map((p) => `<tr>
    <td class="l">${esc(p.label)}</td><td class="l">${esc(p.filename || "")}</td><td>${num(p.row_count)}</td>
    <td class="l">${p.warnings && p.warnings.length ? `<span class="chip warn">${esc(p.warnings[0])}</span>` : "<span class='muted'>ok</span>"}</td>
    <td><button class="icon-btn" data-del="${esc(p.period)}" title="Delete this day">🗑</button></td></tr>`).join("");
  panel.innerHTML = `
    <div class="card"><div class="card-head"><div><h3>Daily uploads</h3><p class="sub">Each day's global AR report. Collections and deduction-resolution come from the change between consecutive days.</p></div>
      <label class="btn btn-primary btn-sm"><input type="file" id="up-file" accept=".csv,.tsv,.txt,.xlsx,.xls" hidden>Upload a day</label></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th class="l">Date</th><th class="l">File</th><th>Rows</th><th class="l">Status</th><th></th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
  $("#up-file", panel).onchange = (e) => { if (e.target.files[0]) doUpload(e.target.files[0]); };
  $$("[data-del]", panel).forEach((b) => b.onclick = async () => {
    if (!confirm("Delete this day's snapshot?")) return;
    await api(`/api/workspaces/${state.ws.id}/periods/${b.dataset.del}`, { method: "DELETE" });
    toast("Snapshot deleted"); await loadWorkspaces(); state.ws = await getJSON(`/api/workspaces/${state.ws.id}`); loadReport(); panelUploads();
  });
}

/* ------------------------------------------------------------------ upload + export */
async function doUpload(file) {
  toast(`Uploading ${file.name}…`);
  try {
    const res = await upload(`/api/workspaces/${state.ws.id}/upload`, file);
    toast(`Loaded ${res.rows} rows for ${res.period}`, "good");
    await loadWorkspaces();
    state.ws = await getJSON(`/api/workspaces/${state.ws.id}`);
    state.asOf = res.period;
    loadReport();
  } catch (e) { toast(e.message, "err"); }
}
function exportUrl(kind) {
  const p = new URLSearchParams();
  if (state.asOf) p.set("as_of", state.asOf);
  p.set("dimension", state.dimension);
  if (state.filters.length) p.set("filters", JSON.stringify(state.filters));
  return `/api/workspaces/${state.ws.id}/export.${kind}?${p}`;
}
function exportXlsx() { window.location = exportUrl("xlsx"); }

/* ------------------------------------------------------------------ router */
async function route() {
  const hash = location.hash || "#/home";
  const m = hash.match(/^#\/w\/([a-z0-9]+)/i);
  if (m) {
    const wid = m[1];
    if (!state.ws || state.ws.id !== wid) {
      try { state.ws = await getJSON(`/api/workspaces/${wid}`); }
      catch (_) { location.hash = "#/home"; return; }
      state.asOf = null; state.filters = []; state.dimension = "credit_analyst"; state.tab = "overview"; state.topN = null;
    }
    renderSidebar();
    loadReport();
  } else {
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

  $("#btn-theme").onclick = () => {
    const cur = document.documentElement.getAttribute("data-theme") === "dark" ? "" : "dark";
    if (cur) document.documentElement.setAttribute("data-theme", cur); else document.documentElement.removeAttribute("data-theme");
    localStorage.setItem("cl-theme", cur);
  };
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
  $("#file-upload").onchange = (e) => { if (e.target.files[0]) doUpload(e.target.files[0]); };
  $("#file-empty").onchange = (e) => { if (e.target.files[0]) doUpload(e.target.files[0]); };

  const expBtn = $("#btn-export"), menu = $("#export-menu");
  expBtn.onclick = () => { menu.hidden = !menu.hidden; };
  document.addEventListener("click", (e) => { if (!e.target.closest(".menu")) menu.hidden = true; });
  $("#exp-xlsx").onclick = (e) => { e.preventDefault(); exportXlsx(); menu.hidden = true; };
  $("#exp-html").onclick = (e) => { e.target.href = exportUrl("html"); };

  // drag & drop
  let dragc = 0;
  window.addEventListener("dragenter", (e) => { if (state.ws && e.dataTransfer.types.includes("Files")) { dragc++; $("#drop-overlay").hidden = false; } });
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("dragleave", () => { if (--dragc <= 0) $("#drop-overlay").hidden = true; });
  window.addEventListener("drop", (e) => { e.preventDefault(); dragc = 0; $("#drop-overlay").hidden = true; if (state.ws && e.dataTransfer.files[0]) doUpload(e.dataTransfer.files[0]); });

  window.addEventListener("keydown", (e) => {
    if (e.target.matches("input,select,textarea,[contenteditable]")) return;
    if (e.key === "[") stepDay(-1); else if (e.key === "]") stepDay(1);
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
