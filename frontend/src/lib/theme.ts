import { create } from "zustand";

type Theme = "light" | "dark";
/* topN: how many rows every "top N" chart and list shows (null = each chart's own default) */
type UI = { theme: Theme; rail: boolean; topN: number | null; toggleTheme: () => void; setRail: (r: boolean) => void;
  setTopN: (n: number | null) => void };
const savedTop = Number(localStorage.getItem("cl-topn") || "");

const root = document.documentElement;
export const useUI = create<UI>((set, get) => ({
  theme: (root.getAttribute("data-theme") as Theme) || "light",
  rail: root.getAttribute("data-nav") === "rail",
  topN: savedTop > 0 ? savedTop : null,
  setTopN: (n) => {
    const v = n && n > 0 ? Math.min(Math.round(n), 500) : null;
    if (v) localStorage.setItem("cl-topn", String(v)); else localStorage.removeItem("cl-topn");
    set({ topN: v });
  },
  toggleTheme: () => {
    const next: Theme = get().theme === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    localStorage.setItem("cl-theme", next);
    set({ theme: next });
  },
  setRail: (rail) => {
    root.setAttribute("data-nav", rail ? "rail" : "full");
    localStorage.setItem("cl-nav", rail ? "rail" : "full");
    set({ rail });
  },
}));

/* Read a CSS custom property (theme tokens live in index.css). */
export function cssVar(name: string): string {
  return getComputedStyle(root).getPropertyValue(name).trim();
}
