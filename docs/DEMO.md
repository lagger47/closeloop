# CloseLoop AR — guided demo

A five-minute tour of the whole tool. Everything runs locally; all data is fabricated.

## 1. Load the demo portfolio

Start the app (`run.sh` / `run.bat`, or `closeloop serve`) and click **Load demo data** in the sidebar. This creates the **Halcyon Cloud Software (demo)** portfolio: ten business days of a synthetic global AR report, a customer → analyst mapping, and a column mapping already detected for you.

![AR overview](img/ar-overview.png)

## 2. Overview — the management view

The **Overview** tab is the scrollable CFO view:

- An **insight strip** that reads the day in plain English — attainment vs baseline, past-due share, the day's top collector, the baseline leader, deductions resolved.
- KPI row: **Total AR**, current, **past due** (with past-due %), **collected** today, **baseline target** (with attainment), **deductions open** (with resolved-today), and the customer / analyst counts. The Total AR tile shows the day-on-day change.
- Trend charts: **AR & past-due by day**, **collected vs baseline by day**, and **daily collections by aging bucket** — a stacked chart showing exactly which bucket the cash came from, each day.
- As-of splits: **open AR by aging bucket**, **today's collections by bucket**, **AR by region** and **by business unit**, plus **top analysts by collectible AR** and **top customers**.

Use the **‹ ›** buttons (or `[` / `]`) to step through the days and watch collections accumulate.

## 3. Explore — a chart for every aspect

The **Explore** tab turns the whole book into charts at once:

- One card per dimension — credit/dispute analyst, AR owner, team, portfolio leader, region, country, plant, business unit, product group, customer group and customer — each a ranked bar chart.
- Switch the **measure** across Total AR, past due, current, collected, deductions open/resolved, credit memos and baseline attainment; every card updates instantly, no reload.
- Pick a **Compare to** day and hit *Show the change*: each card flips to **movement** — diverging bars showing who grew their book and who paid it down (green = the healthy direction). This day-over-day comparison, computed from the keyed snapshot diff, is the edge a static BI dashboard on the same data can't match.
- Big values read in `$` (e.g. `$1.7M`); hover any bar for the exact amount to the cent. Click **Break down ›** on any card to jump straight to that dimension in Breakdown.

![Explore — a chart for every dimension](img/ar-explore.png)

## 4. Analysts — the collections contest

The **Analysts** tab is a contest view, ranked by **attainment** against each analyst's baseline:

- Pick the lens — credit analyst, dispute analyst, AR owner, team or portfolio leader.
- Set the **performance baseline**: each analyst's daily target is a share of their portfolio (a % of their Total AR or past due), so a big-book and a small-book analyst are judged fairly. Change the basis or rate and every target recomputes.
- A **podium** of the top three, **collected-vs-target** and **collectible-AR** bars, and a full **leaderboard** with an attainment bar per analyst.
- Click anyone to drill in: an attainment ring, their **daily collections by aging bucket**, collected-vs-baseline and open-AR trends, their customers, and a day-by-day table — plus a **custom target** override for that person.

![Analysts contest](img/ar-analysts.png)

## 5. Breakdown — any dimension

Open **Breakdown** and pick a lens: credit analyst, dispute analyst, AR owner, team, portfolio leader, region, country, plant, business unit, product group, customer group or customer. You get a bar chart and a sortable table of every metric, with a **top-N** control (Top 5 / 10 / 20).

![Breakdown by region](img/ar-breakdown.png)

## 6. Filter — the team-lead view

The **Filter** bar (top of every tab) is built from your data. Open a dimension — say **Region** — and tick one value. Every view now recomputes for just that slice, so a team lead can filter to their region or team and see each analyst in it ranked. Filters stack; **Clear all** resets them.

## 7. Customers

The **Customers** tab ranks customers by AR and by past due, with a full table of past-due %, collected and deductions — the drill-down for "which accounts are driving the number?".

## 8. Mapping

**Mapping** shows the customer → credit-analyst / dispute-analyst table. Edit any cell inline and **Save edits**, or **Upload mapping** to replace it from a file (try `samples/Analyst_Mapping.csv`). Credit analysts own the receivable; dispute analysts own deductions.

## 9. Columns & rules

**Columns & rules** is where you make it fit your ERP:

- **Column mapping** — which column plays each role (open amount, customer, document type, due date, region, plant, …). Detected automatically; override anything.
- **Row classification rules** — first match wins, with AND/OR conditions on any column. For example, *Document Type is one of DG → credit memo*. Only **invoices** count toward the AR book; credits and deductions are reported separately. A live **preview** shows how the current day classifies.

![Columns and rules](img/ar-rules.png)

## 10. Daily uploads & export

**Daily uploads** lists every day's file (with a delete). Upload a new day here, via **Upload day**, or by dragging a file onto the window — collections and deduction resolutions come from the change between consecutive days.

**Export ▾** downloads the current view (respecting the dimension and filters) as an Excel workbook or a printable HTML report.

## Bringing your own data

Create a **New portfolio** and drop in your real global AR report. CloseLoop detects the columns; adjust them under Columns & rules, upload your analyst mapping, and upload each day's file going forward. Put the date in the file name (`..._2026-12-11.csv`) or it is read from the file.
