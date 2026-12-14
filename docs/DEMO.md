# CloseLoop AR — guided demo

A five-minute tour of the whole tool. Everything runs locally; all data is fabricated.

## 1. Load the demo portfolio

Start the app (`run.sh` / `run.bat`, or `closeloop serve`) and click **Load demo data** in the sidebar. This creates the **Halcyon Cloud Software (demo)** portfolio: ten business days of a synthetic global AR report, a customer → analyst mapping, and a column mapping already detected for you.

![AR overview](img/ar-overview.png)

## 2. Overview — the management view

The **Overview** tab is the CFO view:

- KPI row: **Total AR**, current, **past due** (with past-due %), **collected** today, **collected past due**, **deductions open**, **deductions resolved**, and the customer / open-item count. The Total AR tile shows the day-on-day change.
- **AR & past-due trend** over the last 30 days, and **collections by day**.
- **AR by region**, **aging**, **top analysts** and **top 5 customers**.

Use the **‹ ›** buttons (or `[` / `]`) to step through the days and watch collections accumulate.

## 3. Breakdown — any dimension

Open **Breakdown** and pick a lens: credit analyst, dispute analyst, AR owner, team, portfolio leader, region, country, plant, business unit, product group, customer group or customer. You get a bar chart and a sortable table of every metric, with a **top-N** control (Top 5 / 10 / 20).

![Breakdown by region](img/ar-breakdown.png)

## 4. Filter — the team-lead view

The **Filter** bar (top of every tab) is built from your data. Open a dimension — say **Region** — and tick one value. Every view now recomputes for just that slice, so a team lead can filter to their region or team and see each analyst in it ranked. Filters stack; **Clear all** resets them.

## 5. Customers

The **Customers** tab ranks customers by AR and by past due, with a full table of past-due %, collected and deductions — the drill-down for "which accounts are driving the number?".

## 6. Analyst mapping

**Analyst mapping** shows the customer → credit-analyst / dispute-analyst table. Edit any cell inline and **Save edits**, or **Upload mapping** to replace it from a file (try `samples/Analyst_Mapping.csv`). Credit analysts own the receivable; dispute analysts own deductions.

## 7. Columns & rules

**Columns & rules** is where you make it fit your ERP:

- **Column mapping** — which column plays each role (open amount, customer, document type, due date, region, plant, …). Detected automatically; override anything.
- **Row classification rules** — first match wins, with AND/OR conditions on any column. For example, *Document Type is one of DG → credit memo*. Only **invoices** count toward the AR book; credits and deductions are reported separately. A live **preview** shows how the current day classifies.

![Columns and rules](img/ar-rules.png)

## 8. Daily uploads & export

**Daily uploads** lists every day's file (with a delete). Upload a new day here, via **Upload day**, or by dragging a file onto the window — collections and deduction resolutions come from the change between consecutive days.

**Export ▾** downloads the current view (respecting the dimension and filters) as an Excel workbook or a printable HTML report.

## Bringing your own data

Create a **New portfolio** and drop in your real global AR report. CloseLoop detects the columns; adjust them under Columns & rules, upload your analyst mapping, and upload each day's file going forward. Put the date in the file name (`..._2026-12-11.csv`) or it is read from the file.
