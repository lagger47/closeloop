/* CloseLoop web app — no framework, no build step. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
const SYMBOLS = { USD: "$", EUR: "€", GBP: "£", INR: "₹", JPY: "¥", AUD: "A$", CAD: "C$" };
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

const state = {
  meta: null, workspaces: [], ws: null, period: null, report: null, tab: "overview",
  pnlMode: "prior", fluxFilter: "open", acctQuery: "", mapFilter: "review", expanded: new Set(),
  builderFilters: [],
};

/* ------------------------------------------------------------------ utils */
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const cur = () => (state.report ? state.report.workspace.currency : "USD");
const sym = () => SYMBOLS[cur()] ?? "";

function money(v, { compact = false, signed = false } = {}) {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  const a = Math.abs(v);
  let body;
  if (compact && a >= 1e9) body = (a / 1e9).toFixed(2) + "B";
  else if (compact && a >= 1e6) body = (a / 1e6).toFixed(2) + "M";
  else if (compact && a >= 1e4) body = (a / 1e3).toFixed(1).replace(/\.0$/, "") + "K";
  else body = a.toLocaleString("en-US", { maximumFractionDigits: 0 });
  const sign = v < 0 ? "−" : signed && v > 0 ? "+" : "";
  return sign + sym() + body;
}
const pct = (v, signed = false) => (v === null || v === undefined ? "n/m" : (signed && v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v * 100).toFixed(1) + "%");
const bps = (v) => (v === null || v === undefined ? "–" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(Math.round(v * 10000)) + " bps");
function fmtVal(v, f, opts = {}) {
  if (f === "pct") return opts.delta ? bps(v) : pct(v);
  if (f === "ratio") return v === null || v === undefined ? "–" : (opts.delta && v > 0 ? "+" : "") + v.toFixed(2);
  if (f === "days") return v === null || v === undefined ? "–" : (opts.delta && v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(opts.delta ? 1 : 0) + (opts.compact ? "d" : " days");
  if (f === "count") return v === null || v === undefined ? "–" : (opts.delta && v > 0 ? "+" : "") + Math.round(v).toLocaleString("en-US");
  if (f === "number") return v === null || v === undefined ? "–" : (opts.delta && v > 0 ? "+" : "") + v.toLocaleString("en-US", { maximumFractionDigits: 2 });
  return money(v, { compact: opts.compact, signed: opts.delta });
}
function tone(v, polarity) {
  if (v === null || v === undefined || !polarity || Math.abs(v) < 0.005) return "";
  return (v > 0) === (polarity > 0) ? "good" : "bad";
}
const arrow = (v) => (v > 0 ? "▲" : v < 0 ? "▼" : "");
const periodLabel = (p) => { const [y, m, d] = p.split("-"); return d ? `${+d} ${MONTHS[+m - 1]} ${y}` : `${MONTHS[+m - 1]} ${y}`; };
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

async function api(path, opts = {}) {
  const init = { ...opts, headers: { ...(opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {}), ...(opts.headers || {}) } };
  if (init.body && !(init.body instanceof FormData) && typeof init.body !== "string") init.body = JSON.stringify(init.body);
  const res = await fetch(path, init);
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = typeof data.detail === "string" ? data.detail : Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join("; ") : `Request failed (${res.status})`;
    throw new Error(msg);
  }
  return data;
}

/* ------------------------------------------------------------------ toasts & tooltip */
function toast(msg, sub = "", kind = "") {
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.innerHTML = esc(msg) + (sub ? `<small>${esc(sub)}</small>` : "");
  $("#toasts").appendChild(el);
  setTimeout(() => { el.classList.add("out"); el.addEventListener("animationend", () => el.remove()); }, kind === "err" ? 6000 : 3800);
}
const tip = $("#tooltip");
function showTip(html, x, y) {
  tip.innerHTML = html; tip.hidden = false;
  const r = tip.getBoundingClientRect();
  let left = x + 14, top = y + 14;
  if (left + r.width > innerWidth - 8) left = x - r.width - 14;
  if (top + r.height > innerHeight - 8) top = y - r.height - 14;
  tip.style.left = left + "px"; tip.style.top = top + "px";
}
const hideTip = () => { tip.hidden = true; };

/* ------------------------------------------------------------------ charts */
const NS = "http://www.w3.org/2000/svg";
function niceTicks(min, max, n = 4) {
  if (min === max) { max = min + 1; }
  const span = max - min, step0 = span / n, mag = 10 ** Math.floor(Math.log10(step0));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n) ?? 10 * mag;
  const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step;
  const out = []; for (let v = lo; v <= hi + step / 2; v += step) out.push(+v.toFixed(10));
  return out;
}

function spark(values, { w = 96, h = 26, color = "var(--muted)" } = {}) {
  const v = values.map((x) => (x === null || x === undefined ? null : x));
  const pts = v.filter((x) => x !== null);
  if (pts.length < 2) return "";
  const min = Math.min(...pts), max = Math.max(...pts), span = max - min || 1;
  const xs = (i) => 2 + (i * (w - 4)) / (v.length - 1);
  const ys = (x) => h - 3 - ((x - min) / span) * (h - 6);
  let d = "";
  v.forEach((x, i) => { if (x !== null) d += (d ? "L" : "M") + xs(i).toFixed(1) + " " + ys(x).toFixed(1); });
  const li = v.length - 1;
  return `<svg class="spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true"><path d="${d}" fill="none" stroke="${color}" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"/>${v[li] !== null ? `<circle cx="${xs(li)}" cy="${ys(v[li])}" r="2.5" fill="var(--ink)"/>` : ""}</svg>`;
}

function lineChart(el, { labels, series, format = "money", highlight = null }) {
  const fv = (v, o = {}) => fmtVal(v, format, o);
  const W = Math.max(320, Math.min(900, Math.round(el.clientWidth || 640))), H = W < 520 ? 200 : 250, m = { l: 58, r: 14, t: 12, b: 28 };
  const all = series.flatMap((s) => s.values).filter((v) => v !== null && v !== undefined);
  if (!all.length) { el.innerHTML = '<p class="muted">Not enough history yet.</p>'; return; }
  const ticks = niceTicks(Math.min(0, ...all), Math.max(...all));
  const y0 = ticks[0], y1 = ticks[ticks.length - 1];
  const x = (i) => m.l + (labels.length === 1 ? (W - m.l - m.r) / 2 : (i * (W - m.l - m.r)) / (labels.length - 1));
  const y = (v) => m.t + (1 - (v - y0) / (y1 - y0)) * (H - m.t - m.b);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Trend chart of ${series.map((s) => s.label).join(", ")}"><g class="grid">`;
  ticks.forEach((t) => { svg += `<line x1="${m.l}" x2="${W - m.r}" y1="${y(t)}" y2="${y(t)}" class="${t === 0 ? "base" : ""}"/><text x="${m.l - 8}" y="${y(t) + 4}" text-anchor="end">${fv(t, { compact: true })}</text>`; });
  svg += "</g>";
  if (highlight !== null && highlight !== undefined) svg += `<line x1="${x(highlight)}" x2="${x(highlight)}" y1="${m.t}" y2="${H - m.b}" stroke="var(--accent)" stroke-width="1.5"/>`;
  const every = Math.ceil(labels.length / (W < 520 ? 5 : 7));
  labels.forEach((l, i) => { if (i % every === 0 || i === labels.length - 1) svg += `<text x="${x(i)}" y="${H - 8}" text-anchor="middle">${esc(l)}</text>`; });
  series.forEach((s) => {
    let d = ""; s.values.forEach((v, i) => { if (v !== null && v !== undefined) d += (d ? "L" : "M") + x(i).toFixed(1) + " " + y(v).toFixed(1); });
    svg += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
    const li = s.values.length - 1;
    if (s.values[li] !== null) svg += `<circle cx="${x(li)}" cy="${y(s.values[li])}" r="4" fill="${s.color}" stroke="var(--surface)" stroke-width="2"/>`;
  });
  svg += `<line class="xh" x1="0" x2="0" y1="${m.t}" y2="${H - m.b}" stroke="var(--axis)" stroke-dasharray="3 3" visibility="hidden"/><g class="dots"></g>`;
  svg += `<rect class="hit" x="${m.l - 10}" y="0" width="${W - m.l - m.r + 20}" height="${H}" fill="transparent"/></svg>`;
  const legend = series.length > 1 ? `<div class="legend">${series.map((s) => `<span><i style="background:${s.color}"></i>${esc(s.label)}</span>`).join("")}</div>` : "";
  el.innerHTML = legend + `<div class="chart">${svg}</div>`;
  const svgEl = $("svg", el), xh = $(".xh", el), dots = $(".dots", el);
  $(".hit", el).addEventListener("mousemove", (e) => {
    const r = svgEl.getBoundingClientRect();
    const px = ((e.clientX - r.left) / r.width) * W;
    const i = Math.max(0, Math.min(labels.length - 1, Math.round(((px - m.l) / (W - m.l - m.r)) * (labels.length - 1))));
    xh.setAttribute("x1", x(i)); xh.setAttribute("x2", x(i)); xh.setAttribute("visibility", "visible");
    dots.innerHTML = series.map((s) => (s.values[i] === null ? "" : `<circle cx="${x(i)}" cy="${y(s.values[i])}" r="4.5" fill="${s.color}" stroke="var(--surface)" stroke-width="2"/>`)).join("");
    showTip(`<b>${esc(labels[i])}</b>` + series.map((s) => `<div class="tt-row"><span><span class="sw" style="background:${s.color}"></span>${esc(s.label)}</span><b>${fv(s.values[i])}</b></div>`).join(""), e.clientX, e.clientY);
  });
  $(".hit", el).addEventListener("mouseleave", () => { xh.setAttribute("visibility", "hidden"); dots.innerHTML = ""; hideTip(); });
}

function waterfall(el, steps) {
  if (!steps.length) { el.innerHTML = '<p class="muted">Needs a prior month to build the bridge.</p>'; return; }
  const W = 640, H = 270, m = { l: 58, r: 10, t: 22, b: 46 };
  let run = 0; const bars = steps.map((s) => {
    if (s.kind === "start") { run = s.value; return { ...s, a: 0, b: s.value }; }
    if (s.kind === "end") return { ...s, a: 0, b: s.value };
    const a = run; run += s.value; return { ...s, a, b: run };
  });
  const vals = bars.flatMap((b) => [b.a, b.b]);
  const ticks = niceTicks(Math.min(0, ...vals), Math.max(0, ...vals));
  const y0 = ticks[0], y1 = ticks[ticks.length - 1];
  const y = (v) => m.t + (1 - (v - y0) / (y1 - y0)) * (H - m.t - m.b);
  const bw = (W - m.l - m.r) / bars.length, gap = Math.min(14, bw * 0.28);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="EBITDA bridge from prior month to this month"><g class="grid">`;
  ticks.forEach((t) => { svg += `<line x1="${m.l}" x2="${W - m.r}" y1="${y(t)}" y2="${y(t)}" class="${t === 0 ? "base" : ""}"/><text x="${m.l - 8}" y="${y(t) + 4}" text-anchor="end">${money(t, { compact: true })}</text>`; });
  svg += "</g>";
  bars.forEach((b, i) => {
    const x0 = m.l + i * bw + gap / 2, w = bw - gap;
    const top = y(Math.max(b.a, b.b)), h = Math.max(2, Math.abs(y(b.a) - y(b.b)));
    const fill = b.kind === "delta" ? (b.value >= 0 ? "var(--pos)" : "var(--neg)") : "var(--total)";
    svg += `<rect class="wf" data-i="${i}" x="${x0}" y="${top}" width="${w}" height="${h}" rx="3" fill="${fill}"/>`;
    if (i < bars.length - 1) svg += `<line x1="${x0 + w}" x2="${x0 + bw}" y1="${y(b.b)}" y2="${y(b.b)}" stroke="var(--axis)" stroke-dasharray="2 2"/>`;
    const lv = b.kind === "delta" ? money(b.value, { compact: true, signed: true }) : money(b.value, { compact: true });
    const ly = b.value >= 0 || b.kind !== "delta" ? top - 6 : top + h + 13;
    svg += `<text class="lbl" x="${x0 + w / 2}" y="${ly}" text-anchor="middle">${lv}</text>`;
    const words = (b.short || b.label).split(" "); const l1 = [], l2 = [];
    words.forEach((wd) => (!l1.length || ((l1.join(" ") + " " + wd).length <= 11 && !l2.length) ? l1.push(wd) : l2.push(wd)));
    svg += `<text x="${x0 + w / 2}" y="${H - m.b + 16}" text-anchor="middle">${esc(l1.join(" "))}${l2.length ? `<tspan x="${x0 + w / 2}" dy="13">${esc(l2.join(" "))}</tspan>` : ""}</text>`;
  });
  svg += "</svg>";
  el.innerHTML = `<div class="legend"><span><i class="sq" style="background:var(--total)"></i>EBITDA</span><span><i class="sq" style="background:var(--pos)"></i>Improves EBITDA</span><span><i class="sq" style="background:var(--neg)"></i>Reduces EBITDA</span></div><div class="chart">${svg}</div>`;
  $$(".wf", el).forEach((r) => {
    r.addEventListener("mousemove", (e) => {
      const b = bars[+r.dataset.i];
      showTip(`<b>${esc(b.label)}</b><div>${b.kind === "delta" ? (b.value >= 0 ? "Adds " : "Removes ") + money(Math.abs(b.value)) : money(b.value)}</div>`, e.clientX, e.clientY);
    });
    r.addEventListener("mouseleave", hideTip);
  });
}

function ring(score, size = 92) {
  const r = (size - 10) / 2, c = 2 * Math.PI * r, off = c * (1 - score / 100);
  return `<svg class="ring" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" role="img" aria-label="Close confidence ${score} out of 100">
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--sunken)" stroke-width="8"/>
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--ink)" stroke-width="8" stroke-linecap="round"
      stroke-dasharray="${c}" stroke-dashoffset="${off}" transform="rotate(-90 ${size / 2} ${size / 2})"/>
    <text x="50%" y="50%" text-anchor="middle" dominant-baseline="central" style="font-size:24px;font-weight:680;fill:var(--ink)">${score}</text></svg>`;
}

/* ------------------------------------------------------------------ navigation */
const TAB_SETS = {
  ledger: [["overview", "Overview"], ["pnl", "P&L"], ["flux", "Variances"], ["anomalies", "Anomalies"], ["accounts", "Accounts"],
    ["myreport", "My report"], ["controls", "Close & controls"], ["enhance", "Enhance"], ["history", "History"]],
  ar: [["overview", "Overview"], ["aging", "Aging"], ["parties", "Customers"], ["items", "Open items"], ["controls", "Close & controls"], ["history", "History"]],
  ap: [["overview", "Overview"], ["aging", "Aging"], ["parties", "Vendors"], ["items", "Open items"], ["controls", "Close & controls"], ["history", "History"]],
  bank_rec: [["overview", "Reconciliation"], ["recitems", "Reconciling items"], ["matches", "Matches"], ["controls", "Checks & sign-off"], ["history", "History"]],
  custom: [["overview", "Dashboard"], ["setup", "Columns & brief"], ["data", "Data"], ["controls", "Checks"], ["history", "History"]],
  collections: [["overview", "Leaderboard"], ["wow", "Week on week"], ["setup", "Columns & rules"], ["history", "Daily uploads"]],
};
const kindOf = () => (state.report && state.report.kind) || (state.ws && state.ws.kind) || "ledger";
const KIND_LABEL = { ledger: "Month-end close", ar: "Receivables", ap: "Payables", custom: "Report builder", bank_rec: "Bank reconciliation", collections: "Collections contest" };

function setHash() {
  if (state.view === "home") { history.replaceState(null, "", "#/home"); return; }
  if (!state.ws) { history.replaceState(null, "", "#"); return; }
  history.replaceState(null, "", `#/ws/${state.ws.id}/${state.period || ""}/${state.tab}`);
}
function parseHash() {
  const m = location.hash.match(/^#\/ws\/([^/]+)\/([^/]*)\/?([a-z]*)/);
  return m ? { ws: m[1], period: m[2] || null, tab: m[3] || "overview" } : null;
}

function showView(name) {
  state.view = name;
  ["home", "welcome", "empty", "report"].forEach((v) => { $("#view-" + v).hidden = v !== name; });
  $("#nav-home").setAttribute("aria-current", name === "home");
  if (name !== "report") closeChat();
}

async function loadWorkspaces() {
  state.workspaces = await api("/api/workspaces");
  renderSidebar();
}

function renderSidebar() {
  $("#ws-list").innerHTML = state.workspaces.map((w) => `
    <button class="ws-item" data-id="${w.id}" aria-current="${state.ws && state.ws.id === w.id}">
      <b>${esc(w.name)}</b><small>${w.kind ? `<span class="kind-dot k-${w.kind}"></span>${KIND_LABEL[w.kind]} · ` : ""}${w.n_periods ? `${w.n_periods} month${w.n_periods > 1 ? "s" : ""} · ${periodLabel(w.latest_period)}` : "No data yet"}</small>
    </button>`).join("") || '<p class="muted" style="padding:0 10px;font-size:12.5px">No workspaces yet.</p>';
  $$("#ws-list .ws-item").forEach((b) => b.addEventListener("click", () => openWorkspace(b.dataset.id)));
}

async function openWorkspace(id, period = null, tab = null) {
  try { state.ws = await api(`/api/workspaces/${id}`); } catch { state.ws = null; showView("welcome"); setHash(); return; }
  state.expanded.clear();
  state.builderFilters = [];
  renderSidebar();
  $$('[data-bind="ws-name"]').forEach((e) => (e.textContent = state.ws.name));
  if (!state.ws.n_periods) { state.report = null; showView("empty"); setHash(); return; }
  if (tab) state.tab = tab;
  await loadReport(period || state.ws.latest_period);
}

async function loadReport(period, { quiet = false } = {}) {
  if (!quiet) { showView("report"); $("#panel").innerHTML = skeleton(); }
  try {
    const qs = new URLSearchParams({ period });
    if (state.builderFilters.length) qs.set("filters", JSON.stringify(state.builderFilters));
    state.report = await api(`/api/workspaces/${state.ws.id}/report?${qs}`);
    state.builderFilters = state.report.active_filters || [];
  } catch (e) {
    if (period !== state.ws.latest_period) return loadReport(state.ws.latest_period, { quiet });
    toast("Could not build report", e.message, "err"); return;
  }
  if (state.period !== state.report.period || $("#chat-log").dataset.ws !== state.ws.id) { $("#chat-log").innerHTML = ""; $("#chat-log").dataset.ws = state.ws.id; if (!$("#chat").hidden) chatWelcome(); }
  state.period = state.report.period;
  if (!TAB_SETS[kindOf()].some(([t]) => t === state.tab)) state.tab = "overview";
  renderTabs();
  renderChrome();
  if (!quiet) renderTab();
  setHash();
}

function skeleton() {
  return `<div class="kpis">${'<div class="kpi"><div class="skel" style="height:14px;width:60%"></div><div class="skel" style="height:28px;margin-top:10px"></div></div>'.repeat(6)}</div><div class="skel" style="height:260px"></div>`;
}

function renderChrome() {
  const r = state.report;
  const sel = $("#period-select");
  sel.innerHTML = r.periods.slice().reverse().map((p) => `<option value="${p}" ${p === r.period ? "selected" : ""}>${periodLabel(p)}</option>`).join("");
  const i = r.periods.indexOf(r.period);
  $("#prev-period").disabled = i <= 0;
  $("#next-period").disabled = i >= r.periods.length - 1;
  const setCount = (id, total, open) => { const el = $(id); if (!el) return; el.textContent = total ? (open || "✓") : ""; el.className = "count" + (open ? " alert" : ""); };
  if (r.kind === "custom" || r.kind === "collections") {
    // nothing to count
  } else if (r.kind === "bank_rec") {
    const all = (r.unmatched_bank || []).concat(r.unmatched_gl || []);
    setCount("#cnt-rec", all.length, all.filter((x) => !(x.review && x.review.text)).length);
  } else if (r.kind === "ar" || r.kind === "ap") {
    const hr = r.counterparties.filter((p) => p.risk_level === "high");
    setCount("#cnt-parties", hr.length, hr.filter((p) => !p.note.text).length);
    setCount("#cnt-items", r.duplicates.length, r.duplicates.length);
  } else {
    setCount("#cnt-flux", r.flux.total, r.flux.total - r.flux.explained);
    setCount("#cnt-anom", r.anomalies.length, r.anomalies.filter((a) => !a.note.text).length);
  }
  const ulabel = $("#upload-label"); if (ulabel) ulabel.textContent = r.kind === "collections" ? "Upload day" : r.kind === "bank_rec" ? "Upload files" : "Upload month";
  $("#exp-xlsx").href = `/api/workspaces/${state.ws.id}/export.xlsx?period=${r.period}${filterQS()}`;
  $("#exp-html").href = `/api/workspaces/${state.ws.id}/export.html?period=${r.period}${filterQS()}`;
}

function filterQS() {
  return kindOf() === "custom" && state.builderFilters.length
    ? "&filters=" + encodeURIComponent(JSON.stringify(state.builderFilters)) : "";
}

function renderTabs() {
  const counts = { flux: "cnt-flux", anomalies: "cnt-anom", parties: "cnt-parties", items: "cnt-items", recitems: "cnt-rec" };
  const kind = kindOf();
  const html = TAB_SETS[kind].map(([t, l]) => `<button role="tab" data-tab="${t}" aria-selected="${t === state.tab}">${esc(l)}${counts[t] ? ` <span class="count" id="${counts[t]}"></span>` : ""}</button>`).join("") + '<span class="tab-ink" id="tab-ink" aria-hidden="true"></span>';
  const nav = $("#tabs");
  if (nav.dataset.kind !== kind) { nav.innerHTML = html; nav.dataset.kind = kind; $$("#tabs [role=tab]").forEach((b) => b.addEventListener("click", () => selectTab(b.dataset.tab))); }
}

function selectTab(tab) {
  state.tab = tab;
  renderTab();
  setHash();
}
function moveInk() {
  const b = $(`#tabs [data-tab="${state.tab}"]`), ink = $("#tab-ink");
  if (!b) return;
  ink.style.width = b.offsetWidth + "px";
  ink.style.transform = `translateX(${b.offsetLeft}px)`;
}

function renderTab() {
  if (!state.report) return;
  const sub = state.report.kind === "ar" || state.report.kind === "ap";
  const fns = state.report.kind === "bank_rec"
    ? { overview: renderRecOverview, recitems: renderRecItems, matches: renderRecMatches, controls: renderControls, history: renderHistory }
    : state.report.kind === "custom"
    ? { overview: renderBuilderDash, setup: renderBuilderSetup, data: renderBuilderData, controls: renderControls, history: renderHistory }
    : state.report.kind === "collections"
    ? { overview: renderContest, wow: renderContestWow, setup: renderContestSetup, history: renderHistory }
    : sub
    ? { overview: renderSubOverview, aging: renderAging, parties: renderParties, items: renderItems, controls: renderSubControls, history: renderHistory }
    : { overview: renderOverview, pnl: renderPnl, flux: renderFlux, anomalies: renderAnomalies, accounts: renderAccounts, myreport: renderMyReport, controls: renderControls, enhance: renderEnhance, history: renderHistory };
  const fn = fns[state.tab] || fns.overview;
  $$("#tabs [role=tab]").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === state.tab));
  const panel = $("#panel");
  panel.style.animation = "none"; void panel.offsetWidth; panel.style.animation = "";
  fn(panel);
  requestAnimationFrame(moveInk);
}

