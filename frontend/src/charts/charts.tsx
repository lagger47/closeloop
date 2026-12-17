import { useCallback, useMemo } from "react";
import { EChart, baseTooltip, type ChartTheme } from "./EChart";
import { useUI } from "../lib/theme";
import { money, C, SERIES, bucketColor, orderBuckets, BUCKET_ORDER, type MoneyOpts } from "../lib/format";

type Fmt = (v: number, o?: MoneyOpts) => string;
const esc = (s: unknown) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c] as string));

export function Empty({ children = "No data." }: { children?: React.ReactNode }) {
  return <p className="muted text-sm py-2">{children}</p>;
}

/* ---------------------------------------------------------------- ranking bars (one series, one hue) */
export function HBars({ rows, value = "open", label = "name", fmt = money, color = C.ar, top = 12, onPick }: {
  rows: any[]; value?: string; label?: string; fmt?: Fmt; color?: string; top?: number; onPick?: (row: any) => void;
}) {
  const n = useUI((s) => s.topN) ?? top;
  const data = useMemo(() => (rows || []).slice(0, n), [rows, n]);
  const option = useCallback((t: ChartTheme) => {
    const names = data.map((r) => String(r[label] ?? "—"));
    return {
      grid: { left: 168, right: 74, top: 4, bottom: 4 },
      tooltip: { ...baseTooltip(t), trigger: "item",
        formatter: (p: any) => `${esc(names[p.dataIndex])}: <b>${esc(fmt(data[p.dataIndex][value] || 0, { precise: true }))}</b>${onPick ? "<br/><span style='opacity:.7'>click for detail</span>" : ""}` },
      xAxis: { type: "value", show: false, max: (v: any) => Math.max(v.max, 0) || 1 },
      yAxis: { type: "category", inverse: true, data: names, axisLine: { show: false }, axisTick: { show: false },
        axisLabel: { color: t.text, fontSize: 12, width: 156, overflow: "truncate", margin: 10 },
        triggerEvent: !!onPick },
      series: [{
        type: "bar", barWidth: 14, data: data.map((r) => Math.abs(r[value] || 0)),
        itemStyle: { color, borderRadius: [0, 4, 4, 0] },
        showBackground: true, backgroundStyle: { color: t.grid, borderRadius: 4 },
        label: { show: true, position: "right", color: t.muted, fontSize: 12,
          formatter: (p: any) => fmt(data[p.dataIndex][value] || 0, { compact: true }) },
        cursor: onPick ? "pointer" : "default",
      }],
    };
  }, [data, value, label, fmt, color, onPick]);
  if (!data.length) return <Empty />;
  return <EChart option={option} height={data.length * 30 + 12} className="chart-hbars"
    onClick={onPick ? (p) => {
      const i = p.componentType === "yAxis" ? data.findIndex((r) => String(r[label]) === p.value) : p.dataIndex;
      if (i >= 0) onPick(data[i]);
    } : undefined} />;
}

/* ---------------------------------------------------------------- signed change (diverging) */
export function DivBars({ rows, value = "delta", label = "name", fmt = money, goodDown = false, top = 12 }: {
  rows: any[]; value?: string; label?: string; fmt?: Fmt; goodDown?: boolean; top?: number;
}) {
  const n = useUI((s) => s.topN) ?? top;
  const data = useMemo(() => (rows || []).slice(0, n), [rows, n]);
  const option = useCallback((t: ChartTheme) => {
    const good = "#0f9d58", bad = "#d93025";
    const col = (d: number) => (d === 0 ? t.grid : (goodDown ? d < 0 : d > 0) ? good : bad);
    const sign = (d: number) => (d >= 0 ? "+" : "−");
    return {
      grid: { left: 168, right: 70, top: 4, bottom: 4 },
      tooltip: { ...baseTooltip(t), trigger: "item",
        formatter: (p: any) => { const d = data[p.dataIndex][value] || 0; return `${esc(data[p.dataIndex][label])}: <b>${sign(d)}${esc(fmt(Math.abs(d), { precise: true }))}</b>`; } },
      xAxis: { type: "value", show: false },
      yAxis: { type: "category", inverse: true, data: data.map((r) => String(r[label])),
        axisLine: { show: true, lineStyle: { color: t.grid } }, axisTick: { show: false },
        axisLabel: { color: t.text, fontSize: 12, width: 156, overflow: "truncate", margin: 10 } },
      series: [{ type: "bar", barWidth: 14,
        data: data.map((r) => ({ value: r[value] || 0, itemStyle: { color: col(r[value] || 0), borderRadius: 4 } })),
        label: { show: true, position: "right", fontSize: 12,
          formatter: (p: any) => `${sign(p.value)}${fmt(Math.abs(p.value), { compact: true })}`,
          color: t.muted } }],
    };
  }, [data, value, label, fmt, goodDown]);
  if (!data.length) return <Empty>No change to show.</Empty>;
  return <EChart option={option} height={data.length * 30 + 12} />;
}

