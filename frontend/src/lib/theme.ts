import { create } from "zustand";

type Theme = "light" | "dark";
type UI = { theme: Theme; rail: boolean; toggleTheme: () => void; setRail: (r: boolean) => void };

const root = document.documentElement;
export const useUI = create<UI>((set, get) => ({
  theme: (root.getAttribute("data-theme") as Theme) || "light",
  rail: root.getAttribute("data-nav") === "rail",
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
