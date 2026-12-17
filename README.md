# CloseLoop AR

**Your receivables book, in every view that matters.** Upload the global AR report each day. CloseLoop turns it into the management views a CFO, a portfolio leader and a team lead each want — AR by analyst, region, plant and customer, with past-due, collections and deductions — and derives collections and deduction resolutions from the day-on-day change, with no payments feed needed.

![AR overview](docs/img/ar-overview.png)

## What you get

| You upload | You see |
|---|---|
| The **global AR report** (one row per open item) each day | **Total AR**, current vs past due, **past-due %**, **collected** (today, split current vs past due), **deductions open** and **deductions resolved** — for the whole book and by any dimension |
| A **customer → analyst mapping** (credit analyst, dispute analyst, email) | Every customer credited to its analyst; disputes to its dispute analyst. Edit it in the app or upload a new file any time |

Switch the lens in one click across **credit analyst, dispute analyst, AR owner, team, portfolio leader, region, country, plant, business unit, product group, customer group or customer**. Filter to a region or team and every view recomputes for just that slice; see the **top 5 performers** or **top customers**; drill into customers; export the current view to Excel or a printable report.

## The views

- **Overview (management).** A scrollable dashboard that opens with an **executive summary** — a plain-English read of the day (headline + tone-tagged bullets), a **key-ratio strip** (past due %, collections attainment, top-5 concentration, deductions cleared), an **AR-movement waterfall** (opening → collections → net new billing → closing, which reconciles to the cent) and a **"needs attention"** list (biggest past-due increases, off-target analysts). Then the KPI row (Total AR, current, past due + %, collected, **baseline target + attainment**, deductions open/resolved, customers, analysts), trend charts (**AR & past due**, **collected vs baseline**, **daily collections by aging bucket**), and as-of splits (aging, today's collections by bucket, AR by region and business unit, top analysts, top customers).
- **Explore (a chart for every aspect).** One grid, one chart for *every* dimension in the book — credit/dispute analyst, AR owner, team, leader, region, country, plant, business unit, product group, customer group and customer — for whichever measure you pick (Total AR, past due, current, collected, deductions open/resolved, credit memos or baseline attainment). Pick a **compare day** and every chart flips to day-over-day **movement**: diverging bars show who grew and who paid down, green for the healthy direction. This is the comparison a static BI extract of the same daily snapshots *can't* give you — collected and resolved need the keyed day-on-day diff the engine computes. Numbers are shown in `$` compactly where big, but hover any bar for the exact figure to the cent.

  ![Explore](docs/img/ar-explore.png)
- **Analysts (contest).** A leaderboard ranked by **attainment** against each analyst's **baseline** — a share of their portfolio (a % of Total AR or past due), so a big book and a small book are judged fairly. Podium, collected-vs-target and collectible-AR bars, and a click-through to each analyst: an attainment ring, their **daily collections by aging bucket** (which bucket, which day), trends, customers and a day-by-day table, with a **custom target** override per person.
- **Breakdown.** Pick any dimension and get a sortable metric table and a bar chart, with a **top-N** control.
- **Customers.** Top customers by AR and by past due, plus a full table with past-due %, collected and deductions.
- **Mapping.** The customer → credit/dispute-analyst table, editable inline or replaceable by upload.
- **Columns & rules.** Map each column to its role, and set the **row-classification rules** (first match wins, AND/OR conditions on any column) that decide what counts as an invoice, credit memo, deduction or payment — with a live preview. Only invoices count toward the AR book; credits and deductions are reported separately.
- **Daily uploads.** Every day's file, with row counts and a delete — plus **auto-import**: paste the path of the folder your daily AR report lands in (a OneDrive- or SharePoint-synced folder on the machine works perfectly) and CloseLoop rescans it on a timer and imports each new day on its own. No login, no Graph API, nothing leaves the machine — so it works offline and respects a locked-down laptop's controls. There's a **Scan now** button and a live last-sync status.

## Why CloseLoop, not a BI dashboard?

A BI dashboard (Power BI, Tableau, …) draws charts over data you've already modelled and published to a cloud workspace. CloseLoop is purpose-built for the one job — the daily global AR report — and ships the receivables logic in the box.

| | CloseLoop AR | A typical BI dashboard |
|---|---|---|
| **Setup** | Download, unzip, run. No server, no licence, no account. | An IT project: gateway, published dataset, a paid licence per viewer. |
| **Daily refresh** | Point it at your synced AR folder — each new day imports itself. | A scheduled refresh you build, host and keep alive. |
| **Privacy** | Runs on your laptop; the data never leaves the machine. | Data is published to a cloud workspace / tenant to be useful. |
| **Insight** | Writes the executive summary and flags what to chase today. | Draws charts — you read and interpret them yourself. |
| **Collections math** | Collections & deductions-resolved derived from the day-on-day change — no payments feed. | Needs a cash-application feed wired in to model collections. |
| **Leadership pack** | One click to a formatted Excel workbook and a print-to-PDF report. | Export is an add-on, often per page or per user. |

## Why it works this way

- **Collections from the diff.** Each analyst's collections are the day-on-day drop in their open invoice book, split current vs past due by the prior day's aging. Deduction resolutions are the drop in the open-deduction book. No separate cash-application feed is required — just the open-AR report each day.
- **Your rules, your numbers.** Teams identify an invoice, credit or deduction differently — some by document type alone, others by document type *and* posting key. You set those rules once, visually, and every metric follows.
- **One upload a day, everything remembered.** A portfolio keeps its daily snapshots, its column mapping and its analyst mapping. Comparisons and trends come from what is already stored.

## Run it

**One click:** run `run.sh` (macOS/Linux) or `run.bat` (Windows). It sets up and opens the app at `http://127.0.0.1:8000`.

**Or with Python 3.10+:**

```bash
pip install -e .
closeloop serve           # web app at http://127.0.0.1:8000
closeloop demo --out samples   # write demo global-AR-report + analyst-mapping files
```

Open the app, click **Load demo data** to explore the demo portfolio, or **New portfolio** and drop in your own daily AR report. Sample files are in [`samples/`](samples/).

**Desktop app / executable:** `closeloop desktop` runs it in its own window; `packaging/closeloop.spec` builds a single self-contained executable with PyInstaller (see `build_exe.sh` / `build_exe.bat`).

**Docker:**

```bash
docker build -t closeloop . && docker run -p 8000:8000 -v closeloop-data:/data closeloop
```

## The Summary tab

One tab for the questions a CFO asks, all taken from the same daily global AR report:

- **Top N lists** (pick 5, 6, 10, 15 or any number with *Show top*): the top customers by past due, split by how overdue, and the top plants by open disputes, split by dispute reason with each value.
- **Every plant, customer by customer** (or region, BU, country, customer group, any mapped dimension). Shows Total AR, past due, open disputes, disputes resolved this month, promises to pay and cash collected this month. Click a plant's bar to list its customers.
- **Disputes by plant and reason**, and the customers with the most in dispute.
- **Promises to pay by plant and aging bucket**. Also tracks **promises kept**: how much of what was promised on the month's opening book has been paid since. Plus the cash **collected on a promise** this month.
- **Customer trends.** The biggest customers' AR, past due, disputes and promises day by day. Includes the biggest movers since the month start.

Every card opens its full table, which you can export to CSV or Excel.

**Every table can be exported:** each table has its own *Export CSV / Excel* buttons, and the figures behind any chart click can be exported too.

**The Excel report** also has *Customers by past due* (every customer, split by aging bucket) and *Plant disputes by reason* (every plant, each reason's amount) sheets. Type how many to show in the yellow *Show top* cell, then Data › Reapply. The chart shows the same rows.

**Saving exports:** by default every export (the full report, or any table's CSV / Excel) asks where to save it. Under **Export › Where to save…** you can instead pick a folder that every export goes straight into. Filters and the day picker apply here as everywhere else.

## How your file is read

One row per open item, in the layout your ERP exports. CloseLoop auto-detects the columns by their names — `Amount in USD`, `Account`, `Name 1`, `Document Type`, `Net Due Date`, `Overdue / Current-Future`, `Aging Bucket`, `Region`, `Plant`, `BU`, `Product Group`, `Country`, `Customer Group`, `Teams Responsible for Action`, `Portfolio Finance Leader` and more — and you can adjust any of them under **Columns & rules**. Put the date in the file name (e.g. `Global_AR_Report_2026-12-11.csv`) or it is read from the file.

## Development

```bash
pip install -e ".[dev]"
pytest -m "not e2e"     # unit + API tests
pytest -m e2e           # browser walkthrough (needs Playwright + Chromium)
ruff check .
```

### The web app (React)

The interface is a React + TypeScript app in `frontend/` (Vite, Tailwind CSS, Apache ECharts for charts,
AG Grid Community for tables). It is **built into the Python package** (`src/closeloop/web/ui`) and that
build is committed, so running CloseLoop, `pip install` and the desktop exe need no Node.js — everything is
bundled locally and works offline. Only rebuild it when you change the UI:

```bash
cd frontend
npm install
npm run dev      # live-reload UI on :5173, proxied to a backend on :8765 (closeloop serve --port 8765)
npm run build    # type-check + write the production build into src/closeloop/web/ui
```

The previous single-file UI is still served at `/classic`.

### Months of history

Each view reads only the days it shows — the current month plus the last 30 days — and parsed days sit in a
bounded cache, so memory stays flat as uploads accumulate. Measured on 130 daily uploads of 20,200 rows each
(six months, 395 MB of files): about 600 MB of memory, the first report in about 24 s (9 s after a restart,
which the start-up warm-up runs in the background), then 0.2–2 s per view.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the module layout and [docs/DEMO.md](docs/DEMO.md) for a guided tour.

Everything runs locally — your data never leaves the machine. No login, no cloud, no telemetry.