/* ------------------------------------------------------------------ overview */
function renderOverview(el) {
  const r = state.report, c = r.comparatives;
  const kpis = r.kpis.map((k) => {
    const d = k.delta;
    const t = tone(k.delta, k.polarity);
    const dtxt = k.delta === null ? "" : k.format === "pct" ? bps(k.delta) : k.delta_pct === null ? money(k.delta, { compact: true, signed: true }) : pct(k.delta_pct, true);
    const bud = k.budget !== null && k.budget !== undefined ? `<div class="delta-ctx">${k.format === "pct" ? bps(k.vs_budget) : k.vs_budget_pct === null ? money(k.vs_budget, { compact: true, signed: true }) : pct(k.vs_budget_pct, true)} vs budget</div>` : `<div class="delta-ctx">${c.prior_label ? "vs " + esc(c.prior_label) : "&nbsp;"}</div>`;
    return `<div class="kpi" data-kpi="${k.key}">
      <div class="kpi-label">${esc(k.label)}</div>
      <div class="kpi-value">${fmtVal(k.value, k.format, { compact: true })}</div>
      <div class="kpi-foot"><div>${k.delta !== null ? `<span class="delta ${t}" title="vs ${esc(c.prior_label)}">${arrow(d)} ${dtxt}</span>` : '<span class="delta">first month</span>'}${bud}</div>${spark(k.spark)}</div>
    </div>`;
  }).join("");
  const custom = r.custom_kpis.length ? `<div class="kpis">${r.custom_kpis.map((k) => `
    <div class="kpi"><div class="kpi-label">${esc(k.name)} <span class="tag">custom</span></div>
    <div class="kpi-value">${k.error ? '<span class="err" style="font-size:13px">' + esc(k.error) + "</span>" : fmtVal(k.value, k.format, { compact: true })}</div>
    ${k.delta !== null && !k.error ? `<span class="delta ${tone(k.delta, k.polarity)}">${arrow(k.delta)} ${fmtVal(k.delta, k.format, { delta: true, compact: true })}</span>` : ""}</div>`).join("")}</div>` : "";
  const sc = r.score;
  const attention = r.flux.items.filter((a) => !a.note.text).slice(0, 5);
  const fc = r.forecast;
  el.innerHTML = `
    <p class="headline">${esc(r.narrative.headline)}</p>
    <div class="kpis">${kpis}</div>${custom}
    <div class="grid-2">
      <div class="stack">
        <div class="card"><h3>12-month trend</h3><p class="sub">Revenue, operating expenses and EBITDA by month</p><div id="ch-trend"></div></div>
        <div class="card"><h3>EBITDA bridge</h3><p class="sub">What moved EBITDA from ${esc(c.prior_label || "prior month")} to ${esc(r.period_label)}</p><div id="ch-bridge"></div></div>
      </div>
      <div class="stack">
        <div class="card">
          <div class="score-wrap">${ring(sc.value)}<div><div class="muted" style="font-size:12.5px">Close confidence</div><div class="score-grade">${esc(sc.grade)}</div><div class="muted" style="font-size:12.5px">Complete the items below to reach 90+</div></div></div>
          <div class="bars">${sc.components.map((x) => `<div class="bar-row"><span>${esc(x.label)}</span><span class="muted num">${Math.round(x.score * 100)}% · ${x.weight} pts</span><div class="track"><div class="fill" style="width:${x.score * 100}%"></div></div></div>`).join("")}</div>
        </div>
        <div class="card">
          <div class="card-head"><div><h3>Commentary</h3><p class="sub">Drafted from the numbers. Every line traces to a figure.</p></div><div style="display:flex;gap:6px"><button class="btn btn-sm" id="copy-nar">Copy</button><button class="btn btn-sm btn-primary" id="open-memo">Detailed memo</button></div></div>
          <ul class="narrative">${r.narrative.bullets.map((b) => `<li class="${b.tone}">${esc(b.text)}</li>`).join("")}</ul>
        </div>
        <div class="card"><h3>${esc(fc.period_label)} outlook</h3><p class="sub">${fc.lines.length ? `Linear trend over the last ${fc.basis_months} months, with the 3-month run rate for comparison` : esc(fc.note || "")}</p>
          ${fc.lines.map((l) => `<div class="fc-row"><span>${esc(l.label)}</span><span class="num"><b>${money(l.trend, { compact: true })}</b> <span class="muted">· run rate ${money(l.run_rate, { compact: true })}</span></span></div>`).join("")}
          ${fc.cash ? `<div class="fc-row"><span>Cash runway</span><span class="num"><b>${fc.cash.runway_months ? Math.round(fc.cash.runway_months) + " months" : "Cash generative"}</b> <span class="muted">· ${money(fc.cash.avg_monthly_change, { compact: true, signed: true })}/mo</span></span></div>` : ""}
        </div>
      </div>
    </div>
    ${attention.length ? `<div class="card" style="margin-top:16px"><div class="card-head"><div><h3>Needs your explanation</h3><p class="sub">Largest unexplained variances over ${money(r.flux.threshold_abs)} and ${pct(r.flux.threshold_pct)}</p></div><button class="btn btn-sm" data-goto="flux">Explain variances →</button></div>
      <div class="table-wrap" style="box-shadow:none"><table class="t"><thead><tr><th>Account</th><th>Actual</th><th>vs prior</th><th>vs budget</th><th>Trend</th></tr></thead><tbody>
      ${attention.map((a) => `<tr><td>${esc(a.name)} <span class="muted">${esc(a.code)}</span></td><td>${money(a.current)}</td><td class="${tone(a.var, a.polarity)}">${money(a.var, { signed: true })}</td><td class="${tone(a.bud_var, a.polarity)}">${money(a.bud_var, { signed: true })}</td><td>${spark(a.spark, { w: 80, h: 22 })}</td></tr>`).join("")}
      </tbody></table></div></div>` : ""}`;
  const t = r.trend;
  lineChart($("#ch-trend"), { labels: t.labels, series: [
    { label: "Revenue", values: t.series.revenue, color: "var(--s1)" },
    { label: "Operating expenses", values: t.series.opex, color: "var(--s2)" },
    { label: "EBITDA", values: t.series.ebitda, color: "var(--s3)" },
  ] });
  waterfall($("#ch-bridge"), r.bridge);
  $("#copy-nar").addEventListener("click", copyNarrative);
  $$("[data-goto]", el).forEach((b) => b.addEventListener("click", () => selectTab(b.dataset.goto)));
  $("#open-memo", el)?.addEventListener("click", openMemo);
}

async function copyNarrative() {
  try { await navigator.clipboard.writeText(state.report.narrative.markdown); toast("Commentary copied", "Paste into email, Slack or your board deck"); }
  catch { toast("Could not access clipboard", "", "err"); }
}

/* ------------------------------------------------------------------ P&L */
function acctChildren(key) {
  const accts = state.report.accounts.filter((a) => a.statement === "PL");
  if (key.startsWith("opex_")) return accts.filter((a) => a.category === "opex" && a.subcategory === key.slice(5));
  return accts.filter((a) => a.category === key);
}

function renderPnl(el) {
  const r = state.report, mode = state.pnlMode, hasB = r.comparatives.has_budget;
  const cols = {
    prior: ["Actual", r.comparatives.prior_label || "Prior", "Var", "Var %"],
    budget: ["Actual", "Budget", "Var", "Var %"],
    ytd: ["YTD actual", "YTD budget", "Var", "Same month LY"],
  }[mode];
  const pick = (row) => {
    if (mode === "prior") return [row.current, row.prior, row.var, row.var_pct];
    if (mode === "budget") return [row.current, row.budget, row.bud_var, row.bud_var_pct];
    return [row.ytd, row.ytd_budget, row.ytd_var, row.yoy];
  };
  let body = "";
  r.pnl.forEach((row) => {
    if (row.kind === "header") { body += `<tr class="header"><td colspan="5">${esc(row.label)}</td></tr>`; return; }
    const [a, b, v, vp] = pick(row);
    const kids = row.kind === "line" ? acctChildren(row.key) : [];
    const open = state.expanded.has(row.key);
    const btn = kids.length ? `<button class="exp-btn" data-key="${row.key}" aria-expanded="${open}" aria-label="Show accounts">›</button>` : '<span class="exp-btn"></span>';
    body += `<tr class="${row.kind} l${row.level}"><td>${row.kind === "line" ? btn : ""}${esc(row.label)}</td>
      <td>${fmtVal(a, row.format)}</td><td>${fmtVal(b, row.format)}</td>
      <td class="${tone(v, row.polarity)}">${fmtVal(v, row.format, { delta: true })}</td>
      <td class="${mode === "ytd" ? "" : tone(v, row.polarity)}">${mode === "ytd" ? fmtVal(vp, row.format) : row.format === "pct" ? "" : pct(vp, true)}</td></tr>`;
    if (open) kids.forEach((k) => {
      const vals = mode === "prior" ? [k.current, k.prior, k.var, k.var_pct] : mode === "budget" ? [k.current, k.budget, k.bud_var, k.bud_var_pct] : [null, null, null, k.yoy];
      body += `<tr class="acct"><td>${esc(k.code)} · ${esc(k.name)}${k.flux ? ' <span class="chip bad">flux</span>' : ""}</td><td>${money(vals[0])}</td><td>${money(vals[1])}</td>
        <td class="${tone(vals[2], k.polarity)}">${money(vals[2], { signed: true })}</td><td>${mode === "ytd" ? money(vals[3]) : pct(vals[3], true)}</td></tr>`;
    });
  });
  const depts = r.departments.length ? `<div class="card" style="margin-top:16px"><h3>Cost by department</h3><p class="sub">Cost of revenue and operating expenses</p>
    <div class="table-wrap" style="box-shadow:none"><table class="t"><thead><tr><th>Department</th><th>Actual</th><th>Prior</th><th>Var</th><th>Budget</th><th>vs budget</th></tr></thead><tbody>
    ${r.departments.map((d) => `<tr><td>${esc(d.department)}</td><td>${money(d.current)}</td><td>${money(d.prior)}</td><td class="${tone(d.var, -1)}">${money(d.var, { signed: true })}</td><td>${money(d.budget)}</td><td class="${tone(d.bud_var, -1)}">${money(d.bud_var, { signed: true })}</td></tr>`).join("")}
    </tbody></table></div></div>` : "";
  const bs = r.balance_sheet.length ? `<div class="card" style="margin-top:16px"><h3>Balance sheet summary</h3><p class="sub">Closing balances</p>
    <div class="table-wrap" style="box-shadow:none"><table class="t"><thead><tr><th></th><th>This month</th><th>Prior month</th><th>Change</th></tr></thead><tbody>
    ${r.balance_sheet.map((b) => `<tr class="${b.kind}"><td>${esc(b.label)}</td><td>${fmtVal(b.current, b.format)}</td><td>${fmtVal(b.prior, b.format)}</td><td class="${tone(b.var, b.polarity)}">${fmtVal(b.var, b.format, { delta: true })}</td></tr>`).join("")}
    </tbody></table></div></div>` : "";
  el.innerHTML = `<div class="toolbar"><div class="seg" role="group" aria-label="Compare against">
      <button data-mode="prior" aria-pressed="${mode === "prior"}">vs prior month</button>
      <button data-mode="budget" aria-pressed="${mode === "budget"}" ${hasB ? "" : 'disabled title="Upload a Budget column to enable"'}>vs budget</button>
      <button data-mode="ytd" aria-pressed="${mode === "ytd"}">Year to date</button></div>
      <span class="muted" style="font-size:12.5px">Click › to drill into accounts. Green = favourable.</span></div>
    <div class="table-wrap"><table class="t"><thead><tr><th>Income statement · ${esc(r.period_label)}</th>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${body}</tbody></table></div>${bs}${depts}`;
  $$("[data-mode]", el).forEach((b) => b.addEventListener("click", () => { state.pnlMode = b.dataset.mode; renderPnl(el); }));
  $$(".exp-btn[data-key]", el).forEach((b) => b.addEventListener("click", () => {
    const k = b.dataset.key; state.expanded.has(k) ? state.expanded.delete(k) : state.expanded.add(k); renderPnl(el);
  }));
}

/* ------------------------------------------------------------------ flux & anomalies */
function noteBox(a, placeholder) {
  return `<div class="note-box"><label class="muted" for="n-${esc(a.code)}" style="font-size:12.5px">Explanation</label>
    <textarea id="n-${esc(a.code)}" data-code="${esc(a.code)}" placeholder="${esc(placeholder)}">${esc(a.note.text || "")}</textarea>
    <div class="note-meta"><span class="st">${a.note.updated_at ? "Saved" : ""}</span><span>Autosaves</span></div></div>`;
}

function bindNotes(el) {
  $$("textarea[data-code]", el).forEach((ta) => {
    const meta = ta.parentElement.querySelector(".st");
    const save = debounce(async () => {
      try {
        await api(`/api/workspaces/${state.ws.id}/notes/${state.period}/${encodeURIComponent(ta.dataset.code)}`, { method: "PUT", body: { text: ta.value } });
        meta.textContent = "Saved ✓"; meta.className = "st saved";
        ta.closest(".item")?.classList.toggle("done", !!ta.value.trim());
        const before = state.report.score.value;
        await loadReport(state.period, { quiet: true });
        if (state.report.score.value !== before) toast(`Close confidence ${before} → ${state.report.score.value}`, state.report.score.grade);
      } catch (e) { meta.textContent = "Not saved: " + e.message; meta.className = "st err"; }
    }, 700);
    ta.addEventListener("input", () => { meta.textContent = "Saving…"; meta.className = "st"; save(); });
  });
}

function figs(a) {
  const r = state.report;
  return `<div class="figs"><span>Actual</span><span>${esc(r.comparatives.prior_label || "Prior")}</span><span>Change</span><span>${r.comparatives.has_budget ? "vs budget" : ""}</span>
    <b>${money(a.current)}</b><b>${money(a.prior)}</b><b class="${tone(a.var, a.polarity)}">${money(a.var, { signed: true })} <small>${pct(a.var_pct, true)}</small></b>
    <b class="${tone(a.bud_var, a.polarity)}">${r.comparatives.has_budget ? money(a.bud_var, { signed: true }) : ""}</b></div>`;
}