/* ---------------------------------------------------------------- lines over days */
export type Series = { key: string; label: string; color?: string; dash?: boolean; note?: (p: any) => string };
export function LineChart({ points, series, dated = false, height = 240, onPick, fmt = money }: {
  points: any[]; series: Series[]; dated?: boolean; height?: number; onPick?: (p: any, i: number) => void; fmt?: Fmt;
}) {
  const option = useCallback((t: ChartTheme) => {
    const useTime = dated && points.length > 1 && points.every((p) => !Number.isNaN(Date.parse(p.date)));
    return {
      grid: { left: 58, right: 18, top: 34, bottom: 26 },
      legend: { top: 0, left: 0, icon: "roundRect", itemWidth: 14, itemHeight: 4, itemGap: 26, textStyle: { color: t.muted, fontSize: 12 } },
      tooltip: { ...baseTooltip(t), trigger: "axis", axisPointer: { type: "line", lineStyle: { color: t.muted } },
        formatter: (ps: any[]) => {
          if (!ps.length) return "";
          const i = ps[0].dataIndex, p = points[i];
          const lines = series.map((s, si) => {
            const v = p[s.key];
            if (v == null) return "";
            const note = s.note ? s.note(p) : "";
            return `<div><span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:${s.color || SERIES[si]};margin-right:6px"></span>${esc(s.label)}: <b>${esc(fmt(v, { precise: true }))}</b>${note ? `<div style="opacity:.75;max-width:260px;white-space:normal">${esc(note)}</div>` : ""}</div>`;
          }).join("");
          return `<div style="font-weight:600;margin-bottom:2px">${esc(p.date)}</div>${lines}${onPick ? "<div style='opacity:.6'>click for the day</div>" : ""}`;
        } },
      xAxis: useTime
        ? { type: "time", axisLine: { lineStyle: { color: t.grid } }, axisTick: { show: false },
            axisLabel: { color: t.muted, fontSize: 11, hideOverlap: true, formatter: "{MM}-{dd}" }, splitLine: { show: false } }
        : { type: "category", data: points.map((p) => (p.date || "").slice(5)), boundaryGap: false,
            axisLine: { lineStyle: { color: t.grid } }, axisTick: { show: false },
            axisLabel: { color: t.muted, fontSize: 11, hideOverlap: true } },
      yAxis: { type: "value", splitNumber: 3, axisLabel: { color: t.muted, fontSize: 11, formatter: (v: number) => money(v, { compact: true }) },
        splitLine: { lineStyle: { color: t.grid } } },
      series: series.map((s, si) => ({
        name: s.label, type: "line", connectNulls: false, symbol: "circle", symbolSize: 6, showSymbol: points.length <= 40,
        lineStyle: { width: 2, type: s.dash ? "dashed" : "solid", color: s.color || SERIES[si] },
        itemStyle: { color: s.color || SERIES[si] },
        data: points.map((p) => (useTime ? [p.date, p[s.key] ?? null] : p[s.key] ?? null)),
      })),
    };
  }, [points, series, dated, onPick, fmt]);
  if (!points.length) return <Empty>No history yet.</Empty>;
  return <EChart option={option} height={height} onClick={onPick ? (p) => onPick(points[p.dataIndex], p.dataIndex) : undefined} />;
}

