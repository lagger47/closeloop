import { cols } from "../components/DataGrid";

/* Column sets shared by Leaders, Breakdown, Collections, Disputes and the contest — same as the exports. */
export const COLS_GENERAL = cols([
  ["open", "Total AR"], ["open_vs_prior", "vs last day", "delta"], ["open_vs_start", "vs month start", "delta"],
  ["past_due", "Past due"], ["past_due_vs_prior", "vs last day", "delta"],
  ["collected", "Collected (day)"], ["collected_vs_prior", "vs last day", "delta"],
  ["collected_mtd", "Collected (MTD)"], ["collected_pastdue_mtd", "Collected past due (MTD)"],
  ["pastdue_collected_pct_mtd", "% of portfolio collected from past due (MTD)", "pct"],
  ["deductions_resolved_mtd", "Deductions resolved (MTD)"], ["ptp", "Set to pay"],
]);
export const COLS_DISPUTE = cols([
  ["deductions", "Deductions open"], ["deductions_vs_prior", "vs last day", "delta"],
  ["deductions_vs_start", "vs month start", "delta"],
  ["deductions_resolved", "Resolved (day)"], ["deductions_resolved_mtd", "Resolved (MTD)"],
  ["deductions_resolved_pct_mtd", "% of deductions resolved (MTD)", "pct"], ["customers", "Customers", "int"],
]);
export const COLS_COLLECT = cols([
  ["collected_mtd", "Collected (MTD)"], ["share_mtd", "Share of month", "pct"],
  ["collected_pastdue_mtd", "From past due (MTD)"], ["collected", "Collected (day)"],
  ["collected_vs_prior", "vs last day", "delta"], ["open", "Total AR now"], ["past_due", "Past due now"],
  ["pastdue_collected_pct_mtd", "% of portfolio collected from past due (MTD)", "pct"], ["ptp", "Promised to pay"],
]);
export const COLS_DISP_GROUP = cols([
  ["deductions_resolved_mtd", "Resolved (MTD)"], ["deductions_resolved", "Resolved (day)"],
  ["deductions", "Still open"], ["deductions_vs_prior", "Open vs last day", "delta"],
  ["deductions_vs_start", "Open vs month start", "delta"],
  ["deductions_resolved_pct_mtd", "% resolved (MTD)", "pct"], ["customers", "Customers", "int"],
]);
export const COLS_REASON_FULL = cols([
  ["deductions_resolved_mtd", "Resolved (MTD)"], ["deductions_resolved", "Resolved (day)"],
  ["deductions", "Still open"], ["items", "Open items", "int"],
  ["deductions_resolved_pct_mtd", "% resolved (MTD)", "pct"],
]);
export const COLS_METRICS = cols([
  ["open", "Total AR"], ["current", "Current"], ["past_due", "Past due"], ["pastdue_pct", "Past due %", "pct"],
  ["collected", "Collected (day)"], ["collected_pastdue", "Collected past due (day)"],
  ["collected_mtd", "Collected (MTD)"], ["collected_pastdue_mtd", "Collected past due (MTD)"],
  ["deductions", "Deductions open"], ["deductions_resolved", "Deductions resolved"],
  ["deductions_resolved_mtd", "Deductions resolved (MTD)"], ["credits", "Credit memos"],
  ["ptp", "Promised to pay"], ["accounts", "Open items", "int"], ["customers", "Customers", "int"],
]);
