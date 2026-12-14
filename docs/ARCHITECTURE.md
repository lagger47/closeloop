# Architecture

```
          ┌──────────────── web/ (vanilla JS, SVG charts) ─────────────────┐
          │ portfolio home · Overview · Breakdown · Customers · Analyst     │
          │ mapping · Columns & rules · Daily uploads · filter bar          │
          └────────────────────────────┬───────────────────────────────────┘
                                        │ JSON
┌──────────────────────────────── api.py (FastAPI) ─────────────────────────────┐
│ upload day → read_any → store snapshot        report(dimension, filters, top_n)│
│ column mapping get/put (+ preview)            analyst map get/edit/upload       │
│ periods · export (xlsx / html) · demo seed · portfolio                         │
└──────────────┬───────────────────────────────┬────────────────────────────────┘
          ar.py (engine)                    store.py (SQLite, WAL)
   classify · overdue · daily diffs      workspaces · daily snapshots ·
   aggregate(dimension) · exports        column map · analyst map · audit
          │
   builder.py / ingest.py (tabular read + profiling)   ·   narrative.py (money/pct)
   engine.py (settings + period labels)                ·   sample_data.py (demo)
```

## Data flow

1. **Ingest.** `builder.read_any` finds the header row, guesses the delimiter and reads the file into a DataFrame; `builder.profile` summarises each column. A snapshot is stored verbatim (the raw bytes) under its as-of date, so every view can be recomputed later.
2. **Map.** `ar.suggest_mapping` assigns a role to each column by its header name (open amount, customer, document type, due date, region, plant, BU, …) and seeds the classification rules. The mapping is saved on the portfolio and editable under **Columns & rules**. A separate **analyst mapping** (customer → credit/dispute analyst) is stored per portfolio and editable or uploadable.
3. **Parse.** For each day, `ar.parse_snapshot` values the book, splits current vs past due (via the overdue flag, days, aging bucket or due date), classifies every row (first-match rules) and joins the analyst mapping, producing a tidy per-row frame carrying every dimension.
4. **Diff.** Between consecutive days, `ar._collected` is the drop in the open **invoice** book (split current vs past due by the prior day's aging) and `ar._resolved` is the drop in the open **deduction** book — both attributed to the prior day's owner. No payments feed is needed.
5. **Aggregate.** `ar.aggregate` rolls the chosen day up by any dimension (stock from today, flows attributed by the prior day), applies filters and top-N, and returns per-group metrics plus team totals, aging, a 30-day trend and a filter-option index. `ar.to_excel` / `ar.to_html` export the current view.

## Design choices

- **Collections from the diff.** The only required feed is the daily open-AR report; collections and deduction resolutions are derived, not uploaded.
- **The report is stateless; the portfolio holds the state.** Views are rebuilt on request from the stored daily snapshots, so a mapping or rule change applies to every day immediately.
- **Your rules decide classification.** First-match rules over any column (AND/OR) determine invoice vs credit vs deduction vs payment; only invoices count as collectible AR.
- **No frontend build.** One HTML file, one CSS file and one JS file, served by the API. Easy to audit and to deploy. Everything runs locally.