/* ---------------------------------------------------------------- daily collections stacked by bucket */
export function StackedDaily({ points, buckets, height = 240, onPick }: {
  points: any[]; buckets?: string[]; height?: number; onPick?: (p: any, i: number) => void;
}) {
  const option = useCallback((t: ChartTheme) => {
    const bks = orderBuckets(buckets && buckets.length ? buckets : BUCKET_ORDER);
    return {
      grid: { left: 58, right: 18, top: 34, bottom: 26 },
      legend: { top: 0, left: 0, icon: "roundRect", itemWidth: 10, itemHeight: 10, itemGap: 14, textStyle: { color: t.muted, fontSize: 12 } },
      tooltip: { ...baseTooltip(t), trigger: "axis", axisPointer: { type: "shadow" },
        formatter: (ps: any[]) => {
          const p = points[ps[0].dataIndex], bb = p.by_bucket || {};
          const rows = bks.filter((b) => bb[b]).map((b) => `<div><span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:${bucketColor(b)};margin-right:6px"></span>${esc(b)}: <b>${esc(money(bb[b], { precise: true }))}</b></div>`).join("");
          return `<div style="font-weight:600">${esc(p.date)}</div>${rows || "<div>No collections</div>"}`;
        } },
      xAxis: { type: "category", data: points.map((p) => (p.date || "").slice(5)), axisLine: { lineStyle: { color: t.grid } },
        axisTick: { show: false }, axisLabel: { color: t.muted, fontSize: 11, hideOverlap: true } },
      yAxis: { type: "value", splitNumber: 3, axisLabel: { color: t.muted, fontSize: 11, formatter: (v: number) => money(v, { compact: true }) },
        splitLine: { lineStyle: { color: t.grid } } },
      series: bks.map((b) => ({
        name: b, type: "bar", stack: "c", barMaxWidth: 28, itemStyle: { color: bucketColor(b), borderColor: t.surface, borderWidth: 1 },
        data: points.map((p) => (p.by_bucket || {})[b] || 0),
      })),
    };
  }, [points, buckets]);
  if (!points.length) return <Empty>No history yet.</Empty>;
  return <EChart option={option} height={height} onClick={onPick ? (p) => onPick(points[p.dataIndex], p.dataIndex) : undefined} />;
}

/* ---------------------------------------------------------------- AR movement waterfall */
export function Waterfall({ mv, onPick }: { mv: any; onPick?: () => void }) {
  const option = useCallback((t: ChartTheme) => {
    const op = mv.opening, coll = mv.collected, nn = mv.net_new, cl = mv.closing;
    const steps = [
      { lbl: "Opening AR", lo: 0, hi: op, txt: money(op, { compact: true }), color: C.ar },
      { lbl: "Collections", lo: Math.min(op, op - coll), hi: Math.max(op, op - coll), txt: "−" + money(coll, { compact: true }), color: C.collect },
      { lbl: "Net new & adj.", lo: Math.min(op - coll, cl), hi: Math.max(op - coll, cl), txt: (nn >= 0 ? "+" : "−") + money(Math.abs(nn), { compact: true }), color: C.netnew },
      { lbl: "Closing AR", lo: 0, hi: cl, txt: money(cl, { compact: true }), color: C.navy },
    ];
    return {
      grid: { left: 8, right: 8, top: 26, bottom: 28 },
      tooltip: { ...baseTooltip(t), trigger: "item", formatter: (p: any) => `${esc(steps[p.dataIndex].lbl)}: <b>${esc(steps[p.dataIndex].txt)}</b><br/><span style="opacity:.7">click for the reconciliation</span>` },
      xAxis: { type: "category", data: steps.map((s) => s.lbl), axisLine: { lineStyle: { color: t.grid } }, axisTick: { show: false },
        axisLabel: { color: t.text, fontSize: 12 } },
      yAxis: { type: "value", show: false, scale: false },
      series: [
        { type: "bar", stack: "w", silent: true, itemStyle: { color: "transparent" }, data: steps.map((s) => s.lo) },
        { type: "bar", stack: "w", barWidth: "52%", data: steps.map((s) => ({ value: Math.max(s.hi - s.lo, 0), itemStyle: { color: s.color, borderRadius: 3 } })),
          label: { show: true, position: "top", color: t.text, fontWeight: 600, fontSize: 12, formatter: (p: any) => steps[p.dataIndex].txt } },
      ],
    };
  }, [mv]);
  return <EChart option={option} height={240} onClick={onPick ? () => onPick() : undefined} label="AR movement waterfall" />;
}