function renderFlux(el) {
  const r = state.report, f = r.flux;
  const list = f.items.filter((a) => (state.fluxFilter === "open" ? !a.note.text : state.fluxFilter === "done" ? !!a.note.text : true));
  el.innerHTML = `<div class="toolbar"><div><b>${f.explained} of ${f.total}</b> <span class="muted">material variances explained · threshold ${money(f.threshold_abs)} and ${pct(f.threshold_pct)}${f.auto_threshold ? " (auto: 0.5% of revenue)" : ""}</span></div>
    <div class="seg" role="group" aria-label="Filter"><button data-f="open" aria-pressed="${state.fluxFilter === "open"}">Needs explanation</button><button data-f="done" aria-pressed="${state.fluxFilter === "done"}">Explained</button><button data-f="all" aria-pressed="${state.fluxFilter === "all"}">All</button></div></div>
    <div class="items">${list.length ? list.map((a) => `
      <article class="item ${a.note.text ? "done" : ""}">
        <div><div class="item-title"><b>${esc(a.name)}</b><code>${esc(a.code)}</code></div>
          <div class="chips"><span class="chip">${esc(a.subcategory_label || a.category_label)}</span>${a.flux_reasons.map((x) => `<span class="chip warn">Over threshold ${esc(x)}</span>`).join("")}${a.anomaly ? '<span class="chip bad">Anomaly</span>' : ""}</div>
          ${figs(a)}<div style="margin-top:10px">${spark(a.spark, { w: 220, h: 36 })}</div></div>
        ${noteBox(a, "What drove this? e.g. Annual conference in Austin ($22K), budgeted for Q3, so this is timing.")}
      </article>`).join("") : `<div class="empty-state"><b>${f.total ? "All caught up" : "No material variances"}</b>${f.total ? "Every variance over the threshold has an explanation." : "Nothing moved beyond the materiality threshold this month."}</div>`}</div>`;
  $$("[data-f]", el).forEach((b) => b.addEventListener("click", () => { state.fluxFilter = b.dataset.f; renderFlux(el); }));
  bindNotes(el);
}

const ANOM_LABEL = { outlier: "Statistical outlier", new: "New account", dropped: "Possible missing entry", sign_flip: "Sign flip" };
function renderAnomalies(el) {
  const r = state.report;
  el.innerHTML = `<div class="toolbar"><div class="muted">Each P&amp;L account is compared against its own history (robust z-score, median ± MAD). Flagged items need review notes to lift the close score.</div></div>
  <div class="items">${r.anomalies.length ? r.anomalies.map((a) => `
    <article class="item ${a.note.text ? "done" : ""}">
      <div><div class="item-title"><b>${esc(a.name)}</b><code>${esc(a.code)}</code></div>
        <div class="chips"><span class="chip bad">${ANOM_LABEL[a.anomaly.type] || a.anomaly.type}</span>${a.anomaly.score !== null ? `<span class="chip">z = ${a.anomaly.score}</span>` : ""}</div>
        <p style="margin:0 0 10px">${esc(a.anomaly.message)}</p>${figs(a)}<div style="margin-top:10px">${spark(a.spark, { w: 220, h: 36 })}</div></div>
      ${noteBox(a, "Reviewed? Note the cause and any follow-up, e.g. Audit accrual missed, posting JE-1142 in December.")}
    </article>`).join("") : '<div class="empty-state"><b>No anomalies</b>Every account is within its normal range.</div>'}</div>`;
  bindNotes(el);
}

/* ------------------------------------------------------------------ accounts */
function renderAccounts(el) {
  const r = state.report, q = state.acctQuery.toLowerCase();
  const rows = r.accounts.filter((a) => !q || (a.code + " " + a.name + " " + a.category_label + " " + (a.subcategory_label || "")).toLowerCase().includes(q));
  el.innerHTML = `<div class="toolbar"><input class="search" id="acct-q" placeholder="Filter accounts…" value="${esc(state.acctQuery)}" aria-label="Filter accounts"><span class="muted">${rows.length} of ${r.accounts.length} accounts</span></div>
    <div class="table-wrap"><table class="t"><thead><tr><th>Account</th><th>Category</th><th>Actual</th><th>Prior</th><th>Change</th><th>Budget</th><th>12 months</th></tr></thead><tbody>
    ${rows.map((a) => `<tr><td>${esc(a.code)} · ${esc(a.name)} ${a.flux ? '<span class="chip warn">flux</span>' : ""}${a.anomaly ? ' <span class="chip bad">anomaly</span>' : ""}</td><td class="lft muted">${esc(a.subcategory_label || a.category_label)}</td>
      <td>${money(a.current)}</td><td>${money(a.prior)}</td><td class="${tone(a.var, a.polarity)}">${money(a.var, { signed: true })}</td><td>${money(a.budget)}</td><td>${spark(a.spark, { w: 90, h: 22 })}</td></tr>`).join("")}
    </tbody></table></div>`;
  const inp = $("#acct-q", el);
  inp.addEventListener("input", debounce(() => { state.acctQuery = inp.value; renderAccounts(el); const n = $("#acct-q", el); n.focus(); n.setSelectionRange(n.value.length, n.value.length); }, 150));
}

/* ------------------------------------------------------------------ controls */
function checklistCard(r) {
  if (!r.checklist.length) return "";
  return `<div class="card"><h3>Close checklist</h3><p class="sub">Items marked <span class="tag">auto</span> tick themselves when the data supports it</p><ul class="checklist">
        ${r.checklist.map((c) => `<li><label><input type="checkbox" data-key="${c.key}" ${c.done ? "checked" : ""} ${c.auto ? "disabled" : ""}><span class="${c.done ? "done-lbl" : ""}">${esc(c.label)}</span></label>${c.auto ? '<span class="tag">auto</span>' : ""}</li>`).join("")}
      </ul></div>`;
}

function renderControls(el) {
  const r = state.report, sc = r.score;
  el.innerHTML = `<div class="grid-2e">
    <div class="card"><h3>Data quality checks</h3><p class="sub">Run automatically on every upload</p><ul class="checks">
      ${r.checks.map((c) => `<li><span class="status ${c.status}">${{ pass: "✓ PASS", fail: "✕ FAIL", warn: "! WARN", info: "i INFO" }[c.status]}</span><div><b>${esc(c.label)}</b><div class="muted">${esc(c.detail)}</div>
        ${c.items.length ? `<details><summary>${c.items.length} item${c.items.length > 1 ? "s" : ""}</summary><ul>${c.items.slice(0, 50).map((i) => `<li>${esc(i)}</li>`).join("")}</ul></details>` : ""}</div></li>`).join("")}
    </ul></div>
    <div class="stack">
      <div class="card"><div class="score-wrap">${ring(sc.value, 76)}<div><div class="score-grade">${esc(sc.grade)}</div><div class="muted" style="font-size:12.5px">Close confidence for ${esc(r.period_label)}</div></div></div></div>
      ${checklistCard(r)}
    </div></div>`;
  $$(".checklist input:not(:disabled)", el).forEach((cb) => cb.addEventListener("change", async () => {
    try {
      await api(`/api/workspaces/${state.ws.id}/checklist/${state.period}/${cb.dataset.key}`, { method: "PUT", body: { done: cb.checked } });
      await loadReport(state.period, { quiet: true }); renderControls(el);
    } catch (e) { toast("Could not update checklist", e.message, "err"); }
  }));
}

/* ------------------------------------------------------------------ enhance */
const METRIC_NAMES = ["revenue", "cogs", "gross_profit", "gross_margin", "opex", "ebitda", "ebitda_margin", "net_income", "cash", "working_capital", "opex_payroll", "opex_marketing", "opex_software"];

