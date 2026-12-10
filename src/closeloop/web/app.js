/* CloseLoop web app — no framework, no build step. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
const SYMBOLS = { USD: "$", EUR: "€", GBP: "£", INR: "₹", JPY: "¥", AUD: "A$", CAD: "C$" };
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

const state = {
  meta: null, workspaces: [], ws: null, period: null, report: null, tab: "overview",
  pnlMode: "prior", fluxFilter: "open", acctQuery: "", mapFilter: "review", expanded: new Set(),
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
  if (f === "number") return v === null || v === undefined ? "–" : (opts.delta && v > 0 ? "+" : "") + v.toLocaleString("en-US", { maximumFractionDigits: 2 });
  return money(v, { compact: opts.compact, signed: opts.delta });
}
function tone(v, polarity) {
  if (v === null || v === undefined || !polarity || Math.abs(v) < 0.005) return "";
  return (v > 0) === (polarity > 0) ? "good" : "bad";
}
const arrow = (v) => (v > 0 ? "▲" : v < 0 ? "▼" : "");
const periodLabel = (p) => { const [y, m] = p.split("-"); return `${MONTHS[+m - 1]} ${y}`; };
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

function lineChart(el, { labels, series }) {
  const W = 640, H = 250, m = { l: 58, r: 14, t: 12, b: 28 };
  const all = series.flatMap((s) => s.values).filter((v) => v !== null && v !== undefined);
  if (!all.length) { el.innerHTML = '<p class="muted">Not enough history yet.</p>'; return; }
  const ticks = niceTicks(Math.min(0, ...all), Math.max(...all));
  const y0 = ticks[0], y1 = ticks[ticks.length - 1];
  const x = (i) => m.l + (labels.length === 1 ? (W - m.l - m.r) / 2 : (i * (W - m.l - m.r)) / (labels.length - 1));
  const y = (v) => m.t + (1 - (v - y0) / (y1 - y0)) * (H - m.t - m.b);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Trend chart of ${series.map((s) => s.label).join(", ")}"><g class="grid">`;
  ticks.forEach((t) => { svg += `<line x1="${m.l}" x2="${W - m.r}" y1="${y(t)}" y2="${y(t)}" class="${t === 0 ? "base" : ""}"/><text x="${m.l - 8}" y="${y(t) + 4}" text-anchor="end">${money(t, { compact: true })}</text>`; });
  svg += "</g>";
  const every = Math.ceil(labels.length / 7);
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
    showTip(`<b>${esc(labels[i])}</b>` + series.map((s) => `<div class="tt-row"><span><span class="sw" style="background:${s.color}"></span>${esc(s.label)}</span><b>${money(s.values[i])}</b></div>`).join(""), e.clientX, e.clientY);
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
function setHash() {
  if (!state.ws) { history.replaceState(null, "", "#"); return; }
  history.replaceState(null, "", `#/ws/${state.ws.id}/${state.period || ""}/${state.tab}`);
}
function parseHash() {
  const m = location.hash.match(/^#\/ws\/([^/]+)\/([^/]*)\/?([a-z]*)/);
  return m ? { ws: m[1], period: m[2] || null, tab: m[3] || "overview" } : null;
}

function showView(name) {
  ["welcome", "empty", "report"].forEach((v) => { $("#view-" + v).hidden = v !== name; });
}

async function loadWorkspaces() {
  state.workspaces = await api("/api/workspaces");
  renderSidebar();
}

function renderSidebar() {
  $("#ws-list").innerHTML = state.workspaces.map((w) => `
    <button class="ws-item" data-id="${w.id}" aria-current="${state.ws && state.ws.id === w.id}">
      <b>${esc(w.name)}</b><small>${w.n_periods ? `${w.n_periods} month${w.n_periods > 1 ? "s" : ""} · latest ${periodLabel(w.latest_period)}` : "No data yet"}</small>
    </button>`).join("") || '<p class="muted" style="padding:0 10px;font-size:12.5px">No workspaces yet.</p>';
  $$(".ws-item").forEach((b) => b.addEventListener("click", () => openWorkspace(b.dataset.id)));
}

async function openWorkspace(id, period = null, tab = null) {
  try { state.ws = await api(`/api/workspaces/${id}`); } catch { state.ws = null; showView("welcome"); setHash(); return; }
  state.expanded.clear();
  renderSidebar();
  $$('[data-bind="ws-name"]').forEach((e) => (e.textContent = state.ws.name));
  if (!state.ws.n_periods) { state.report = null; showView("empty"); setHash(); return; }
  if (tab) state.tab = tab;
  await loadReport(period || state.ws.latest_period);
}

async function loadReport(period, { quiet = false } = {}) {
  if (!quiet) { showView("report"); $("#p-" + state.tab).innerHTML = skeleton(); }
  try {
    state.report = await api(`/api/workspaces/${state.ws.id}/report?period=${encodeURIComponent(period)}`);
  } catch (e) {
    if (period !== state.ws.latest_period) return loadReport(state.ws.latest_period, { quiet });
    toast("Could not build report", e.message, "err"); return;
  }
  state.period = state.report.period;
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
  const open = r.flux.total - r.flux.explained;
  $("#cnt-flux").textContent = r.flux.total ? (open ? open : "✓") : "";
  $("#cnt-flux").className = "count" + (open ? " alert" : "");
  const unrev = r.anomalies.filter((a) => !a.note.text).length;
  $("#cnt-anom").textContent = r.anomalies.length ? (unrev || "✓") : "";
  $("#cnt-anom").className = "count" + (unrev ? " alert" : "");
  $("#exp-xlsx").href = `/api/workspaces/${state.ws.id}/export.xlsx?period=${r.period}`;
  $("#exp-html").href = `/api/workspaces/${state.ws.id}/export.html?period=${r.period}`;
}

function selectTab(tab) {
  state.tab = tab;
  $$("#tabs [role=tab]").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === tab));
  $$(".panel").forEach((p) => (p.hidden = p.dataset.panel !== tab));
  moveInk();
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
  const fn = { overview: renderOverview, pnl: renderPnl, flux: renderFlux, anomalies: renderAnomalies, accounts: renderAccounts, controls: renderControls, enhance: renderEnhance, history: renderHistory }[state.tab];
  $$("#tabs [role=tab]").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === state.tab));
  $$(".panel").forEach((p) => (p.hidden = p.dataset.panel !== state.tab));
  fn($("#p-" + state.tab));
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
          <div class="card-head"><div><h3>Commentary</h3><p class="sub">Drafted from the numbers. Every line traces to a figure.</p></div><button class="btn btn-sm" id="copy-nar">Copy</button></div>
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
function renderControls(el) {
  const r = state.report, sc = r.score;
  el.innerHTML = `<div class="grid-2e">
    <div class="card"><h3>Data quality checks</h3><p class="sub">Run automatically on every upload</p><ul class="checks">
      ${r.checks.map((c) => `<li><span class="status ${c.status}">${{ pass: "✓ PASS", fail: "✕ FAIL", warn: "! WARN", info: "i INFO" }[c.status]}</span><div><b>${esc(c.label)}</b><div class="muted">${esc(c.detail)}</div>
        ${c.items.length ? `<details><summary>${c.items.length} item${c.items.length > 1 ? "s" : ""}</summary><ul>${c.items.slice(0, 50).map((i) => `<li>${esc(i)}</li>`).join("")}</ul></details>` : ""}</div></li>`).join("")}
    </ul></div>
    <div class="stack">
      <div class="card"><div class="score-wrap">${ring(sc.value, 76)}<div><div class="score-grade">${esc(sc.grade)}</div><div class="muted" style="font-size:12.5px">Close confidence for ${esc(r.period_label)}</div></div></div></div>
      <div class="card"><h3>Close checklist</h3><p class="sub">Items marked <span class="tag">auto</span> tick themselves when the data supports it</p><ul class="checklist">
        ${r.checklist.map((c) => `<li><label><input type="checkbox" data-key="${c.key}" ${c.done ? "checked" : ""} ${c.auto ? "disabled" : ""}><span class="${c.done ? "done-lbl" : ""}">${esc(c.label)}</span></label>${c.auto ? '<span class="tag">auto</span>' : ""}</li>`).join("")}
      </ul></div>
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

/* ------------------------------------------------------------------ actions */
async function uploadFile(file) {
  if (!state.ws) { toast("Create or open a workspace first", "", "err"); return; }
  const fd = new FormData(); fd.append("file", file);
  toast("Reading " + file.name + "…");
  try {
    const res = await api(`/api/workspaces/${state.ws.id}/upload`, { method: "POST", body: fd });
    const cm = res.column_map;
    toast(`Loaded ${res.periods.length > 1 ? res.periods.length + " months" : periodLabel(res.periods[0])} · ${res.rows} rows`,
      `Detected ${Object.entries(cm).map(([k, v]) => `${k.replace("_", " ")} = "${v}"`).slice(0, 4).join(", ")}`);
    if (res.unmapped_accounts.length) toast(`${res.unmapped_accounts.length} account(s) need mapping`, "Open Enhance → Account mapping", "err");
    res.warnings.forEach((w) => toast("Import note", w));
    await loadWorkspaces();
    await openWorkspace(state.ws.id, res.periods[res.periods.length - 1], "overview");
  } catch (e) { toast("Upload failed", e.message, "err"); }
}