/* ---------------------------------------------------------------- one bar split into segments (HTML) */
export function SplitBar({ items, colorFn = bucketColor }: { items: { label: string; amount: number }[]; colorFn?: (l: string) => string }) {
  const list = (items || []).filter((a) => a && Math.abs(a.amount) > 0);
  if (!list.length) return <Empty>Nothing to show.</Empty>;
  const total = list.reduce((a, b) => a + Math.abs(b.amount), 0) || 1;
  return (
    <div>
      <div className="flex h-4 w-full overflow-hidden rounded-md gap-[2px]">
        {list.map((a) => (
          <span key={a.label} style={{ flex: `${Math.abs(a.amount)} 0 0`, background: colorFn(a.label) }}
            title={`${a.label}: ${money(a.amount, { precise: true })}`} />
        ))}
      </div>
      <div className="mt-2.5 flex flex-wrap gap-x-4 gap-y-1 text-xs text-[var(--muted)]">
        {list.map((a) => (
          <span key={a.label} className="inline-flex items-center gap-1.5">
            <i className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: colorFn(a.label) }} />
            {a.label} · {money(a.amount, { compact: true })} ({((Math.abs(a.amount) / total) * 100).toFixed(0)}%)
          </span>
        ))}
      </div>
    </div>
  );
}
export function AgingBar({ aging }: { aging: { label: string; amount: number }[] }) {
  const order = orderBuckets((aging || []).map((a) => a.label));
  return <SplitBar items={order.map((l) => aging.find((a) => a.label === l)!)} />;
}

/* ---------------------------------------------------------------- attainment ring & bars */
export function Ring({ value, label, sub, size = 112 }: { value: number; label?: string; sub?: string; size?: number }) {
  const r = (size - 16) / 2, c = 2 * Math.PI * r, v = Math.max(0, value || 0);
  const col = v >= 1 ? "var(--good)" : v >= 0.7 ? "#e08a00" : "var(--bad)";
  return (
    <div className="flex flex-col items-center gap-1 text-center">
      <svg viewBox={`0 0 ${size} ${size}`} width={size} height={size}>
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--grid)" strokeWidth={10} />
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke={col} strokeWidth={10} strokeLinecap="round"
          strokeDasharray={`${(Math.min(1, v) * c).toFixed(1)} ${c.toFixed(1)}`} transform={`rotate(-90 ${size / 2} ${size / 2})`} />
        <text x="50%" y="50%" textAnchor="middle" dy="0.34em" className="fill-[var(--ink)] text-xl font-semibold">{(v * 100).toFixed(0)}%</text>
      </svg>
      {label && <b className="text-sm">{label}</b>}
      {sub && <span className="text-xs text-[var(--muted)]">{sub}</span>}
    </div>
  );
}
export function RateBar({ value }: { value: number | null | undefined }) {
  if (value == null) return <span>—</span>;
  const v = Math.max(0, value), w = Math.min(100, v * 100);
  return (
    <span className="rate inline-flex items-center gap-2 min-w-[150px]">
      <span className="h-2 w-24 rounded-full bg-[var(--grid)] overflow-hidden"><span className="block h-full rounded-full" style={{ width: `${w}%`, background: C.collect }} /></span>
      <b className="tabular-nums">{(v * 100).toFixed(1)}%</b>
    </span>
  );
}
export function AttBar({ value }: { value: number | null | undefined }) {
  if (value == null) return <span>—</span>;
  const v = Math.max(0, value), w = Math.min(100, v * 100);
  const col = v >= 1 ? "var(--good)" : v >= 0.7 ? "#e08a00" : "var(--bad)";
  return (
    <span className="inline-flex items-center gap-2 min-w-[120px]">
      <span className="h-2 w-20 rounded-full bg-[var(--grid)] overflow-hidden"><span className="block h-full rounded-full" style={{ width: `${w}%`, background: col }} /></span>
      <span className="tabular-nums text-xs">{(v * 100).toFixed(0)}%</span>
    </span>
  );
}