async function renderEnhance(el) {
  const r = state.report, st = state.ws.settings;
  el.innerHTML = `<div class="stack">
    <div class="card"><h3>Custom KPIs</h3><p class="sub">Add metrics your team cares about. They are calculated every month, compared with last month and included in exports.</p>
      <form id="kpi-form" class="form-row">
        <label class="field"><span>Name</span><input name="name" required maxlength="80" placeholder="Rule of 40 proxy"></label>
        <label class="field"><span>Formula</span><input name="formula" class="mono" required maxlength="500" placeholder="(revenue - prior(revenue)) / prior(revenue)"></label>
        <label class="field"><span>Format</span><select name="format"><option value="pct">Percent</option><option value="money">Money</option><option value="ratio">Ratio</option><option value="number">Number</option></select></label>
        <button class="btn btn-primary">Add KPI</button>
      </form>
      <div class="metric-chips" aria-label="Insert metric">${METRIC_NAMES.map((n) => `<button type="button" data-ins="${n}">${n}</button>`).join("")}<button type="button" data-ins='acct("6100")'>acct("code")</button><button type="button" data-ins="prior(">prior(…)</button><button type="button" data-ins="budget(">budget(…)</button><button type="button" data-ins="yoy(">yoy(…)</button></div>
      <p class="err" id="kpi-err"></p>
      <ul class="kpi-list">${r.custom_kpis.map((k) => `<li><div><b>${esc(k.name)}</b><div><code>${esc(k.formula)}</code></div></div><span class="num">${k.error ? `<span class="err">${esc(k.error)}</span>` : fmtVal(k.value, k.format)}</span><button class="btn btn-sm btn-danger" data-del="${k.id}">Remove</button></li>`).join("") || '<li class="empty-li">No custom KPIs yet. Try <code>opex_payroll / revenue</code> or <code>(revenue - prior(revenue)) / prior(revenue)</code>.</li>'}</ul>
    </div>
    <div class="card"><div class="card-head"><div><h3>Account mapping</h3><p class="sub">How each account rolls into the report. Changes apply to every month and are remembered.</p></div>
      <div class="seg"><button data-mf="review" aria-pressed="${state.mapFilter === "review"}">Needs review</button><button data-mf="all" aria-pressed="${state.mapFilter === "all"}">All accounts</button></div></div>
      <div id="map-table"><div class="skel" style="height:120px"></div></div></div>
    <div class="card"><h3>Report settings</h3><p class="sub">Tune the report to how your team closes.</p>
      <form id="settings-form"><div class="settings-grid">
        <label class="field"><span>Company name on reports</span><input name="company_name" value="${esc(st.company_name)}"></label>
        <label class="field"><span>Currency</span><select name="currency">${Object.keys(SYMBOLS).map((c) => `<option ${c === st.currency ? "selected" : ""}>${c}</option>`).join("")}</select></label>
        <label class="field"><span>Sign convention</span><select name="sign_convention">${[["auto", "Detect automatically"], ["tb", "Debits +, credits −"], ["natural", "All positive (natural)"]].map(([v, l]) => `<option value="${v}" ${v === st.sign_convention ? "selected" : ""}>${l}</option>`).join("")}</select><span class="hint">Detected: ${esc(r.meta.sign_convention === "tb" ? "debit/credit" : "natural")}</span></label>
        <label class="field"><span>P&amp;L balances are</span><select name="pl_basis"><option value="monthly" ${st.pl_basis === "monthly" ? "selected" : ""}>Monthly activity</option><option value="ytd" ${st.pl_basis === "ytd" ? "selected" : ""}>Year-to-date (convert)</option></select></label>
        <label class="field"><span>Fiscal year starts</span><select name="fiscal_year_start">${MONTHS.map((m, i) => `<option value="${i + 1}" ${i + 1 === +st.fiscal_year_start ? "selected" : ""}>${m}</option>`).join("")}</select></label>
        <label class="field"><span>Materiality (amount)</span><input name="materiality_abs" type="number" min="0" step="100" value="${st.materiality_abs ?? ""}" placeholder="Auto: ${Math.round(r.flux.threshold_abs)}"></label>
        <label class="field"><span>Materiality (%)</span><input name="materiality_pct" type="number" min="0" max="100" step="1" value="${Math.round((st.materiality_pct ?? 0.1) * 100)}"></label>
        <label class="field"><span>Anomaly sensitivity</span><select name="anomaly_z">${[[2.5, "High"], [3.5, "Standard"], [5, "Low"]].map(([v, l]) => `<option value="${v}" ${+st.anomaly_z === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
      </div><div style="margin-top:14px"><button class="btn btn-primary">Save settings</button></div></form></div>
  </div>`;

  const fi = $('#kpi-form [name="formula"]', el);
  $$("[data-ins]", el).forEach((b) => b.addEventListener("click", () => {
    const s = fi.selectionStart ?? fi.value.length;
    fi.value = fi.value.slice(0, s) + b.dataset.ins + fi.value.slice(fi.selectionEnd ?? s); fi.focus();
  }));
  $("#kpi-form", el).addEventListener("submit", async (e) => {
    e.preventDefault(); const fd = new FormData(e.target);
    try {
      await api(`/api/workspaces/${state.ws.id}/kpis`, { method: "POST", body: { name: fd.get("name"), formula: fd.get("formula"), format: fd.get("format") } });
      toast("KPI added", fd.get("name")); await loadReport(state.period, { quiet: true }); renderEnhance(el);
    } catch (err) { $("#kpi-err", el).textContent = err.message; }
  });
  $$("[data-del]", el).forEach((b) => b.addEventListener("click", async () => {
    await api(`/api/workspaces/${state.ws.id}/kpis/${b.dataset.del}`, { method: "DELETE" });
    await loadReport(state.period, { quiet: true }); renderEnhance(el);
  }));
  $("#settings-form", el).addEventListener("submit", async (e) => {
    e.preventDefault(); const fd = new FormData(e.target);
    const settings = {
      company_name: fd.get("company_name"), currency: fd.get("currency"), sign_convention: fd.get("sign_convention"),
      pl_basis: fd.get("pl_basis"), fiscal_year_start: +fd.get("fiscal_year_start"),
      materiality_abs: fd.get("materiality_abs") ? +fd.get("materiality_abs") : null,
      materiality_pct: (+fd.get("materiality_pct") || 10) / 100, anomaly_z: +fd.get("anomaly_z"),
    };
    try {
      state.ws = await api(`/api/workspaces/${state.ws.id}`, { method: "PATCH", body: { settings } });
      toast("Settings saved", "Report recalculated"); await loadReport(state.period, { quiet: true }); renderEnhance(el);
    } catch (err) { toast("Could not save settings", err.message, "err"); }
  });
  $$("[data-mf]", el).forEach((b) => b.addEventListener("click", () => { state.mapFilter = b.dataset.mf; renderEnhance(el); }));
  renderMapping($("#map-table", el));
}

async function renderMapping(el) {
  const accts = await api(`/api/workspaces/${state.ws.id}/accounts`);
  const cats = state.meta.categories;
  const rows = state.mapFilter === "review" ? accts.filter((a) => a.confidence !== "high" && a.confidence !== "manual") : accts;
  if (!rows.length) { el.innerHTML = '<div class="empty-state"><b>All accounts mapped with high confidence</b>Switch to "All accounts" to review or change any mapping.</div>'; return; }
  el.innerHTML = `<div class="table-wrap" style="box-shadow:none;max-height:480px"><table class="t"><thead><tr><th>Account</th><th>Confidence</th><th>Category</th><th>Sub-category</th><th></th></tr></thead><tbody>
    ${rows.map((a) => `<tr data-code="${esc(a.code)}"><td>${esc(a.code)} · ${esc(a.name)}<div class="muted" style="font-size:11.5px">${esc(a.reason)}</div></td>
      <td><span class="conf ${a.confidence}">${a.confidence}</span></td>
      <td><select data-role="cat" aria-label="Category for ${esc(a.name)}">${cats.map((c) => `<option value="${c.key}" ${c.key === a.category ? "selected" : ""}>${esc(c.label)}</option>`).join("")}</select></td>
      <td><select data-role="sub" aria-label="Sub-category" ${a.category === "opex" ? "" : "disabled"}><option value="">—</option>${state.meta.opex_subcategories.map((s) => `<option value="${s.key}" ${s.key === a.subcategory ? "selected" : ""}>${esc(s.label)}</option>`).join("")}</select></td>
      <td>${a.confidence === "manual" ? '<button class="btn btn-sm" data-reset>Reset</button>' : ""}</td></tr>`).join("")}
  </tbody></table></div>`;
  $$("tr[data-code]", el).forEach((tr) => {
    const code = tr.dataset.code, cat = $('[data-role="cat"]', tr), sub = $('[data-role="sub"]', tr);
    const save = async (category, subcategory) => {
      try {
        await api(`/api/workspaces/${state.ws.id}/mapping/${encodeURIComponent(code)}`, { method: "PUT", body: { category, subcategory: subcategory || null } });
        toast(category ? "Mapping saved" : "Mapping reset", `${code} → ${category ? cat.selectedOptions[0].text : "automatic"}`);
        await loadReport(state.period, { quiet: true }); renderMapping(el);
      } catch (e) { toast("Could not save mapping", e.message, "err"); }
    };
    cat.addEventListener("change", () => save(cat.value, cat.value === "opex" ? sub.value || "general" : null));
    sub.addEventListener("change", () => save(cat.value, sub.value));
    $("[data-reset]", tr)?.addEventListener("click", () => save(null));
  });
}

/* ------------------------------------------------------------------ history */
async function renderHistory(el) {
  el.innerHTML = '<div class="skel" style="height:200px"></div>';
  const [periods, audit] = await Promise.all([api(`/api/workspaces/${state.ws.id}/periods`), api(`/api/workspaces/${state.ws.id}/audit`)]);
  el.innerHTML = `<div class="grid-2">
    <div class="card"><h3>Loaded months</h3><p class="sub">Re-upload a month to replace it. The latest upload always wins.</p>
      <div class="table-wrap" style="box-shadow:none"><table class="t"><thead><tr><th>Period</th><th>Source file</th><th>Rows</th><th>Loaded</th><th></th></tr></thead><tbody>
      ${periods.slice().reverse().map((p) => `<tr><td><a href="#" data-open="${p.period}">${periodLabel(p.period)}</a>${p.warnings.length ? ` <span class="chip warn" title="${esc(p.warnings.join("\n"))}">${p.warnings.length} note${p.warnings.length > 1 ? "s" : ""}</span>` : ""}</td><td class="lft muted">${esc(p.filename)}</td><td>${p.row_count}</td><td class="muted">${new Date(p.uploaded_at).toLocaleString()}</td><td><button class="btn btn-sm btn-danger" data-delp="${p.period}">Delete</button></td></tr>`).join("")}
      </tbody></table></div>
      <div style="margin-top:16px;display:flex;gap:8px"><button class="btn btn-danger btn-sm" id="del-ws">Delete workspace</button></div></div>
    <div class="card"><h3>Audit trail</h3><p class="sub">Every upload, mapping change and sign-off</p>
      <ul class="checks">${audit.map((a) => `<li style="grid-template-columns:130px 1fr"><span class="muted num" style="font-size:12px">${new Date(a.ts).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}</span><div><b style="font-weight:560">${esc(a.action)}</b> <span class="muted">${esc(a.detail || "")}</span></div></li>`).join("")}</ul></div></div>`;
  $$("[data-open]", el).forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); state.tab = "overview"; loadReport(a.dataset.open); }));
  $$("[data-delp]", el).forEach((b) => b.addEventListener("click", async () => {
    if (!confirm(`Delete ${periodLabel(b.dataset.delp)}? Notes for that month are kept.`)) return;
    await api(`/api/workspaces/${state.ws.id}/periods/${b.dataset.delp}`, { method: "DELETE" });
    toast("Month deleted"); await loadWorkspaces(); await openWorkspace(state.ws.id, null, "history");
  }));
  $("#del-ws", el).addEventListener("click", async () => {
    if (!confirm(`Delete workspace "${state.ws.name}" and all its data? This cannot be undone.`)) return;
    await api(`/api/workspaces/${state.ws.id}`, { method: "DELETE" });
    toast("Workspace deleted"); state.ws = null; state.report = null; await loadWorkspaces(); showView("welcome"); setHash();
  });
}


/* ------------------------------------------------------------------ horizontal bar chart (chat, aging, forecast) */
function barChart(el, { labels, series, format = "money", diverging = false, title = "" }) {
  const vals = series[0].values.map((v) => v ?? 0);
  const n = labels.length;
  if (!n) { el.innerHTML = ""; return; }
  const W = Math.max(300, Math.min(760, Math.round(el.clientWidth || 560))), rowH = 26;
  const lo = Math.min(0, ...vals), hi = Math.max(0, ...vals), span = hi - lo || 1;
  const m = { l: Math.min(150, Math.round(W * 0.34)), r: hi > 0 ? 64 : 8, t: 6, b: 6 }, H = m.t + m.b + n * rowH;
  const padNeg = lo < 0 ? 58 : 0;
  const x = (v) => m.l + padNeg + ((v - lo) / span) * (W - m.l - padNeg - m.r);
  const maxCh = Math.floor((m.l - 12) / 6.4);
  const trunc = (t) => (t.length > maxCh ? t.slice(0, maxCh - 1) + "…" : t);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(title || series[0].label)}">`;
  svg += `<line x1="${x(0)}" x2="${x(0)}" y1="${m.t - 2}" y2="${H - m.b + 2}" stroke="var(--axis)"/>`;
  vals.forEach((v, i) => {
    const y0 = m.t + i * rowH + 4, h = rowH - 8;
    const a = x(Math.min(0, v)), w = Math.max(2, Math.abs(x(v) - x(0)));
    const fill = diverging ? (v >= 0 ? "var(--div-pos)" : "var(--div-neg)") : "var(--s1)";
    svg += `<text x="${m.l - 10}" y="${y0 + h / 2 + 4}" text-anchor="end" class="bl">${esc(trunc(String(labels[i])))}</text>`;
    svg += `<rect class="hb" data-i="${i}" x="${a}" y="${y0}" width="${w}" height="${h}" rx="3" fill="${fill}"/>`;
    const lx = v >= 0 ? x(0) + w + 6 : x(0) + 6;
    svg += `<text x="${v >= 0 ? lx : x(v) - 6}" y="${y0 + h / 2 + 4}" text-anchor="${v >= 0 ? "start" : "end"}" class="lbl">${fmtVal(v, format, { compact: true, delta: diverging })}</text>`;
  });
  svg += "</svg>";
  el.innerHTML = `<div class="chart hchart">${svg}</div>`;
  $$(".hb", el).forEach((r) => {
    r.addEventListener("mousemove", (e) => { const i = +r.dataset.i; showTip(`<b>${esc(labels[i])}</b><div>${fmtVal(vals[i], format, { delta: diverging })}</div>`, e.clientX, e.clientY); });
    r.addEventListener("mouseleave", hideTip);
  });
}

function drawChartSpec(el, spec) {
  if (!spec) return;
  if (spec.type === "line") lineChart(el, spec);
  else barChart(el, spec);
}

/* ------------------------------------------------------------------ receivables / payables */
const BUCKET_TONE = { current: "var(--seq-1)", d1_30: "var(--seq-2)", d31_60: "var(--seq-3)", d61_90: "var(--seq-4)", d90p: "var(--seq-5)" };
const riskChip = (lvl, score) => `<span class="risk r-${lvl}">${{ high: "▲ High", medium: "● Medium", low: "○ Low" }[lvl]}${score !== undefined ? ` · ${score}` : ""}</span>`;

function agingBar(aging) {
  const tot = aging.reduce((a, b) => a + b.amount, 0) || 1;
  return `<div class="aging-bar" role="img" aria-label="Aging split">${aging.filter((a) => a.amount > 0).map((a) => `<span style="flex:${a.amount / tot};background:${BUCKET_TONE[a.key]}" title="${esc(a.label)}: ${money(a.amount)}"></span>`).join("")}</div>
    <div class="legend aging-legend">${aging.map((a) => `<span><i class="sq" style="background:${BUCKET_TONE[a.key]}"></i>${esc(a.label)} <b class="num">${money(a.amount, { compact: true })}</b> <span class="muted">${pct(a.share)}</span></span>`).join("")}</div>`;
}

function subKpis(r) {
  return `<div class="kpis">${r.kpis.map((k) => {
    const d = k.delta, dfmt = k.format === "pct" ? bps(d) : k.format === "money" && k.delta_pct !== null && k.delta_pct !== undefined ? pct(k.delta_pct, true) : fmtVal(d, k.format, { delta: true, compact: true });
    const t = tone(d, k.polarity);
    return `<div class="kpi"><div class="kpi-label">${esc(k.label)}</div><div class="kpi-value">${fmtVal(k.value, k.format, { compact: true })}</div>
      <div class="kpi-foot">${d === null || d === undefined ? '<span class="muted">–</span>' : `<span class="delta ${t}">${arrow(d)} ${dfmt}</span>`}${k.spark ? spark(k.spark) : ""}</div>
      <div class="delta-ctx">${r.comparatives.prior_label ? "vs " + esc(r.comparatives.prior_label) : "&nbsp;"}</div></div>`;
  }).join("")}</div>`;
}

function narrativeCard(r) {
  return `<div class="card"><div class="card-head"><div><h3>Commentary</h3><p class="sub">Drafted from the numbers. Every line traces to a figure.</p></div><div style="display:flex;gap:6px"><button class="btn btn-sm" id="copy-nar">Copy</button><button class="btn btn-sm btn-primary" id="open-memo">Detailed memo</button></div></div>
    <p class="headline">${esc(r.narrative.headline)}</p>
    <ul class="narrative">${r.narrative.bullets.map((b) => `<li class="${b.tone}">${esc(b.text)}</li>`).join("")}</ul></div>`;
}

function renderSubOverview(el) {
  const r = state.report, v = r.vocab, sc = r.score, tr = r.trend;
  const hr = r.counterparties.filter((p) => p.risk_level !== "low").slice(0, 5);
  el.innerHTML = `${subKpis(r)}
    <div class="grid-2">
      <div class="stack">
        <div class="card"><div class="card-head"><div><h3>Aging</h3><p class="sub">${esc(v.total)} as of ${esc(r.as_of)}</p></div><button class="btn btn-sm" data-goto="aging">Details</button></div>${agingBar(r.aging)}</div>
        <div class="card"><div class="card-head"><div><h3>${esc(v.total)} &amp; overdue</h3><p class="sub">Month-end balances</p></div></div><div id="sub-trend"></div></div>
        <div class="card"><div class="card-head"><div><h3>Expected ${esc(v.flow)}</h3><p class="sub">Next four weeks, based on ${esc(r.forecast.basis)}</p></div></div><div id="sub-fc"></div></div>
      </div>
      <div class="stack">
        <div class="card"><div class="score-wrap">${ring(sc.value)}<div><div class="score-grade">${esc(sc.grade)}</div><div class="muted" style="font-size:12.5px">Close confidence for ${esc(r.period_label)}</div>
          </div></div><div class="bars">${sc.components.map((c) => `<div class="bar-row"><span>${esc(c.label)}</span><span class="muted num">${Math.round(c.score * c.weight)}/${c.weight}</span><div class="track"><div class="fill" style="width:${Math.round(c.score * 100)}%"></div></div></div>`).join("")}</div></div>
        ${narrativeCard(r)}
        <div class="card"><div class="card-head"><div><h3>Needs attention</h3><p class="sub">${esc(v.parties)} with elevated risk</p></div><button class="btn btn-sm" data-goto="parties">All ${esc(v.parties.toLowerCase())}</button></div>
          <ul class="attn">${hr.map((p) => `<li><div><b>${esc(p.name)}</b><div class="muted">${money(p.overdue)} overdue · oldest ${p.max_days} days</div></div>${riskChip(p.risk_level, p.risk)}</li>`).join("") || '<li class="muted">No elevated-risk ' + esc(v.parties.toLowerCase()) + ".</li>"}
          ${r.duplicates.length ? `<li><div><b>${r.duplicates.length} possible duplicate ${v.doc.toLowerCase()}${r.duplicates.length > 1 ? "s" : ""}</b><div class="muted">${money(r.duplicates.reduce((a, d) => a + d.amount, 0))} at risk of double payment</div></div><button class="btn btn-sm" data-goto="items">Review</button></li>` : ""}</ul></div>
      </div>
    </div>`;
  lineChart($("#sub-trend", el), { labels: tr.labels, series: [{ label: v.total, values: tr.series.open, color: "var(--s1)" }, { label: "Overdue", values: tr.series.overdue, color: "var(--s2)" }] });
  barChart($("#sub-fc", el), { labels: [...r.forecast.weeks.map((w) => `${w.label} · ${w.start.slice(5)}`), "Later"], series: [{ label: "Amount", values: [...r.forecast.weeks.map((w) => w.amount), r.forecast.later] }], format: "money", title: "Expected " + v.flow });
  bindOverviewActions(el);
}

function bindOverviewActions(el) {
  $$("[data-goto]", el).forEach((b) => b.addEventListener("click", () => selectTab(b.dataset.goto)));
  $("#copy-nar", el)?.addEventListener("click", copyNarrative);
  $("#open-memo", el)?.addEventListener("click", openMemo);
}

function renderAging(el) {
  const r = state.report, v = r.vocab, al = r.allowance;
  el.innerHTML = `<div class="grid-2e">
    <div class="stack">
      <div class="card"><h3>Aging buckets</h3><p class="sub">Open balance by days past due</p>${agingBar(r.aging)}<div id="aging-bars" style="margin-top:14px"></div></div>
      <div class="card"><h3>${esc(v.days_long)}</h3><p class="sub">${esc(v.days)} on a 90-day count-back, by month-end</p><div id="days-trend"></div></div>
    </div>
    <div class="stack">
      ${r.kind === "ar" ? `<div class="card"><h3>Bad-debt allowance</h3><p class="sub">Standard aging matrix · ${pct(al.pct_of_ar)} of receivables</p>
        <div class="table-wrap" style="box-shadow:none"><table class="t"><thead><tr><th>Bucket</th><th>Balance</th><th>Rate</th><th>Reserve</th></tr></thead><tbody>
        ${al.rows.map((x) => `<tr><td>${esc(x.label)}</td><td>${money(x.balance)}</td><td>${pct(x.rate)}</td><td>${money(x.reserve)}</td></tr>`).join("")}
        <tr class="tot"><td>Total</td><td>${money(al.rows.reduce((a, b) => a + b.balance, 0))}</td><td></td><td>${money(al.total)}</td></tr></tbody></table></div></div>` : ""}
      <div class="card"><h3>Expected ${esc(v.flow)}</h3><p class="sub">Weekly, based on ${esc(r.forecast.basis)}</p>
        <div class="table-wrap" style="box-shadow:none"><table class="t"><thead><tr><th>Week</th><th>Starting</th><th>Amount</th></tr></thead><tbody>
        ${r.forecast.weeks.map((w) => `<tr><td>${esc(w.label)}</td><td class="muted">${esc(w.start)}</td><td>${money(w.amount)}</td></tr>`).join("")}<tr><td>Later</td><td></td><td>${money(r.forecast.later)}</td></tr></tbody></table></div></div>
    </div></div>`;
  barChart($("#aging-bars", el), { labels: r.aging.map((a) => a.label), series: [{ label: "Open", values: r.aging.map((a) => a.amount) }], title: "Aging" });
  lineChart($("#days-trend", el), { labels: r.trend.labels, series: [{ label: v.days, values: r.trend.series.days, color: "var(--s1)" }], format: "days" });
}

function renderParties(el) {
  const r = state.report, v = r.vocab, q = (state.partyQuery || "").toLowerCase();
  const rows = r.counterparties.filter((p) => !q || p.name.toLowerCase().includes(q));
  const cols = ["current", "d1_30", "d31_60", "d61_90", "d90p"];
  el.innerHTML = `<div class="toolbar"><input class="search" id="party-q" placeholder="Search ${esc(v.parties.toLowerCase())}…" value="${esc(state.partyQuery || "")}"><span class="muted">${rows.length} of ${r.counterparties.length}</span></div>
    <div class="table-wrap"><table class="t"><thead><tr><th>${esc(v.party)}</th><th>Risk</th><th>Open</th>${r.aging.map((a) => `<th>${esc(a.label)}</th>`).join("")}<th>Avg days late</th><th>Share</th></tr></thead><tbody>
    ${rows.map((p) => `<tr class="${p.risk_level === "high" ? "flag" : ""}"><td class="lft"><b>${esc(p.name)}</b><div class="muted" style="font-size:11.5px">${p.items} open · oldest ${p.max_days} days</div></td><td>${riskChip(p.risk_level, p.risk)}</td><td>${money(p.open)}</td>
      ${cols.map((c) => `<td class="${p.buckets[c] ? "" : "muted"}">${p.buckets[c] ? money(p.buckets[c], { compact: true }) : "–"}</td>`).join("")}
      <td>${p.avg_days_late === null || p.avg_days_late === undefined ? "–" : p.avg_days_late.toFixed(1)}</td><td>${pct(p.share)}</td></tr>
      ${p.risk_level !== "low" ? `<tr class="note-row"><td colspan="${cols.length + 5}">${noteBox({ code: p.name, note: p.note }, p.risk_level === "high" ? "Action plan: e.g. call AP contact, hold shipments, escalate…" : "Optional note")}</td></tr>` : ""}`).join("")}
    </tbody></table></div>`;
  const inp = $("#party-q", el);
  inp.addEventListener("input", debounce(() => { state.partyQuery = inp.value; renderParties(el); const n = $("#party-q", el); n.focus(); n.setSelectionRange(n.value.length, n.value.length); }, 150));
  bindNotes(el);
}

function renderItems(el) {
  const r = state.report, v = r.vocab;
  el.innerHTML = `<div class="stack">
    ${r.duplicates.length || r.kind === "ap" ? `<div class="card"><h3>Possible duplicate ${esc(v.doc.toLowerCase())}s</h3><p class="sub">Same vendor with a matching document number, or same amount within a few days</p>
      ${r.duplicates.length ? `<div class="items" style="margin-top:12px">${r.duplicates.map((d) => `<article class="item ${d.note && d.note.text ? "done" : ""}"><div><div class="item-title"><b>${esc(d.counterparty)}</b><span class="num" style="margin-left:auto;font-weight:640">${money(d.amount)}</span></div><div class="chips"><span class="chip warn">! ${esc(d.reason)}</span></div><div class="muted" style="margin-top:8px;font-size:13px">${d.docs.map((x) => `<code>${esc(x)}</code>`).join(" and ")} · dated ${d.dates.map(esc).join(", ")}</div></div>${noteBox({ code: "dup:" + d.id, note: d.note || {} }, "Resolution: e.g. confirmed duplicate, voided B1144, vendor credit requested")}</article>`).join("")}</div>` : '<div class="empty-state"><b>No duplicates found</b>Every open bill has a unique number and amount.</div>'}</div>` : ""}
    <div class="card"><h3>Overdue ${esc(v.doc.toLowerCase())}s</h3><p class="sub">Past due as of ${esc(r.as_of)}, oldest first</p>
    <div class="table-wrap" style="box-shadow:none"><table class="t"><thead><tr><th>${esc(v.party)}</th><th>${esc(v.doc)}</th><th>Date</th><th>Due</th><th>Days past due</th><th>Open</th></tr></thead><tbody>
    ${r.items.map((i) => `<tr><td class="lft">${esc(i.counterparty)}</td><td class="lft mono">${esc(i.doc_no)}</td><td class="muted">${esc(i.doc_date)}</td><td class="muted">${esc(i.due_date)}</td><td><span class="dpd ${i.bucket}">${i.days_past_due}</span></td><td>${money(i.open)}</td></tr>`).join("") || '<tr><td colspan="6" class="muted">Nothing overdue.</td></tr>'}
    </tbody></table></div></div></div>`;
  bindNotes(el);
}

function renderSubControls(el) { renderControls(el); }

/* ------------------------------------------------------------------ my report (bring your own template) */
const BIND_METRICS = ["revenue", "cogs", "gross_profit", "gross_margin", "opex", "opex_payroll", "opex_marketing", "opex_software", "opex_facilities", "opex_professional", "opex_travel", "opex_general", "ebitda", "ebitda_margin", "depreciation", "interest", "tax", "net_income", "net_margin", "cash", "receivables", "payables", "working_capital"];

async function renderMyReport(el) {
  el.innerHTML = '<div class="skel" style="height:240px"></div>';
  let t = null;
  try { t = await api(`/api/workspaces/${state.ws.id}/template?period=${state.period}`); } catch { t = null; }
  if (!t) {
    el.innerHTML = `<label class="dropzone tpl-drop"><input type="file" id="tpl-file" accept=".csv,.xlsx,.xlsm,.xls" hidden>
      <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/></svg>
      <b>Upload a report your team already makes</b>
      <span>Management accounts, a board pack tab, a flash report. CloseLoop reads its rows and columns, matches each line to your ledger, checks it reconciles, and rebuilds it every month in the same layout.</span>
      <span class="btn btn-primary">Choose report</span></label>`;
    $("#tpl-file", el).addEventListener("change", (e) => uploadTemplate(e.target.files[0], el));
    return;
  }
  const v = t.validation, sc = t.scale > 1 ? ` · in ${v ? v.scale_label : "thousands"}` : "";
  const fmtCell = (x, row) => (x === null || x === undefined ? "" : row.is_pct ? pct(x) : (x < 0 ? "(" : "") + Math.abs(x).toLocaleString("en-US", { maximumFractionDigits: t.scale > 1 ? 1 : 0 }) + (x < 0 ? ")" : ""));
  const rowsHtml = t.rows.map((row, i) => {
    const b = row.binding || { type: "none" };
    const bindTxt = b.type === "metric" ? b.key : b.type === "account" ? "acct " + b.key : b.type === "formula" ? b.key : "";
    const st = row.status === "unmatched" ? `<span class="chip warn">! Unmatched</span>` : row.status === "layout" ? "" : row.reconciled === false ? `<span class="chip bad">✕ Off</span>` : row.reconciled ? `<span class="chip good">✓ Ties</span>` : `<span class="chip">Bound</span>`;
    const binder = row.status === "unmatched" || row.status === "layout" ? "" : `<button class="link-btn" data-rebind="${i}">${esc(bindTxt)}</button>`;
    return `<tr class="k-${row.kind}" data-i="${i}"><td class="lft">${esc(row.label)}</td>${row.values.map((x) => `<td>${fmtCell(x, row)}</td>`).join("")}<td class="lft">${st} ${binder}</td></tr>
      ${row.status === "unmatched" ? `<tr class="note-row"><td colspan="${t.columns.length + 2}"><div class="bind-row" data-i="${i}">Map <b>${esc(row.label)}</b> to
        <select data-bm><option value="">choose a metric…</option>${BIND_METRICS.map((m) => `<option>${m}</option>`).join("")}</select> or a formula
        <input class="mono" data-bf placeholder='e.g. acct("4100") + acct("4200")'><button class="btn btn-sm btn-primary" data-bsave>Apply</button>
        <button class="btn btn-sm btn-ghost" data-bskip>Leave blank</button></div></td></tr>` : ""}`;
  }).join("");
  el.innerHTML = `<div class="stack">
    <div class="card tpl-head"><div><h3>${esc(t.name)}</h3><p class="sub">Learned from <b>${esc(t.source)}</b> (${esc(t.learned_from ? periodLabel(t.learned_from) : "")}) · now showing ${esc(t.period_label)}${sc}</p>
      ${v ? `<div class="recon ${v.rate >= 0.999 ? "ok" : "warn"}">${v.rate >= 0.999 ? "✓" : "!"} <b>${v.matched}/${v.checked}</b> lines reconcile to your ${esc(periodLabel(v.period))} report${v.mismatches.length ? ` · check: ${v.mismatches.slice(0, 3).map((m) => esc(m.label || m)).join(", ")}` : ""}</div>` : '<div class="recon">Upload the month this report covers to verify it reconciles.</div>'}
      <p class="muted" style="font-size:12.5px;margin-top:6px">${t.coverage.bound} of ${t.coverage.lines} lines are bound to live data. Column headers roll forward automatically.</p></div>
      <div class="tpl-actions"><a class="btn btn-primary" href="/api/workspaces/${state.ws.id}/template/export.xlsx?period=${state.period}">Download ${esc(t.period_label)} in my layout</a>
        <label class="btn"><input type="file" id="tpl-file" accept=".csv,.xlsx,.xlsm,.xls" hidden>Replace</label><button class="btn btn-danger" id="tpl-del">Remove</button></div></div>
    <div class="table-wrap"><table class="t tpl"><thead><tr><th>Line</th>${t.columns.map((c) => `<th title="${esc(c.role_label)}">${esc(c.header)}<div class="role">${esc(c.role_label)}</div></th>`).join("")}<th class="lft">Source</th></tr></thead><tbody>${rowsHtml}</tbody></table></div>
  </div>`;
  $("#tpl-file", el).addEventListener("change", (e) => uploadTemplate(e.target.files[0], el));
  $("#tpl-del", el).addEventListener("click", async () => {
    if (!confirm("Remove this report template?")) return;
    await api(`/api/workspaces/${state.ws.id}/template`, { method: "DELETE" }); toast("Template removed"); renderMyReport(el);
  });
  const bind = async (i, body) => {
    try { await api(`/api/workspaces/${state.ws.id}/template/rows/${i}`, { method: "PUT", body }); toast("Line updated", t.rows[i].label); renderMyReport(el); }
    catch (e) { toast("Could not bind line", e.message, "err"); }
  };
  $$(".bind-row", el).forEach((d) => {
    const i = +d.dataset.i;
    $("[data-bsave]", d).addEventListener("click", () => {
      const m = $("[data-bm]", d).value, f = $("[data-bf]", d).value.trim();
      if (f) bind(i, { type: "formula", key: f, pct: false }); else if (m) bind(i, { type: "metric", key: m }); else toast("Pick a metric or type a formula", "", "err");
    });
    $("[data-bskip]", d).addEventListener("click", () => bind(i, { type: "none" }));
  });
  $$("[data-rebind]", el).forEach((b) => b.addEventListener("click", () => {
    const i = +b.dataset.rebind, f = prompt(`Formula or metric for "${t.rows[i].label}"`, b.textContent);
    if (f === null) return;
    const s = f.trim();
    if (!s) bind(i, { type: "none" }); else if (BIND_METRICS.includes(s)) bind(i, { type: "metric", key: s, pct: t.rows[i].is_pct }); else bind(i, { type: "formula", key: s, pct: t.rows[i].is_pct });
  }));
}

async function uploadTemplate(file, el) {
  if (!file) return;
  const fd = new FormData(); fd.append("file", file);
  toast("Learning " + file.name + "…");
  try {
    const t = await api(`/api/workspaces/${state.ws.id}/template`, { method: "POST", body: fd });
    const v = t.validation;
    toast("Report learned", v ? `${v.matched}/${v.checked} lines reconcile${t.scale > 1 ? " · " + v.scale_label : ""}` : `${t.coverage.bound} lines bound`);
    renderMyReport(el);
  } catch (e) { toast("Could not read report", e.message, "err"); }
}

/* ------------------------------------------------------------------ command centre (portfolio) */
async function openHome() {
  showView("home"); state.ws = null; state.report = null; renderSidebar(); setHash();
  const el = $("#view-home");
  el.innerHTML = '<div class="home"><div class="skel" style="height:40px;width:40%"></div><div class="skel" style="height:220px;margin-top:20px"></div></div>';
  const [items, ai, groups] = await Promise.all([api("/api/portfolio"), api("/api/ai/status").catch(() => ({ enabled: false })), api("/api/group").catch(() => [])]);
  const multi = groups.filter((g) => g.entities.length > 1);
  if (!items.length) { showView("welcome"); return; }
  const avg = Math.round(items.filter((i) => !i.empty).reduce((a, i) => a + i.score.value, 0) / Math.max(1, items.filter((i) => !i.empty).length));
  const alerts = items.reduce((a, i) => a + (i.alerts || 0), 0);
  el.innerHTML = `<div class="home">
    <header class="home-head"><div><p class="eyebrow">Command centre</p><h1>Every report, one view</h1>
      <p class="muted">${items.length} workspace${items.length > 1 ? "s" : ""} · average close confidence <b>${items.some((i) => !i.empty) ? avg : "–"}</b> · ${alerts ? `<b>${alerts}</b> open check${alerts > 1 ? "s" : ""}` : "no open checks"} · assistant: ${ai.enabled ? `${esc(ai.model)} (verified)` : "offline engine (verified)"}</p></div>
      <div style="display:flex;gap:8px"><button class="btn" id="home-new">New workspace</button></div></header>
    ${multi.map(groupStrip).join("")}
    <div class="port-grid">${items.map((i) => i.empty ? `<button class="port-card empty" data-id="${i.id}"><span class="kind-badge k-${i.kind || "none"}">${esc(KIND_LABEL[i.kind] || "Not set")}</span><h3>${esc(i.name)}</h3><p class="muted">No data yet. Drop a file to start.</p></button>` : `
      <button class="port-card" data-id="${i.id}">
        <div class="port-top"><div><span class="kind-badge k-${i.kind}">${esc(KIND_LABEL[i.kind])}</span><h3>${esc(i.name)}</h3><p class="muted">${esc(i.period_label)}${i.alerts ? ` · <span class="chip warn">! ${i.alerts} check${i.alerts > 1 ? "s" : ""}</span>` : ""}</p></div>${ring(i.score.value, 64)}</div>
        <p class="port-head">${esc(i.headline)}</p>
        <div class="port-kpis">${i.kpis.map((k) => `<div><small>${esc(k.label)}</small><b>${fmtVal(k.value, k.format, { compact: true })}</b>${k.delta !== null && k.delta !== undefined ? `<span class="delta ${tone(k.delta, k.polarity)}">${arrow(k.delta)} ${k.format === "pct" ? bps(k.delta) : k.delta_pct !== null && k.delta_pct !== undefined ? pct(k.delta_pct, true) : fmtVal(k.delta, k.format, { delta: true, compact: true })}</span>` : ""}</div>`).join("")}</div>
      </button>`).join("")}</div></div>`;
  $$("[data-cashflow]", el).forEach((c) => cashFlowChart(c, multi[+c.dataset.cashflow]));
  $$(".port-card", el).forEach((c) => c.addEventListener("click", () => { state.tab = "overview"; openWorkspace(c.dataset.id); }));
  $("#home-new", el).addEventListener("click", newWorkspace);
}

function groupStrip(g, idx) {
  const sym0 = SYMBOLS[g.currency] ?? "";
  const mm = (v) => (v === null || v === undefined ? "–" : money(v, { compact: true }).replace(sym(), sym0));
  const tiles = [];
  if (g.has_ledger) tiles.push(["Revenue", mm(g.revenue)], ["EBITDA", mm(g.ebitda)], ["Cash", mm(g.cash)]);
  if (g.has_ar) tiles.push(["Receivables", mm(g.receivables), `${mm(g.receivables_overdue)} overdue`]);
  if (g.has_ap) tiles.push(["Payables", mm(g.payables), `${mm(g.payables_overdue)} overdue`]);
  if (g.net_4w !== null) tiles.push(["Net cash, next 4 weeks", (g.net_4w >= 0 ? "+" : "") + mm(g.net_4w), g.ending_cash_4w !== null ? `cash heading to ${mm(g.ending_cash_4w)}` : ""]);
  return `<section class="group card">
    <div class="card-head"><div><h3>Group snapshot · ${esc(g.currency)}</h3><p class="sub">${g.entities.length} reports rolled up · ${esc(g.periods.map(periodLabel).join(", "))}</p></div></div>
    <p class="group-head">${esc(g.headline)}</p>
    <div class="group-tiles">${tiles.map(([l, v, t]) => `<div><small>${esc(l)}</small><b>${esc(v)}</b>${t ? `<span class="muted">${esc(t)}</span>` : ""}</div>`).join("")}</div>
    ${g.net_4w !== null ? `<div class="group-cf"><div class="muted" style="font-size:12.5px;margin-bottom:6px">Expected cash in (receivables) and out (payables) by week</div><div data-cashflow="${idx}"></div></div>` : ""}
  </section>`;
}

function cashFlowChart(el, g) {
  const weeks = g.weeks, W = Math.max(360, Math.min(1100, el.clientWidth || 720)), H = 200, m = { l: 58, r: 12, t: 10, b: 38 };
  const vals = weeks.flatMap((w) => [w.inflow, -w.outflow]);
  const ticks = niceTicks(Math.min(0, ...vals), Math.max(0, ...vals));
  const y0 = ticks[0], y1 = ticks[ticks.length - 1];
  const y = (v) => m.t + (1 - (v - y0) / (y1 - y0)) * (H - m.t - m.b);
  const fv = (v, signed = false) => money(v, { compact: true, signed }).replace(sym(), SYMBOLS[g.currency] ?? "");
  const bw = (W - m.l - m.r) / weeks.length, bar = Math.min(34, bw * 0.26);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Weekly expected cash in and out"><g class="grid">`;
  ticks.forEach((t) => { svg += `<line x1="${m.l}" x2="${W - m.r}" y1="${y(t)}" y2="${y(t)}" class="${t === 0 ? "base" : ""}"/><text x="${m.l - 8}" y="${y(t) + 4}" text-anchor="end">${fv(t)}</text>`; });
  svg += "</g>";
  weeks.forEach((w, i) => {
    const cx = m.l + bw * i + bw / 2;
    const rect = (x, v, fill, lbl) => `<rect class="cf" data-tip="${esc(lbl)}" x="${x}" y="${Math.min(y(0), y(v))}" width="${bar}" height="${Math.max(1, Math.abs(y(v) - y(0)))}" rx="3" fill="${fill}"/>`;
    svg += rect(cx - bar - 1, w.inflow, "var(--s1)", `${w.label}: in ${fv(w.inflow)}`) + rect(cx + 1, -w.outflow, "var(--s2)", `${w.label}: out ${fv(w.outflow)}`);
    svg += `<text x="${cx}" y="${H - m.b + 16}" text-anchor="middle">${esc(w.label)}${w.start ? " · " + esc(w.start.slice(5)) : ""}</text>`;
    svg += `<text x="${cx}" y="${H - m.b + 31}" text-anchor="middle" class="lbl">net ${fv(w.net, true)}</text>`;
  });
  svg += "</svg>";
  el.innerHTML = `<div class="legend"><span><i class="sq" style="background:var(--s1)"></i>Cash in · receivables</span><span><i class="sq" style="background:var(--s2)"></i>Cash out · payables</span></div><div class="chart">${svg}</div>`;
  $$(".cf", el).forEach((r) => { r.addEventListener("mousemove", (e) => showTip(esc(r.dataset.tip), e.clientX, e.clientY)); r.addEventListener("mouseleave", hideTip); });
}

/* ------------------------------------------------------------------ chat */
let chatBusy = false;
function openChat(q) {
  if (!state.report) return;
  const c = $("#chat");
  if (c.hidden) {
    c.hidden = false; requestAnimationFrame(() => c.classList.add("open"));
    $("#chat-input").placeholder = { ar: "e.g. Which customers are high risk?", ap: "e.g. Any duplicate bills?" }[state.report.kind] || "e.g. Why did EBITDA change?";
    if (!$("#chat-log").children.length) chatWelcome();
  }
  $("#chat-input").focus();
  if (q) sendChat(q);
}
function closeChat() { const c = $("#chat"); if (!c || c.hidden) return; c.classList.remove("open"); setTimeout(() => { c.hidden = true; }, 180); }
function chatWelcome() {
  const r = state.report, sub = r.kind === "ar" || r.kind === "ap";
  const sugg = sub ? ["Summarise this month", r.kind === "ar" ? "Which customers are high risk?" : "Any duplicate bills?", "Show the aging", "What do we expect to " + (r.kind === "ar" ? "collect" : "pay") + "?"]
    : ["Summarise this month", "Why did EBITDA change?", "Top 5 expenses", "Show revenue trend", "How are we doing vs budget?", "Any red flags?"];
  chatMsg("bot", `<p>Ask anything about <b>${esc(r.workspace.name)}</b> for ${esc(r.period_label)}. Answers are computed from your numbers and every figure is checked against the data.</p>`, sugg);
}
function chatMsg(who, html, sugg = []) {
  const log = $("#chat-log"), d = document.createElement("div");
  d.className = "msg " + who; d.innerHTML = html + (sugg.length ? `<div class="sugg">${sugg.map((s) => `<button type="button">${esc(s)}</button>`).join("")}</div>` : "");
  $$(".sugg button", d).forEach((b) => b.addEventListener("click", () => sendChat(b.textContent)));
  log.appendChild(d); log.scrollTop = log.scrollHeight; return d;
}
async function sendChat(q) {
  q = (q || "").trim(); if (!q || chatBusy) return;
  chatBusy = true; $("#chat-input").value = "";
  chatMsg("me", `<p>${esc(q)}</p>`);
  const pend = chatMsg("bot", '<p class="typing"><i></i><i></i><i></i></p>');
  try {
    const a = await api(`/api/workspaces/${state.ws.id}/ask`, { method: "POST", body: { question: q, period: state.period } });
    const src = a.source === "closeloop-offline" ? "Verified · CloseLoop engine" : `${esc(a.source)} · figures verified`;
    pend.innerHTML = `<p>${esc(a.answer)}</p>${a.chart ? `<div class="msg-chart"><div class="msg-title">${esc(a.chart.title || "")}</div><div class="mc"></div></div>` : ""}
      ${a.table ? `<div class="table-wrap msg-table"><table class="t"><thead><tr>${a.table.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${a.table.rows.map((r) => `<tr>${r.map((c, i) => `<td class="${i ? "" : "lft"}">${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : ""}
      <div class="msg-src">${src}${a.llm_error ? ` <span title="${esc(a.llm_error)}">· AI fallback</span>` : ""}</div>
      ${a.suggestions && a.suggestions.length ? `<div class="sugg">${a.suggestions.filter((s) => s.toLowerCase() !== q.toLowerCase()).slice(0, 4).map((s) => `<button type="button">${esc(s)}</button>`).join("")}</div>` : ""}`;
    $$(".sugg button", pend).forEach((b) => b.addEventListener("click", () => sendChat(b.textContent)));
    if (a.chart) drawChartSpec($(".mc", pend), a.chart.type === "line" ? { ...a.chart, series: a.chart.series.map((s, i) => ({ ...s, color: ["var(--s1)", "var(--s2)", "var(--s3)"][i] })) } : a.chart);
  } catch (e) { pend.innerHTML = `<p class="err">${esc(e.message)}</p>`; }
  chatBusy = false; $("#chat-log").scrollTop = $("#chat-log").scrollHeight;
}

/* ------------------------------------------------------------------ memo */
function md(src) {
  const inline = (t) => esc(t).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/(^|[^*])\*([^*]+)\*/g, "$1<i>$2</i>").replace(/`([^`]+)`/g, "<code>$1</code>");
  const out = []; const lines = src.split("\n"); let i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (/^#{1,4} /.test(l)) { const n = l.match(/^#+/)[0].length; out.push(`<h${n + 1}>${inline(l.slice(n + 1))}</h${n + 1}>`); i++; }
    else if (/^\s*[-*] /.test(l)) { const it = []; while (i < lines.length && /^\s*[-*] /.test(lines[i])) it.push(`<li>${inline(lines[i++].replace(/^\s*[-*] /, ""))}</li>`); out.push(`<ul>${it.join("")}</ul>`); }
    else if (/^\s*\d+\. /.test(l)) { const it = []; while (i < lines.length && /^\s*\d+\. /.test(lines[i])) it.push(`<li>${inline(lines[i++].replace(/^\s*\d+\. /, ""))}</li>`); out.push(`<ol>${it.join("")}</ol>`); }
    else if (/^\|/.test(l)) {
      const rows = []; while (i < lines.length && /^\|/.test(lines[i])) rows.push(lines[i++]);
      const cells = (r) => r.replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const head = cells(rows[0]), body = rows.slice(2).map(cells);
      out.push(`<div class="table-wrap"><table class="t"><thead><tr>${head.map((h, j) => `<th class="${j ? "" : "lft"}">${inline(h)}</th>`).join("")}</tr></thead><tbody>${body.map((r) => `<tr>${r.map((c, j) => `<td class="${j ? "" : "lft"}">${inline(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`);
    } else if (l.trim()) { out.push(`<p>${inline(l)}</p>`); i++; } else i++;
  }
  return out.join("");
}
let memoText = "";
async function openMemo() {
  if (!state.report) return;
  const dlg = $("#modal-memo");
  $("#memo-body").innerHTML = '<div class="skel" style="height:22px;width:60%"></div><div class="skel" style="height:300px;margin-top:14px"></div>';
  $("#memo-source").textContent = "Drafting from " + state.report.period_label + " numbers…";
  dlg.showModal();
  try {
    const m = await api(`/api/workspaces/${state.ws.id}/memo?period=${state.period}`);
    memoText = m.markdown;
    $("#memo-body").innerHTML = md(m.markdown);
    $("#memo-source").textContent = m.source === "closeloop-offline" ? "Written by the CloseLoop engine · every figure computed from your data" : `Written by ${m.source} · every figure verified against your data`;
  } catch (e) { $("#memo-body").innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}


/* ------------------------------------------------------------------ report builder (any file) */
const RAMP = ["var(--seq-1)", "var(--seq-2)", "var(--seq-3)", "var(--seq-4)", "var(--seq-5)", "#7a1a14"];

function stackedChart(el, { labels, series, format = "money", title = "" }) {
  const n = labels.length;
  if (!n) { el.innerHTML = ""; return; }
  const W = Math.max(320, Math.min(900, Math.round(el.clientWidth || 640))), rowH = 26;
  const totals = labels.map((_, i) => series.reduce((a, s) => a + Math.max(0, s.values[i] || 0), 0));
  const hi = Math.max(...totals, 1);
  const m = { l: Math.min(170, Math.round(W * 0.3)), r: 70, t: 4, b: 4 }, H = m.t + m.b + n * rowH;
  const sx = (v) => (v / hi) * (W - m.l - m.r);
  const maxCh = Math.floor((m.l - 12) / 6.4);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(title)}">`;
  labels.forEach((lab, i) => {
    const y0 = m.t + i * rowH + 4, h = rowH - 8; let x = m.l;
    const t = String(lab);
    svg += `<text x="${m.l - 10}" y="${y0 + h / 2 + 4}" text-anchor="end" class="bl">${esc(t.length > maxCh ? t.slice(0, maxCh - 1) + "…" : t)}</text>`;
    series.forEach((s, j) => {
      const v = Math.max(0, s.values[i] || 0); if (!v) return;
      const w = Math.max(1, sx(v) - 2);
      svg += `<rect class="hb" data-tip="${esc(`${lab} · ${s.label}: ${fmtVal(v, format)}`)}" x="${x}" y="${y0}" width="${w}" height="${h}" rx="2" fill="${RAMP[Math.min(j, RAMP.length - 1)]}"/>`;
      x += sx(v);
    });
    svg += `<text x="${x + 6}" y="${y0 + h / 2 + 4}" class="lbl">${fmtVal(totals[i], format, { compact: true })}</text>`;
  });
  svg += "</svg>";
  el.innerHTML = `<div class="legend">${series.map((s, j) => `<span><i class="sq" style="background:${RAMP[Math.min(j, RAMP.length - 1)]}"></i>${esc(s.label)}</span>`).join("")}</div><div class="chart hchart">${svg}</div>`;
  $$(".hb", el).forEach((r) => { r.addEventListener("mousemove", (e) => showTip(r.dataset.tip, e.clientX, e.clientY)); r.addEventListener("mouseleave", hideTip); });
}

function drawAnyChart(el, c) {
  if (c.type === "stacked") return stackedChart(el, c);
  if (c.type === "line") return lineChart(el, { ...c, series: c.series.map((s, i) => ({ ...s, color: ["var(--s1)", "var(--s2)", "var(--s3)"][i % 3] })) });
  return barChart(el, c);
}

const fmtCell = (v, f) => (v === null || v === undefined || v === "" ? "" : ["money", "number", "pct", "days", "count"].includes(f) && typeof v === "number" ? fmtVal(v, f) : esc(v));

function activeFilterValues(col) {
  const f = state.builderFilters.find((x) => x.column === col);
  return f && Array.isArray(f.value) ? f.value : [];
}

async function applyBuilderFilters() {
  await loadReport(state.period, { quiet: true });
  renderTab();
}

function setFilter(col, values) {
  state.builderFilters = state.builderFilters.filter((x) => x.column !== col);
  if (values.length) state.builderFilters.push({ column: col, op: "in", value: values });
  applyBuilderFilters();
}

function toggleFilterValue(col, val) {
  const cur = activeFilterValues(col);
  setFilter(col, cur.includes(val) ? cur.filter((v) => v !== val) : [...cur, val]);
}

function clearBuilderFilters() {
  if (!state.builderFilters.length) return;
  state.builderFilters = [];
  applyBuilderFilters();
}

function filterBar(r) {
  const opts = r.filter_options || [];
  if (!opts.length) return "";
  const dim = opts.find((o) => o.column === state.filterDim) || opts[0];
  state.filterDim = dim.column;
  const picked = activeFilterValues(dim.column);
  const chips = dim.values.map((v) => `<button class="fval ${picked.includes(v.value) ? "on" : ""}" data-fval="${esc(v.value)}">${esc(v.value)}<span class="fcount">${v.count}</span></button>`).join("");
  const dimBtns = opts.map((o) => { const n = activeFilterValues(o.column).length; return `<button class="fdim ${o.column === dim.column ? "on" : ""}" data-fdim="${esc(o.column)}">${esc(o.label)}${n ? ` <span class="fbadge">${n}</span>` : ""}</button>`; }).join("");
  const activeChips = state.builderFilters.flatMap((f) => { const lab = (opts.find((o) => o.column === f.column) || {}).label || f.column; return (f.value || []).map((v) => `<button class="chip sel" data-rcol="${esc(f.column)}" data-rval="${esc(v)}">${esc(lab)}: ${esc(v)} <b>✕</b></button>`); }).join("");
  const on = state.builderFilters.length;
  return `<div class="filterbar">
    <div class="fb-head"><span class="fb-title">Filter by</span>${dimBtns}
      <input class="fsearch" id="fsearch" placeholder="Search ${esc(dim.label.toLowerCase())}…" autocomplete="off">
      ${on ? `<button class="btn btn-sm" id="fb-clear">Clear filters</button>` : ""}</div>
    <div class="fvals" id="fvals">${chips}${dim.truncated ? `<span class="muted fmore">+${(dim.total - dim.values.length).toLocaleString()} more — type to search</span>` : ""}</div>
    ${on ? `<div class="fb-active"><span class="muted">Showing</span>${activeChips}<span class="muted">· ${r.rows.toLocaleString()} of ${(r.unfiltered_rows || r.rows).toLocaleString()} rows · charts, totals and export reflect this selection</span></div>` : ""}
  </div>`;
}

function bindFilterBar(el) {
  $$("[data-fdim]", el).forEach((b) => b.addEventListener("click", () => { state.filterDim = b.dataset.fdim; renderTab(); }));
  $$("[data-fval]", el).forEach((b) => b.addEventListener("click", () => toggleFilterValue(state.filterDim, b.dataset.fval)));
  $$("[data-rcol]", el).forEach((b) => b.addEventListener("click", () => setFilter(b.dataset.rcol, activeFilterValues(b.dataset.rcol).filter((v) => v !== b.dataset.rval))));
  const clr = $("#fb-clear", el); if (clr) clr.addEventListener("click", clearBuilderFilters);
  const s = $("#fsearch", el);
  if (s) s.addEventListener("input", () => { const q = s.value.trim().toLowerCase(); $$("#fvals .fval", el).forEach((c) => { c.style.display = c.textContent.toLowerCase().includes(q) ? "" : "none"; }); });
}

function renderBuilderDash(el) {
  const r = state.report;
  const cmp = r.comparison;
  const bd = r.breakdowns || [];
  el.innerHTML = `
    <p class="dash-title">${esc(r.title || "Report")} <span class="muted">· ${esc(r.source.filename)}${r.as_of ? " · as of " + esc(r.as_of) : ""} · ${r.rows.toLocaleString()} rows</span></p>
    ${filterBar(r)}
    ${subKpis(r)}
    <div class="grid-2">
      <div class="stack">${(r.charts || []).map((c, i) => `<div class="card"><h3>${esc(c.title)}</h3><div data-chart="${i}" style="margin-top:8px"></div></div>`).join("")}</div>
      <div class="stack">
        ${narrativeCard(r)}
        ${r.exceptions && r.exceptions.length ? `<div class="card"><h3>Needs action</h3><p class="sub">${r.exceptions.length} item${r.exceptions.length > 1 ? "s" : ""} flagged by your rules</p>
          <ul class="attn">${r.exceptions.slice(0, 12).map((x) => `<li><div><b>${esc(x.key)}</b><div class="muted">${esc(x.reason)}${x.detail ? " · " + esc(x.detail) : ""}</div></div><span class="num">${money(x.amount)}</span></li>`).join("")}</ul></div>` : ""}
        ${cmp ? `<div class="card"><h3>Versus ${esc(cmp.label || "previous file")}</h3><p class="sub">${money(cmp.total_prior)} → ${money(cmp.total_current)} (${money(cmp.total_current - cmp.total_prior, { signed: true })})</p>
          ${cmp.new.length ? `<p style="margin:8px 0 4px"><span class="chip good">New</span> ${cmp.new.slice(0, 8).map(esc).join(", ")}${cmp.new.length > 8 ? ` +${cmp.new.length - 8} more` : ""}</p>` : ""}
          ${cmp.gone.length ? `<p style="margin:4px 0"><span class="chip">Gone</span> ${cmp.gone.slice(0, 8).map(esc).join(", ")}${cmp.gone.length > 8 ? ` +${cmp.gone.length - 8} more` : ""}</p>` : ""}
          <div class="table-wrap" style="box-shadow:none;margin-top:8px"><table class="t"><thead><tr><th>Largest moves</th><th>Before</th><th>Now</th><th>Change</th></tr></thead><tbody>
          ${cmp.movers.slice(0, 10).map((m) => `<tr><td class="lft">${esc(m.key)}</td><td>${money(m.prior)}</td><td>${money(m.current)}</td><td class="${m.delta > 0 ? "" : ""}">${money(m.delta, { signed: true })}</td></tr>`).join("")}</tbody></table></div></div>` : ""}
      </div>
    </div>
    ${bd.map((b, bi) => breakdownTable(b, bi)).join("")}`;
  (r.charts || []).forEach((c, i) => drawAnyChart($(`[data-chart="${i}"]`, el), c));
  bindFilterBar(el);
  bindOverviewActions(el);
}

function breakdownTable(b, bi) {
  const rows = b.rows || [];
  const bk = rows.find((x) => x.buckets) ? Object.keys(rows.find((x) => x.buckets).buckets) : [];
  const bucketLabels = (state.report.aging && state.report.aging.buckets) ? Object.fromEntries(state.report.aging.buckets.map((x) => [x.key, x.label])) : {};
  const hasPrior = rows.some((x) => x.prior !== null && x.prior !== undefined);
  const hasLimit = rows.some((x) => x.limit !== null && x.limit !== undefined);
  return `<div class="card" style="margin-top:16px"><h3>By ${esc(b.label)}</h3><p class="sub">Top ${rows.length}${b.other ? ` · ${b.other.count} more rolled into Other (${money(b.other.amount)})` : ""}</p>
    <div class="table-wrap" style="box-shadow:none"><table class="t"><thead><tr><th>${esc(b.label)}</th><th>Amount</th><th>Share</th>${bk.map((k) => `<th>${esc(bucketLabels[k] || k)}</th>`).join("")}${hasPrior ? "<th>Before</th><th>Change</th>" : ""}${hasLimit ? "<th>Limit</th><th>Used</th>" : ""}<th class="lft">Flags</th></tr></thead><tbody>
    ${rows.map((x) => `<tr class="${x.flags && x.flags.length ? "flag" : ""}"><td class="lft"><b>${esc(x.key)}</b><div class="muted" style="font-size:11.5px">${x.count} row${x.count === 1 ? "" : "s"}</div></td><td>${money(x.amount)}</td><td>${pct(x.share)}</td>
      ${bk.map((k) => `<td class="${x.buckets && x.buckets[k] ? "" : "muted"}">${x.buckets && x.buckets[k] ? money(x.buckets[k], { compact: true }) : "–"}</td>`).join("")}
      ${hasPrior ? `<td>${x.prior === null || x.prior === undefined ? '<span class="chip good">New</span>' : money(x.prior)}</td><td>${x.delta === null || x.delta === undefined ? "" : money(x.delta, { signed: true })}</td>` : ""}
      ${hasLimit ? `<td>${x.limit ? money(x.limit) : "–"}</td><td>${x.utilisation === null || x.utilisation === undefined ? "–" : `<span class="${x.utilisation > 1 ? "dpd d90p" : ""}">${pct(x.utilisation)}</span>`}</td>` : ""}
      <td class="lft">${(x.flags || []).map((f) => `<span class="chip warn">! ${esc(f)}</span>`).join(" ")}</td></tr>`).join("")}
    </tbody></table></div></div>`;
}

function renderBuilderData(el) {
  const t = state.report.table || { columns: [], rows: [] };
  const q = (state.dataQuery || "").toLowerCase();
  const rows = t.rows.filter((r) => !q || r.some((c) => String(c ?? "").toLowerCase().includes(q)));
  el.innerHTML = `<div class="toolbar"><input class="search" id="data-q" placeholder="Filter rows…" value="${esc(state.dataQuery || "")}"><span class="muted">${Math.min(rows.length, 500).toLocaleString()} of ${rows.length.toLocaleString()} shown · computed columns are included in the Excel export</span></div>
    <div class="table-wrap" style="max-height:70vh"><table class="t"><thead><tr>${t.columns.map((c) => `<th class="${["money", "number", "pct", "days", "count"].includes(c.format) ? "" : "lft"}">${esc(c.label || c.name)}</th>`).join("")}</tr></thead><tbody>
    ${rows.slice(0, 500).map((r) => `<tr>${r.map((v, i) => `<td class="${["money", "number", "pct", "days", "count"].includes(t.columns[i].format) ? "" : "lft"}">${fmtCell(v, t.columns[i].format)}</td>`).join("")}</tr>`).join("")}
    </tbody></table></div>`;
  const inp = $("#data-q", el);
  inp.addEventListener("input", debounce(() => { state.dataQuery = inp.value; renderBuilderData(el); const n = $("#data-q", el); n.focus(); n.setSelectionRange(n.value.length, n.value.length); }, 200));
}

async function renderBuilderSetup(el) {
  el.innerHTML = '<div class="skel" style="height:300px"></div>';
  let st;
  try { st = await api(`/api/workspaces/${state.ws.id}/builder?period=${state.period}`); } catch (e) { el.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  const rc = st.recipe, cols = rc.columns || {};
  const roleOf = (c) => (cols[c.name] && cols[c.name].role) || c.role || "";
  const labelOf = (c) => (cols[c.name] && cols[c.name].label) || c.name;
  const names = st.profile.map((c) => c.name);
  const opt = (v, cur, label = v) => `<option value="${esc(v)}" ${v === cur ? "selected" : ""}>${esc(label)}</option>`;
  const dims = rc.dimensions || [];
  const ag = rc.aging || {}, cmp = rc.compare || {}, th = rc.thresholds || {};
  el.innerHTML = `<div class="stack">
    <div class="card brief"><div class="card-head"><div><h3>Tell CloseLoop what this file is and what you need</h3>
      <p class="sub">Plain English. Name your columns and say what to compare, group and flag. This is saved and reused every time you upload the next file.</p></div></div>
      <textarea id="brief" rows="4" placeholder="e.g. This is our customer aging. Balance is the amount outstanding and Due Date drives the aging. Group by Customer and Sales Rep, compare with last month, flag anything over 90 days and customers over their credit limit. Show the top 15.">${esc(st.brief || "")}</textarea>
      <div style="display:flex;gap:8px;margin-top:10px;align-items:center"><button class="btn btn-primary" id="apply-brief">Apply brief</button><button class="btn" id="reset-recipe">Reset to detected</button><span class="muted" style="font-size:12.5px">Then fine-tune below</span></div>
      <ul class="brief-notes" id="brief-notes"></ul></div>

    <div class="setup-grid">
      <div class="card"><h3>Columns</h3><p class="sub">${esc(st.filename)}${st.info.sheet ? " · sheet " + esc(st.info.sheet) : ""} · ${st.info.rows} rows${st.info.title ? " · " + esc(st.info.title) : ""}</p>
        <div class="table-wrap" style="box-shadow:none;max-height:560px"><table class="t cols"><thead><tr><th>Column</th><th class="lft">Looks like</th><th class="lft">Means</th><th class="lft">Show as</th></tr></thead><tbody>
        ${st.profile.map((c) => `<tr data-col="${esc(c.name)}"><td class="lft"><b>${esc(c.name)}</b><div class="muted samp">${c.sample.map(esc).join(" · ")}</div></td>
          <td class="lft"><span class="chip">${esc(c.type)}</span>${c.role && c.confidence < 0.6 ? ' <span class="muted" style="font-size:11px">unsure</span>' : ""}</td>
          <td class="lft"><select data-role>${opt("", roleOf(c), "—")}${st.roles.map((ro) => opt(ro.key, roleOf(c), ro.label)).join("")}</select></td>
          <td class="lft"><input data-label value="${esc(labelOf(c))}" maxlength="60"></td></tr>`).join("")}
        </tbody></table></div></div>

      <div class="card"><h3>What to produce</h3><p class="sub">Measures, groupings, comparisons and rules</p>
        <div class="settings-grid one">
          <label class="field"><span>Report title</span><input id="r-title" value="${esc(rc.title || "")}" maxlength="120"></label>
          <label class="field"><span>Main amount</span><select id="r-measure">${opt("", rc.measure || "", "Count of rows")}${names.map((n) => opt(n, rc.measure || "")).join("")}</select></label>
          <div class="field"><span>Group by (in order)</span><div class="chip-pick" id="r-dims">${names.map((n) => `<label><input type="checkbox" value="${esc(n)}" ${dims.includes(n) ? "checked" : ""}><span>${esc(n)}${dims.includes(n) ? ` <small>${dims.indexOf(n) + 1}</small>` : ""}</span></label>`).join("")}</div></div>
          <label class="field check"><input type="checkbox" id="r-aging" ${ag.enabled ? "checked" : ""}><span>Aging analysis</span></label>
          <label class="field"><span>Age from</span><select id="r-basis">${[["due_date", "Due date"], ["doc_date", "Invoice date"], ["days", "Days column"], ["buckets", "Bucket columns in the file"]].map(([v, l]) => opt(v, ag.basis || "", l)).join("")}</select></label>
          <label class="field"><span>Bucket edges (days)</span><input id="r-buckets" value="${esc((ag.buckets || [0, 30, 60, 90]).join(", "))}"></label>
          <label class="field"><span>As of date</span><input id="r-asof" type="date" value="${esc(rc.as_of || st.info.as_of || "")}"></label>
          <label class="field check"><input type="checkbox" id="r-compare" ${cmp.enabled ? "checked" : ""}><span>Compare with the previous upload</span></label>
          <label class="field"><span>Match rows on</span><select id="r-key">${opt("", cmp.key || "", "Primary group")}${names.map((n) => opt(n, cmp.key || "")).join("")}</select></label>
          <label class="field"><span>Show top</span><input id="r-top" type="number" min="3" max="100" value="${rc.top_n || 10}"></label>
          <label class="field"><span>Flag items older than (days)</span><input id="r-over" type="number" min="1" value="${th.overdue_days ?? 90}"></label>
          <label class="field"><span>Flag concentration above (%)</span><input id="r-conc" type="number" min="1" max="100" value="${Math.round((th.concentration_pct ?? 0.1) * 100)}"></label>
        </div>
        <div style="margin-top:14px;display:flex;gap:8px"><button class="btn btn-primary" id="save-recipe">Build my report</button></div>
      </div>
    </div></div>`;

  const notes = (list) => { $("#brief-notes", el).innerHTML = list.map((n) => `<li>${esc(n)}</li>`).join(""); };
  const after = async (res, msg) => {
    if (res.notes) notes(res.notes);
    toast(msg, res.notes && res.notes.length ? res.notes.slice(0, 2).join(" · ") : "Report rebuilt");
    await loadReport(state.period, { quiet: true });
  };
  $("#apply-brief", el).addEventListener("click", async () => {
    const brief = $("#brief", el).value.trim(); if (!brief) { toast("Write a short brief first", "", "err"); return; }
    try { const res = await api(`/api/workspaces/${state.ws.id}/builder/recipe`, { method: "PUT", body: { brief } }); await after(res, "Brief applied"); const keep = res.notes; await renderBuilderSetup(el); notes(keep); }
    catch (e) { toast("Could not apply the brief", e.message, "err"); }
  });
  $("#reset-recipe", el).addEventListener("click", async () => {
    try { const res = await api(`/api/workspaces/${state.ws.id}/builder/recipe`, { method: "PUT", body: { reset: true } }); await after(res, "Reset to detected settings"); renderBuilderSetup(el); }
    catch (e) { toast("Could not reset", e.message, "err"); }
  });
  $("#save-recipe", el).addEventListener("click", async () => {
    const columns = {};
    $$("tr[data-col]", el).forEach((tr) => { const role = $("[data-role]", tr).value; columns[tr.dataset.col] = { role: role || null, label: $("[data-label]", tr).value.trim() || tr.dataset.col }; });
    const recipe = {
      ...rc, columns, title: $("#r-title", el).value.trim(), measure: $("#r-measure", el).value || null,
      dimensions: $$("#r-dims input:checked", el).map((i) => i.value),
      aging: { ...ag, enabled: $("#r-aging", el).checked, basis: $("#r-basis", el).value, buckets: $("#r-buckets", el).value.split(/[,\s]+/).map(Number).filter((n) => Number.isFinite(n)) },
      as_of: $("#r-asof", el).value || null,
      compare: { enabled: $("#r-compare", el).checked, key: $("#r-key", el).value || null },
      top_n: +$("#r-top", el).value || 10,
      thresholds: { ...th, overdue_days: +$("#r-over", el).value || 90, concentration_pct: (+$("#r-conc", el).value || 10) / 100 },
    };
    try { await api(`/api/workspaces/${state.ws.id}/builder/recipe`, { method: "PUT", body: { recipe } }); await after({}, "Report built"); selectTab("overview"); }
    catch (e) { toast("Could not build the report", e.message, "err"); }
  });
}


/* ------------------------------------------------------------------ collections contest */
const MEDAL = ["🥇", "🥈", "🥉"];

function rankMove(d) {
  if (d === null || d === undefined || d === 0) return '<span class="rk-flat" title="No change">–</span>';
  return d > 0 ? `<span class="rk-up" title="Up ${d}">▲ ${d}</span>` : `<span class="rk-down" title="Down ${-d}">▼ ${-d}</span>`;
}

function contestUpload() {
  return `<label class="dropzone coll-drop"><input type="file" data-coll-file accept=".csv,.tsv,.txt,.xlsx,.xlsm,.xls" hidden>
    <b>Upload a daily SAP open-AR dump</b><span>The app reads the snapshot date from the file or its name and adds it to the contest. History stays.</span>
    <span class="btn btn-sm btn-primary">Choose file</span></label>`;
}
function bindContestUpload(el) {
  $$("input[data-coll-file]", el).forEach((i) => i.addEventListener("change", (e) => { if (e.target.files[0]) uploadFile(e.target.files[0]); e.target.value = ""; }));
}

function renderContest(el) {
  const r = state.report, sc = r.score, board = r.leaderboard;
  const hasCd = board.some((w) => w.credits || w.deductions);
  const top = board.slice(0, 3);
  const podium = top.map((w, i) => `<div class="podium p${i}"><div class="medal">${MEDAL[i]}</div><div class="pname">${esc(w.analyst)}</div>
     <div class="pamt">${money(w.collected, { compact: true })}</div>
     <div class="muted" style="font-size:11.5px">${money(w.collected_pastdue, { compact: true })} overdue · ${rankMove(w.rank_delta)}</div></div>`).join("");
  el.innerHTML = `
    <p class="headline">${esc(r.narrative.headline)}</p>
    ${subKpis(r)}
    ${top.length ? `<div class="podium-row">${podium}</div>` : ""}
    <div class="grid-2">
      <div class="stack">
        <div class="card"><div class="card-head"><div><h3>Leaderboard · ${esc(r.period_label)}</h3><p class="sub">Collected on the day, per analyst</p></div></div><div id="coll-board"></div></div>
        <div class="card"><h3>Collections per day</h3><p class="sub">Team total, and the part cleared from past due</p><div id="coll-trend"></div></div>
      </div>
      <div class="stack">
        <div class="card"><div class="score-wrap">${ring(sc.value)}<div><div class="score-grade">${esc(sc.grade)}</div><div class="muted" style="font-size:12.5px">${esc(sc.components[0].label)}</div></div></div></div>
        ${narrativeCard(r)}
        <div class="card"><h3>Add the next day</h3><p class="sub">Each daily dump adds a snapshot and recomputes the contest.</p>${contestUpload()}</div>
      </div>
    </div>
    <div class="card" style="margin-top:16px"><h3>Every analyst</h3><p class="sub">Ranked by collections on ${esc(r.period_label)}${hasCd ? " · credits and deductions shown separately, never counted as collections" : ""}</p>
      <div class="table-wrap" style="box-shadow:none"><table class="t"><thead><tr><th class="lft">#</th><th class="lft">Analyst</th><th>Collected</th><th>From current</th><th>From past due</th>${hasCd ? "<th>Credits</th><th>Deductions</th>" : ""}<th>Open book</th><th>Overdue</th><th>Accounts</th><th class="lft">W/W</th></tr></thead><tbody>
      ${board.map((w) => `<tr><td class="lft"><b>${w.rank}</b> ${w.rank <= 3 ? MEDAL[w.rank - 1] : ""}</td><td class="lft"><b>${esc(w.analyst)}</b>${w.is_new ? ' <span class="chip good">new</span>' : ""}</td>
        <td><b>${money(w.collected)}</b></td><td>${money(w.collected_current)}</td><td>${money(w.collected_pastdue)}</td>
        ${hasCd ? `<td class="muted">${w.credits ? money(w.credits) : "–"}</td><td class="muted">${w.deductions ? money(w.deductions) : "–"}</td>` : ""}
        <td>${money(w.open, { compact: true })}</td><td>${money(w.open_pastdue, { compact: true })}</td><td>${w.accounts}</td><td class="lft">${rankMove(w.rank_delta)}</td></tr>`).join("")}
      </tbody></table></div></div>`;
  barChart($("#coll-board", el), { labels: board.map((w) => w.analyst), series: [{ label: "Collected", values: board.map((w) => w.collected) }], format: "money", title: "Collected today" });
  const t = r.trend;
  lineChart($("#coll-trend", el), { labels: t.points.map((p) => p.date.slice(5)), series: [
    { label: "Collected", values: t.points.map((p) => p.total), color: "var(--s1)" },
    { label: "From past due", values: t.points.map((p) => p.pastdue), color: "var(--s2)" },
  ] });
  bindContestUpload(el);
  bindOverviewActions(el);
}

function renderContestWow(el) {
  const r = state.report;
  const rows = r.wow.filter((w) => w.this_week || w.last_week);
  if (!rows.length) { el.innerHTML = '<div class="card"><p class="muted">Two days of uploads build the first daily numbers; a second week builds the week-on-week view.</p></div>'; return; }
  el.innerHTML = `<div class="card"><div class="card-head"><div><h3>Week on week</h3><p class="sub">Last 7 days versus the 7 before, per analyst · ending ${esc(r.period_label)}</p></div></div><div id="wow-chart"></div></div>
    <div class="card" style="margin-top:16px"><h3>Detail</h3>
      <div class="table-wrap" style="box-shadow:none"><table class="t"><thead><tr><th class="lft">#</th><th class="lft">Analyst</th><th>This week</th><th>Last week</th><th>Change</th><th>% change</th><th class="lft">Rank move</th></tr></thead><tbody>
      ${rows.map((w) => `<tr><td class="lft"><b>${w.rank ?? "–"}</b></td><td class="lft"><b>${esc(w.analyst)}</b></td><td>${money(w.this_week)}</td><td>${money(w.last_week)}</td>
        <td class="${w.delta >= 0 ? "good" : "bad"}">${money(w.delta, { signed: true })}</td><td class="${w.delta >= 0 ? "good" : "bad"}">${w.delta_pct === null || w.delta_pct === undefined ? "–" : pct(w.delta_pct, true)}</td><td class="lft">${rankMove(w.rank_delta)}</td></tr>`).join("")}
      </tbody></table></div></div>`;
  barChart($("#wow-chart", el), { labels: rows.map((w) => w.analyst), series: [{ label: "Change", values: rows.map((w) => w.delta) }], format: "money", diverging: true, title: "Week-on-week change" });
}

async function renderContestSetup(el) {
  el.innerHTML = '<div class="skel" style="height:300px"></div>';
  let st;
  try { st = await api(`/api/workspaces/${state.ws.id}/collections/mapping`); } catch (e) { el.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  const m = st.mapping || {}, cols = st.columns || [];
  const opt = (v, cur, label = v) => `<option value="${esc(v)}" ${String(v) === String(cur ?? "") ? "selected" : ""}>${esc(label)}</option>`;
  const colOpts = (cur) => opt("", cur, "—") + cols.map((c) => opt(c, cur)).join("");
  const buckets = m.buckets || [];
  const rolesHtml = st.roles.map((ro) => ro.key === "bucket"
    ? `<label class="field"><span>${esc(ro.label)}</span><div class="chip-pick">${cols.map((c) => `<label><input type="checkbox" data-bucket value="${esc(c)}" ${buckets.includes(c) ? "checked" : ""}><span>${esc(c)}</span></label>`).join("")}</div><small class="muted">${esc(ro.hint)}</small></label>`
    : `<label class="field"><span>${esc(ro.label)}</span><select data-role="${ro.key}">${colOpts(m[ro.key])}</select><small class="muted">${esc(ro.hint)}</small></label>`).join("");
  state.collRules = JSON.parse(JSON.stringify(m.rules || []));
  state.collDefault = m.default_type || "invoice";
  state.collCollectible = m.collectible || ["invoice"];
  state.collCols = cols;
  el.innerHTML = `<div class="stack">
    <div class="card"><h3>Map your SAP columns</h3><p class="sub">${esc(st.preview ? st.preview.total_rows.toLocaleString() + " rows" : "")} · tells the contest who to credit and how to value the book. Saved and reused for every daily upload.</p>
      <div class="settings-grid">${rolesHtml}</div></div>

    <div class="card"><div class="card-head"><div><h3>Classification rules</h3><p class="sub">How a row is identified — invoice, credit memo, deduction, payment. Each team is different: match on document type, posting key or anything. Rules run top to bottom; the first match wins.</p></div><button class="btn btn-sm" id="rule-add">Add rule</button></div>
      <div id="rules"></div>
      <div class="settings-grid one" style="margin-top:10px">
        <label class="field"><span>Anything else counts as</span><select id="coll-default">${contestTypeOpts(state.collDefault)}</select></label>
        <div class="field"><span>Counts toward the contest book (collectible)</span><div class="chip-pick" id="coll-collectible">${contestTypes().map((t) => `<label><input type="checkbox" value="${t.type}" ${state.collCollectible.includes(t.type) ? "checked" : ""}><span>${esc(t.label)}</span></label>`).join("")}</div></div>
      </div></div>

    <div class="card"><div class="card-head"><div><h3>Preview</h3><p class="sub">How your rules classify the latest dump</p></div><button class="btn btn-primary" id="coll-save">Save &amp; rebuild</button></div>
      <div id="coll-preview">${contestPreviewHtml(st.preview)}</div></div>
  </div>`;
  renderRules($("#rules", el));
  $("#rule-add", el).addEventListener("click", () => { state.collRules.push({ label: "New rule", type: "credit", match: "all", when: [{ column: cols[0] || "", op: "==", value: "" }] }); renderRules($("#rules", el)); });
  $("#coll-save", el).addEventListener("click", () => saveContestMapping(el, st));
}

function contestTypes() { return [{ type: "invoice", label: "Invoice" }, { type: "credit", label: "Credit memo" }, { type: "deduction", label: "Deduction / dispute" }, { type: "payment", label: "Payment on account" }, { type: "other", label: "Other" }]; }
function contestTypeOpts(cur) { return contestTypes().map((t) => `<option value="${t.type}" ${t.type === cur ? "selected" : ""}>${esc(t.label)}</option>`).join(""); }
const CONTEST_OPS = [["in", "is one of"], ["not in", "is not one of"], ["==", "equals"], ["!=", "does not equal"], ["contains", "contains"], ["startswith", "starts with"], [">", ">"], ["<", "<"], [">=", "≥"], ["<=", "≤"]];

function renderRules(host) {
  const colList = state.collCols || [];
  host.innerHTML = state.collRules.map((rule, ri) => `
    <div class="rule" data-ri="${ri}">
      <div class="rule-head"><input class="rule-label" data-rlabel value="${esc(rule.label || "")}" placeholder="Rule name">
        <span class="muted">is a</span><select data-rtype>${contestTypeOpts(rule.type)}</select>
        <span class="muted">when</span><select data-rmatch>${["all", "any"].map((x) => `<option value="${x}" ${(rule.match || "all") === x ? "selected" : ""}>${x === "all" ? "all match" : "any match"}</option>`).join("")}</select>
        <button class="btn btn-sm btn-danger" data-rdel>Remove</button></div>
      <div class="rule-conds">${(rule.when || []).map((c, ci) => ruleCondHtml(c, ci, colList)).join("")}</div>
      <button class="btn btn-sm" data-cadd>+ condition</button>
    </div>`).join("") || '<p class="muted">No rules yet — every row is treated as the default type. Add a rule to split out credits and deductions.</p>';
  $$(".rule", host).forEach((rl) => {
    const ri = +rl.dataset.ri;
    $("[data-rdel]", rl).addEventListener("click", () => { state.collRules.splice(ri, 1); renderRules(host); });
    $("[data-cadd]", rl).addEventListener("click", () => { state.collRules[ri].when.push({ column: colList[0] || "", op: "==", value: "" }); renderRules(host); });
    $("[data-rlabel]", rl).addEventListener("input", (e) => { state.collRules[ri].label = e.target.value; });
    $("[data-rtype]", rl).addEventListener("change", (e) => { state.collRules[ri].type = e.target.value; });
    $("[data-rmatch]", rl).addEventListener("change", (e) => { state.collRules[ri].match = e.target.value; });
    $$(".cond", rl).forEach((cd) => {
      const ci = +cd.dataset.ci;
      $("[data-ccol]", cd).addEventListener("change", (e) => { state.collRules[ri].when[ci].column = e.target.value; });
      $("[data-cop]", cd).addEventListener("change", (e) => { state.collRules[ri].when[ci].op = e.target.value; });
      $("[data-cval]", cd).addEventListener("input", (e) => { state.collRules[ri].when[ci].value = e.target.value; });
      $("[data-cdel]", cd).addEventListener("click", () => { state.collRules[ri].when.splice(ci, 1); renderRules(host); });
    });
  });
}

function ruleCondHtml(c, ci, cols) {
  const opt = (v, cur, label = v) => `<option value="${esc(v)}" ${v === cur ? "selected" : ""}>${esc(label)}</option>`;
  const val = Array.isArray(c.value) ? c.value.join(", ") : (c.value ?? "");
  return `<div class="cond" data-ci="${ci}">
    <select data-ccol>${cols.map((col) => opt(col, c.column)).join("")}</select>
    <select data-cop>${CONTEST_OPS.map(([v, l]) => opt(v, c.op || "==", l)).join("")}</select>
    <input data-cval value="${esc(val)}" placeholder="value, or a, b, c">
    <button class="btn btn-sm btn-danger" data-cdel>×</button></div>`;
}

function contestPreviewHtml(pv) {
  if (!pv || !pv.types.length) return '<p class="muted">Upload a dump to preview.</p>';
  return `<div class="legend aging-legend" style="margin-bottom:8px">${pv.types.map((t) => `<span><i class="sq" style="background:${t.collectible ? "var(--s1)" : "var(--muted)"}"></i>${esc(t.label)} <b class="num">${t.rows}</b> row${t.rows === 1 ? "" : "s"} · ${money(t.amount, { compact: true })}${t.collectible ? "" : " · excluded"}</span>`).join("")}</div>`;
}

async function saveContestMapping(el, st) {
  const mapping = { ...(st.mapping || {}) };
  $$("[data-role]", el).forEach((s) => { const k = s.dataset.role; if (s.value) mapping[k] = s.value; else delete mapping[k]; });
  mapping.buckets = $$("[data-bucket]:checked", el).map((i) => i.value);
  mapping.rules = state.collRules.map((rule) => ({
    ...rule,
    when: (rule.when || []).map((c) => {
      const listOp = c.op === "in" || c.op === "not in";
      const v = Array.isArray(c.value) ? c.value.join(", ") : String(c.value ?? "");
      return { column: c.column, op: c.op, value: listOp ? v.split(",").map((s) => s.trim()).filter(Boolean) : v };
    }),
  }));
  mapping.default_type = $("#coll-default", el).value;
  mapping.collectible = $$("#coll-collectible input:checked", el).map((i) => i.value);
  if (!mapping.analyst) { toast("Map the analyst column first", "The contest is grouped by it", "err"); return; }
  try {
    const res = await api(`/api/workspaces/${state.ws.id}/collections/mapping`, { method: "PUT", body: { mapping } });
    $("#coll-preview", el).innerHTML = contestPreviewHtml(res.preview);
    toast("Saved", "Contest rebuilt from your rules");
    await loadReport(state.period, { quiet: true });
  } catch (e) { toast("Could not save", e.message, "err"); }
}


/* ------------------------------------------------------------------ bank reconciliation */
const REC_CAT = { transposition: "bad", investigate: "bad", unrecorded: "warn", outstanding_payment: "", deposit_in_transit: "", bank_fee: "warn", interest: "warn" };

function recSlots(r) {
  const slot = (side, title, hint) => {
    const f = r.files && r.files[side];
    return `<label class="dropzone rec-slot ${f ? "has" : ""}"><input type="file" data-side="${side}" accept=".csv,.tsv,.txt,.xlsx,.xlsm,.xls" hidden>
      <b>${f ? "✓ " : ""}${title}</b><span>${f ? esc(f.filename) : hint}</span><span class="btn btn-sm ${f ? "" : "btn-primary"}">${f ? "Replace" : "Choose file"}</span></label>`;
  };
  return `<div class="rec-slots">${slot("bank", "Bank statement", "CSV or Excel export from online banking")}${slot("gl", "GL cash account", "Cash account detail from your ledger")}</div>`;
}

function bindRecSlots(el) {
  $$("input[data-side]", el).forEach((i) => i.addEventListener("change", (e) => { if (e.target.files[0]) uploadFile(e.target.files[0], i.dataset.side); e.target.value = ""; }));
}

function renderRecOverview(el) {
  const r = state.report;
  if (r.missing && r.missing.length) {
    el.innerHTML = `<div class="card"><h3>${esc(r.narrative.headline)}</h3><p class="sub">Drop both files for ${esc(r.period_label)}. Lines are matched on amount and reference, amount and date, batched deposits and description.</p>${recSlots(r)}</div>`;
    bindRecSlots(el); return;
  }
  const st = r.statement, k = r.rec_kpis;
  const line = (label, v, cls = "") => `<tr class="${cls}"><td class="lft">${esc(label)}</td><td>${v === null || v === undefined ? "n/a" : money(v)}</td></tr>`;
  const diff = st.difference;
  el.innerHTML = `${subKpis(r)}
    <div class="grid-2">
      <div class="stack">
        <div class="card"><div class="card-head"><div><h3>Reconciliation statement</h3><p class="sub">${esc(r.period_label)} · bank ${esc(st.bank_closing_source || "")} · GL ${esc(st.gl_closing_source || "")}</p></div></div>
          <div class="table-wrap" style="box-shadow:none"><table class="t stmt"><tbody>
          ${line("Balance per bank statement", st.bank_closing, "sub")}${line("Add: deposits in transit", st.add_deposits_in_transit)}${line("Less: outstanding payments", st.less_outstanding_payments ? -st.less_outstanding_payments : 0)}
          ${line("Adjusted bank balance", st.adjusted_bank, "total")}
          <tr class="spacer"><td colspan="2"></td></tr>
          ${line("Balance per general ledger", st.gl_closing, "sub")}${line("Add: bank credits not in GL", st.add_bank_credits_not_in_gl)}${line("Less: bank charges not in GL", st.less_bank_charges_not_in_gl ? -st.less_bank_charges_not_in_gl : 0)}
          ${line("Adjusted GL balance", st.adjusted_gl, "total")}
          <tr class="grand ${diff && Math.abs(diff) > 0.004 ? "off" : "ok"}"><td class="lft">${diff && Math.abs(diff) > 0.004 ? "✕ Unexplained difference" : "✓ Reconciled"}</td><td>${money(diff)}</td></tr>
          </tbody></table></div>
          ${(st.notes || []).map((n) => `<p class="muted" style="font-size:12.5px">${esc(n)}</p>`).join("")}</div>
        <div class="card"><h3>How lines were matched</h3><p class="sub">${k.matched_count} of ${k.bank_count + k.gl_count} lines (${pct(k.match_rate)}) matched without manual work</p><div id="rec-rules"></div></div>
        <div class="card"><h3>Files</h3>${recSlots(r)}</div>
      </div>
      <div class="stack">
        <div class="card"><div class="score-wrap">${ring(r.score.value)}<div><div class="score-grade">${esc(r.score.grade)}</div><div class="muted" style="font-size:12.5px">Reconciliation confidence</div></div></div>
          <div class="bars">${r.score.components.map((c) => `<div class="bar-row"><span>${esc(c.label)}</span><span class="muted num">${Math.round(c.score * c.weight)}/${c.weight}</span><div class="track"><div class="fill" style="width:${Math.round(c.score * 100)}%"></div></div></div>`).join("")}</div></div>
        ${narrativeCard(r)}
        <div class="card"><div class="card-head"><div><h3>Reconciling items</h3><p class="sub">${r.unmatched_bank.length + r.unmatched_gl.length} items explain the gap between bank and GL</p></div><button class="btn btn-sm" data-goto="recitems">Review</button></div>
          <ul class="attn">${r.unmatched_bank.concat(r.unmatched_gl).slice(0, 8).map((x) => `<li><div><b>${esc(x.description)}</b><div class="muted">${esc(x.date)} · ${esc(x.id.startsWith("B") ? "bank" : "GL")} · ${esc(x.note || "")}</div></div><div style="text-align:right"><div class="num">${money(x.amount)}</div><span class="chip ${REC_CAT[x.category_key] || ""}">${esc(x.category)}</span></div></li>`).join("")}</ul></div>
      </div>
    </div>`;
  const labels = { exact: "Amount + reference", amount_date: "Amount + date", many_to_one: "Batched deposits", fuzzy: "Description" };
  barChart($("#rec-rules", el), { labels: Object.keys(k.by_rule).map((x) => labels[x] || x), series: [{ label: "Matches", values: Object.values(k.by_rule) }], format: "count", title: "Matches by rule" });
  bindRecSlots(el);
  bindOverviewActions(el);
}

function renderRecItems(el) {
  const r = state.report;
  if (r.missing && r.missing.length) return renderRecOverview(el);
  const card = (x, side) => `<article class="item ${x.review && x.review.text ? "done" : ""}">
    <div><div class="item-title"><b>${esc(x.description)}</b><span class="num" style="margin-left:auto;font-weight:640">${money(x.amount)}</span></div>
      <div class="chips"><span class="chip">${side}</span><span class="chip ${REC_CAT[x.category_key] || ""}">${esc(x.category)}</span>${x.stale ? '<span class="chip bad">Stale</span>' : ""}</div>
      <div class="muted" style="margin-top:8px;font-size:13px">${esc(x.date)}${x.ref ? ` · ref <code>${esc(x.ref)}</code>` : ""} · ${x.age_days} days old · ${esc(x.note || "")}</div></div>
    ${noteBox({ code: x.id, note: x.review || {} }, "Review note: e.g. cleared 3 Dec, journal JE-1182 posted for fees")}</article>`;
  el.innerHTML = `<div class="stack">
    <div><h3 class="sec">In the bank, not in the GL <span class="muted">(${r.unmatched_bank.length})</span></h3><div class="items">${r.unmatched_bank.map((x) => card(x, "Bank")).join("") || '<div class="empty-state"><b>Nothing to book</b>Every bank line is in the GL.</div>'}</div></div>
    <div><h3 class="sec">In the GL, not yet in the bank <span class="muted">(${r.unmatched_gl.length})</span></h3><div class="items">${r.unmatched_gl.map((x) => card(x, "GL")).join("") || '<div class="empty-state"><b>All cleared</b>Every GL line has cleared the bank.</div>'}</div></div></div>`;
  bindNotes(el);
}

function renderRecMatches(el) {
  const r = state.report;
  if (r.missing && r.missing.length) return renderRecOverview(el);
  const f = state.recRule || "all";
  const rows = r.matches.filter((m) => f === "all" || m.rule === f);
  const rules = [["all", "All"], ["exact", "Amount + reference"], ["amount_date", "Amount + date"], ["many_to_one", "Batched"], ["fuzzy", "Description"]];
  el.innerHTML = `<div class="toolbar"><div class="seg" role="group" aria-label="Rule">${rules.map(([k, l]) => `<button data-rule="${k}" aria-pressed="${f === k}">${l}</button>`).join("")}</div><span class="muted">${rows.length} matches</span></div>
    <div class="table-wrap" style="max-height:70vh"><table class="t"><thead><tr><th>Rule</th><th>Confidence</th><th class="lft">Bank</th><th class="lft">GL</th><th>Days apart</th><th>Amount</th></tr></thead><tbody>
    ${rows.map((m) => `<tr><td class="lft">${esc(m.rule_label)}</td><td>${pct(m.confidence)}</td>
      <td class="lft">${m.bank.map((b) => `${esc(b.date)} · ${esc(b.description)}`).join("<br>")}</td>
      <td class="lft">${m.gl.map((g) => `${esc(g.date)} · ${esc(g.description)}`).join("<br>")}</td><td>${m.days_apart}</td><td>${money(m.amount)}</td></tr>`).join("")}
    </tbody></table></div>`;
  $$("[data-rule]", el).forEach((b) => b.addEventListener("click", () => { state.recRule = b.dataset.rule; renderRecMatches(el); }));
}

/* ------------------------------------------------------------------ actions */
async function uploadFile(file, side = null) {
  if (!state.ws) { toast("Create or open a workspace first", "", "err"); return; }
  const fd = new FormData(); fd.append("file", file);
  if (side) fd.append("side", side);
  toast("Reading " + file.name + "…");
  try {
    const res = await api(`/api/workspaces/${state.ws.id}/upload`, { method: "POST", body: fd });
    if (res.kind === "bank_rec") {
      toast(`Loaded ${res.side === "bank" ? "bank statement" : "GL cash"} · ${res.rows} lines`, res.missing.length ? `Now add the ${res.missing[0] === "bank" ? "bank statement" : "GL cash export"}` : "Reconciling…");
      await loadWorkspaces(); await openWorkspace(state.ws.id, res.periods[0], "overview"); return;
    }
    if (res.kind === "custom") {
      const inf = res.info || {};
      toast(`Loaded ${periodLabel(res.periods[0])} · ${res.rows} rows`, [inf.title, inf.as_of ? "as of " + inf.as_of : "", res.detected].filter(Boolean).join(" · "));
      (res.warnings || []).forEach((w) => toast("Import note", w));
      await loadWorkspaces(); await openWorkspace(state.ws.id, res.periods[0], res.has_recipe ? "overview" : "setup"); return;
    }
    if (res.kind === "collections") {
      toast(`Loaded ${periodLabel(res.periods[0])} · ${res.rows} rows`, "Snapshot added to the contest");
      (res.warnings || []).forEach((w) => toast("Import note", w));
      await loadWorkspaces(); await openWorkspace(state.ws.id, res.periods[0], "overview"); return;
    }
    const cm = res.column_map || {};
    if (res.detected) toast(`Recognised a ${KIND_LABEL[res.kind].toLowerCase()} file`, res.kind === "ledger" ? "Building the month-end pack" : "Building aging, risk and forecast views");
    toast(`Loaded ${res.periods.length > 1 ? res.periods.length + " months" : periodLabel(res.periods[0])} · ${res.rows} rows`,
      `Detected ${Object.entries(cm).map(([k, v]) => `${k.replace("_", " ")} = "${v}"`).slice(0, 4).join(", ")}`);
    if ((res.unmapped_accounts || []).length) toast(`${res.unmapped_accounts.length} account(s) need mapping`, "Open Enhance → Account mapping", "err");
    (res.notes || []).slice(0, 2).forEach((n) => toast("Read the file", n));
    (res.warnings || []).forEach((w) => toast("Import note", w));
    await loadWorkspaces();
    await openWorkspace(state.ws.id, res.periods[res.periods.length - 1], res.kind === "custom" && !res.has_recipe ? "setup" : "overview");
  } catch (e) { toast("Upload failed", e.message, "err"); }
}

async function loadDemo() {
  try {
    toast("Loading demo company…", "Close pack, AR, AP, bank rec, an aging report and a collections contest");
    const [ws] = await Promise.all(["ledger", "ar", "ap", "custom", "bank_rec", "collections"].map((k) => api("/api/demo?kind=" + k, { method: "POST" })));
    await loadWorkspaces();
    toast("Demo loaded", "Six reports with a few month-end surprises to find");
    await openHome();
    return ws;
  } catch (e) { toast("Could not load demo", e.message, "err"); }
}

function newWorkspace() {
  const dlg = $("#modal-new"); $("#form-new").reset(); dlg.showModal();
}

function toggleTheme() {
  const root = document.documentElement;
  const dark = root.getAttribute("data-theme") ? root.getAttribute("data-theme") === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  const next = dark ? "light" : "dark";
  root.setAttribute("data-theme", next); localStorage.setItem("cl-theme", next);
  if (state.report && state.tab === "overview") renderTab();
}

function stepPeriod(d) {
  if (!state.report) return;
  const ps = state.report.periods, i = ps.indexOf(state.period) + d;
  if (i >= 0 && i < ps.length) loadReport(ps[i]);
}

/* ------------------------------------------------------------------ command palette */
let palItems = [], palSel = 0;
function paletteCommands() {
  const cmds = [];
  const tabs = TAB_SETS[kindOf()];
  if (state.report) {
    tabs.forEach(([t, l]) => cmds.push({ label: "Go to " + l, hint: "Tab", run: () => selectTab(t) }));
    state.report.periods.slice().reverse().forEach((p) => cmds.push({ label: "Open " + periodLabel(p), hint: "Period", run: () => loadReport(p) }));
    cmds.push({ label: "Export Excel close pack", hint: "Export", run: () => (location.href = $("#exp-xlsx").href) });
    cmds.push({ label: "Open printable report", hint: "Export", run: () => window.open($("#exp-html").href, "_blank") });
    cmds.push({ label: "Copy commentary", hint: "Export", run: copyNarrative });
    (state.report.accounts || []).forEach((a) => cmds.push({ label: `${a.code} ${a.name}`, hint: "Account", run: () => { state.acctQuery = a.code; selectTab("accounts"); } }));
    (state.report.counterparties || []).forEach((p) => cmds.push({ label: p.name, hint: state.report.vocab.party, run: () => { state.partyQuery = p.name; selectTab("parties"); } }));
    cmds.push({ label: "Ask your data…", hint: "/", run: () => openChat() });
    cmds.push({ label: "Open detailed memo", hint: "AI", run: openMemo });
  }
  if (state.ws) cmds.push({ label: "Upload a month", hint: "U", run: () => $("#file-upload").click() });
  state.workspaces.forEach((w) => cmds.push({ label: "Switch to " + w.name, hint: "Workspace", run: () => openWorkspace(w.id) }));
  cmds.push({ label: "Command centre", hint: "Home", run: openHome });
  cmds.push({ label: "New workspace", hint: "Action", run: newWorkspace });
  cmds.push({ label: "Load demo company", hint: "Action", run: loadDemo });
  cmds.push({ label: "Toggle dark mode", hint: "Theme", run: toggleTheme });
  return cmds;
}
function openPalette() {
  const dlg = $("#palette"); palItems = paletteCommands(); $("#palette-input").value = ""; drawPalette(); dlg.showModal(); $("#palette-input").focus();
}
function drawPalette() {
  const q = $("#palette-input").value.toLowerCase().trim();
  const items = palItems.filter((c) => !q || q.split(/\s+/).every((w) => c.label.toLowerCase().includes(w))).slice(0, 40);
  palSel = Math.min(palSel, Math.max(0, items.length - 1));
  $("#palette-list").innerHTML = items.map((c, i) => `<li role="option" data-i="${i}" aria-selected="${i === palSel}"><span>${esc(c.label)}</span><small>${esc(c.hint)}</small></li>`).join("") || '<li class="muted">No matches</li>';
  $("#palette-list")._items = items;
  $$("#palette-list li[data-i]").forEach((li) => li.addEventListener("click", () => runPal(+li.dataset.i)));
}
function runPal(i) { const it = $("#palette-list")._items[i]; $("#palette").close(); if (it) it.run(); }

/* ------------------------------------------------------------------ wiring */
function wire() {
  $("#btn-demo").addEventListener("click", loadDemo);
  $("#btn-demo-hero").addEventListener("click", loadDemo);
  $("#btn-new-ws").addEventListener("click", newWorkspace);
  $("#btn-new-hero").addEventListener("click", newWorkspace);
  $("#btn-theme").addEventListener("click", toggleTheme);
  $("#btn-palette").addEventListener("click", openPalette);
  $("#form-new").addEventListener("submit", async (e) => {
    if (e.submitter && e.submitter.value === "cancel") return;
    const fd = new FormData(e.target), name = fd.get("name"), kind = fd.get("kind") || null;
    try { const ws = await api("/api/workspaces", { method: "POST", body: { name, kind } }); await loadWorkspaces(); await openWorkspace(ws.id); }
    catch (err) { toast("Could not create workspace", err.message, "err"); }
  });
  $("#nav-home").addEventListener("click", (e) => { e.preventDefault(); openHome(); });
  $("#brand-home").addEventListener("click", (e) => { e.preventDefault(); openHome(); });
  $("#btn-ask").addEventListener("click", () => ($("#chat").hidden ? openChat() : closeChat()));
  $("#chat-close").addEventListener("click", closeChat);
  $("#chat-form").addEventListener("submit", (e) => { e.preventDefault(); sendChat($("#chat-input").value); });
  $("#memo-close").addEventListener("click", () => $("#modal-memo").close());
  $("#memo-copy").addEventListener("click", async () => { await navigator.clipboard.writeText(memoText); toast("Memo copied", "Markdown, ready for email or Confluence"); });
  $("#memo-dl").addEventListener("click", () => {
    const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([memoText], { type: "text/markdown" }));
    a.download = `${(state.ws.name || "report").replace(/[^A-Za-z0-9]+/g, "_")}_${state.period}_memo.md`; a.click();
  });
  $("#period-select").addEventListener("change", (e) => loadReport(e.target.value));
  $("#prev-period").addEventListener("click", () => stepPeriod(-1));
  $("#next-period").addEventListener("click", () => stepPeriod(1));
  ["#file-upload", "#file-empty"].forEach((s) => $(s).addEventListener("change", (e) => { if (e.target.files[0]) uploadFile(e.target.files[0]); e.target.value = ""; }));

  const menu = $("#export-menu"), mb = $("#btn-export");
  mb.addEventListener("click", (e) => { e.stopPropagation(); menu.hidden = !menu.hidden; mb.setAttribute("aria-expanded", !menu.hidden); });
  document.addEventListener("click", () => { menu.hidden = true; mb.setAttribute("aria-expanded", "false"); });
  $("#exp-copy").addEventListener("click", copyNarrative);

  // drag & drop anywhere
  let depth = 0; const ov = $("#drop-overlay");
  addEventListener("dragenter", (e) => { if (!state.ws || !e.dataTransfer.types.includes("Files")) return; depth++; ov.hidden = false; });
  addEventListener("dragleave", () => { if (--depth <= 0) { depth = 0; ov.hidden = true; } });
  addEventListener("dragover", (e) => e.preventDefault());
  addEventListener("drop", (e) => { e.preventDefault(); depth = 0; ov.hidden = true; const f = e.dataTransfer.files[0]; if (f) uploadFile(f); });

  // palette keys
  $("#palette-input").addEventListener("input", () => { palSel = 0; drawPalette(); });
  $("#palette-input").addEventListener("keydown", (e) => {
    const n = ($("#palette-list")._items || []).length;
    if (e.key === "ArrowDown") { palSel = (palSel + 1) % Math.max(n, 1); drawPalette(); e.preventDefault(); }
    if (e.key === "ArrowUp") { palSel = (palSel - 1 + n) % Math.max(n, 1); drawPalette(); e.preventDefault(); }
    if (e.key === "Enter") { runPal(palSel); e.preventDefault(); }
  });

  addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); $("#palette").open ? $("#palette").close() : openPalette(); return; }
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "j") { e.preventDefault(); $("#chat").hidden ? openChat() : closeChat(); return; }
    if (e.key === "Escape" && !$("#chat").hidden && !e.target.closest("dialog")) { closeChat(); return; }
    if (e.target.closest("input, textarea, select, dialog")) return;
    if (e.key === "[") stepPeriod(-1);
    if (e.key === "]") stepPeriod(1);
    if (e.key.toLowerCase() === "u" && state.ws) $("#file-upload").click();
    if (e.key === "/" && state.report && state.view === "report") { e.preventDefault(); openChat(); }
    const tb = $$("#tabs [role=tab]");
    if (/^[1-9]$/.test(e.key) && state.report && state.view === "report" && tb[+e.key - 1]) selectTab(tb[+e.key - 1].dataset.tab);
  });
  addEventListener("resize", debounce(moveInk, 100));
}

async function init() {
  wire();
  try { state.meta = await api("/api/meta"); await loadWorkspaces(); }
  catch (e) { toast("Cannot reach the CloseLoop server", e.message, "err"); return; }
  const h = parseHash();
  if (h) { state.tab = h.tab; await openWorkspace(h.ws, h.period, h.tab); }
  else if (state.workspaces.length) await openHome();
  else showView("welcome");
}
init();
