import { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { BarChart, LineChart, CustomChart } from "echarts/charts";
import { GridComponent, TooltipComponent, LegendComponent, MarkLineComponent } from "echarts/components";
import { SVGRenderer } from "echarts/renderers";
import { useUI, cssVar } from "../lib/theme";

echarts.use([BarChart, LineChart, CustomChart, GridComponent, TooltipComponent, LegendComponent, MarkLineComponent, SVGRenderer]);

export type ChartTheme = { text: string; muted: string; grid: string; surface: string; tooltipBg: string; tooltipText: string };
export function chartTheme(): ChartTheme {
  return {
    text: cssVar("--ink") || "#1f2328", muted: cssVar("--muted") || "#6b7280", grid: cssVar("--grid") || "#e5e7eb",
    surface: cssVar("--surface") || "#fff", tooltipBg: cssVar("--tooltip-bg") || "#111827",
    tooltipText: cssVar("--tooltip-ink") || "#f9fafb",
  };
}
export function baseTooltip(t: ChartTheme) {
  return {
    backgroundColor: t.tooltipBg, borderWidth: 0, padding: [6, 10],
    textStyle: { color: t.tooltipText, fontSize: 12, fontFamily: "inherit" },
    extraCssText: "border-radius:8px;box-shadow:0 6px 20px rgba(0,0,0,.18);",
  };
}

type Props = {
  option: (t: ChartTheme) => any;
  height: number;
  onClick?: (p: any) => void;
  className?: string;
  label?: string;
};

/* One ECharts instance per mount; options rebuild when the theme flips. SVG renderer keeps text crisp
   at any zoom and in screenshots. */
export function EChart({ option, height, onClick, className, label }: Props) {
  const el = useRef<HTMLDivElement>(null);
  const inst = useRef<echarts.ECharts | null>(null);
  const theme = useUI((s) => s.theme);
  const click = useRef(onClick);
  click.current = onClick;

  useEffect(() => {
    if (!el.current) return;
    const c = echarts.init(el.current, undefined, { renderer: "svg" });
    inst.current = c;
    c.on("click", (p) => click.current && click.current(p));
    const ro = new ResizeObserver(() => c.resize());
    ro.observe(el.current);
    return () => { ro.disconnect(); c.dispose(); inst.current = null; };
  }, []);

  useEffect(() => {
    const c = inst.current;
    if (!c) return;
    c.setOption({ animationDuration: 350, textStyle: { fontFamily: "inherit" }, ...option(chartTheme()) }, true);
    c.getZr().setCursorStyle("default");
  }, [option, theme]);

  return <div ref={el} className={className} style={{ height, width: "100%" }} role="img" aria-label={label}
    data-clickable={onClick ? "1" : undefined} />;
}