async function loadDemo() {
  try {
    const ws = await api("/api/demo", { method: "POST" });
    await loadWorkspaces();
    toast("Demo company loaded", "13 months with budget, plus a few month-end surprises to find");
    state.tab = "overview";
    await openWorkspace(ws.id);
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
  const tabs = $$("#tabs [role=tab]").map((b) => [b.dataset.tab, b.firstChild.textContent.trim()]);
  if (state.report) {
    tabs.forEach(([t, l]) => cmds.push({ label: "Go to " + l, hint: "Tab", run: () => selectTab(t) }));
    state.report.periods.slice().reverse().forEach((p) => cmds.push({ label: "Open " + periodLabel(p), hint: "Period", run: () => loadReport(p) }));
    cmds.push({ label: "Export Excel close pack", hint: "Export", run: () => (location.href = $("#exp-xlsx").href) });
    cmds.push({ label: "Open printable report", hint: "Export", run: () => window.open($("#exp-html").href, "_blank") });
    cmds.push({ label: "Copy commentary", hint: "Export", run: copyNarrative });
    state.report.accounts.forEach((a) => cmds.push({ label: `${a.code} ${a.name}`, hint: "Account", run: () => { state.acctQuery = a.code; selectTab("accounts"); } }));
  }
  if (state.ws) cmds.push({ label: "Upload a month", hint: "U", run: () => $("#file-upload").click() });
  state.workspaces.forEach((w) => cmds.push({ label: "Switch to " + w.name, hint: "Workspace", run: () => openWorkspace(w.id) }));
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
    const name = new FormData(e.target).get("name");
    try { const ws = await api("/api/workspaces", { method: "POST", body: { name } }); await loadWorkspaces(); await openWorkspace(ws.id); }
    catch (err) { toast("Could not create workspace", err.message, "err"); }
  });
  $$("#tabs [role=tab]").forEach((b) => b.addEventListener("click", () => selectTab(b.dataset.tab)));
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
    if (e.target.closest("input, textarea, select, dialog")) return;
    if (e.key === "[") stepPeriod(-1);
    if (e.key === "]") stepPeriod(1);
    if (e.key.toLowerCase() === "u" && state.ws) $("#file-upload").click();
    if (/^[1-8]$/.test(e.key) && state.report) selectTab($$("#tabs [role=tab]")[+e.key - 1].dataset.tab);
  });
  addEventListener("resize", debounce(moveInk, 100));
}

async function init() {
  wire();
  try { state.meta = await api("/api/meta"); await loadWorkspaces(); }
  catch (e) { toast("Cannot reach the CloseLoop server", e.message, "err"); return; }
  const h = parseHash();
  if (h) { state.tab = h.tab; await openWorkspace(h.ws, h.period, h.tab); }
  else if (state.workspaces.length) await openWorkspace(state.workspaces[0].id);
  else showView("welcome");
}
init();