/* ---------------------------------------------------------------- ranked bars split into parts
   (e.g. plants' open disputes by reason, customers' past due by aging bucket). One bar per row, its
   segments in fixed part order; the total is written at the end of the bar, larger segments carry
   their own value, and the tooltip lists every part. Parts beyond the palette fold into "Other". */
export type Part = { key: string; label: string; color?: string };
export function StackedHBars({ rows, parts, label = "name", fmt = money, top = 10, onPick, totalKey }: {
  rows: any[]; parts: Part[]; label?: string; fmt?: Fmt; top?: number; onPick?: (row: any) => void; totalKey?: string;
}) {
  const n = useUI((s) => s.topN) ?? top;
  const data = useMemo(() => (rows || []).slice(0, n), [rows, n]);
  const option = useCallback((t: ChartTheme) => {
    const names = data.map((r) => String(r[label] ?? "—"));
    const total = (r: any) => (totalKey ? r[totalKey] || 0 : parts.reduce((s, p) => s + Math.max(0, r[p.key] || 0), 0));
    const max = Math.max(1, ...data.map(total));
    return {
      grid: { left: 168, right: 80, top: 34, bottom: 4 },
      legend: { top: 0, left: 0, icon: "roundRect", itemWidth: 10, itemHeight: 10, itemGap: 28,
        textStyle: { color: t.muted, fontSize: 12 }, data: parts.map((p) => p.label) },
      tooltip: { ...baseTooltip(t), trigger: "axis", axisPointer: { type: "shadow", shadowStyle: { color: "rgba(127,127,127,.08)" } },
        formatter: (ps: any[]) => {
          const r = data[ps[0].dataIndex];
          const lines = parts.map((p, i) => Math.abs(r[p.key] || 0) <= 0.004 ? "" :
            `<div><span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:${p.color || SERIES[i % SERIES.length]};margin-right:6px"></span>${esc(p.label)}: <b>${esc(fmt(r[p.key], { precise: true }))}</b></div>`).join("");
          return `<div style="font-weight:600;margin-bottom:2px">${esc(r[label])} · ${esc(fmt(total(r), { precise: true }))}</div>${lines}${onPick ? "<div style='opacity:.6'>click for detail</div>" : ""}`;
        } },
      xAxis: { type: "value", show: false, max },
      yAxis: { type: "category", inverse: true, data: names, axisLine: { show: false }, axisTick: { show: false },
        axisLabel: { color: t.text, fontSize: 12, width: 156, overflow: "truncate", margin: 10 }, triggerEvent: !!onPick },
      series: [
        ...parts.map((p, i) => ({
          name: p.label, type: "bar", stack: "s", barWidth: 16, cursor: onPick ? "pointer" : "default",
          itemStyle: { color: p.color || SERIES[i % SERIES.length], borderColor: t.surface, borderWidth: 1 },
          data: data.map((r) => Math.max(0, r[p.key] || 0)),
          label: { show: true, position: "inside", color: "#fff", fontSize: 11,
            formatter: (q: any) => (q.value / max > 0.12 ? fmt(q.value, { compact: true }) : "") },
        })),
        { name: "__total", type: "bar", stack: "s", barWidth: 16, data: data.map(() => 0), tooltip: { show: false },
          label: { show: true, position: "right", color: t.muted, fontSize: 12,
            formatter: (q: any) => fmt(total(data[q.dataIndex]), { compact: true }) } },
      ],
    };
  }, [data, parts, label, fmt, onPick, totalKey]);
  if (!data.length) return <Empty />;
  return <EChart option={option} height={data.length * 32 + 46} className="chart-stacked"
    onClick={onPick ? (p) => {
      const i = p.componentType === "yAxis" ? data.findIndex((r) => String(r[label]) === p.value) : p.dataIndex;
      if (i >= 0) onPick(data[i]);
    } : undefined} />;
}
