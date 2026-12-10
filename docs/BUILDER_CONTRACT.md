# Report Builder — engine contract

Module: `src/closeloop/builder.py`. Pure functions, pandas in, JSON-safe dicts out (no NaN or inf, dates as ISO strings).
The API and UI are written against this contract, so keep key names exactly as given.

## 1. Reading a file

`read_any(content: bytes, filename: str, sheet: str | None = None) -> tuple[pandas.DataFrame, dict]`

- CSV, TSV or XLSX/XLSM. Finds the header row, skipping title rows such as "Customer Aging Report / As at 30 Nov 2026"
  (reuse `ingest._find_header_row` / `ingest.read_table` ideas).
- Drops fully blank rows and columns, and grand-total rows (a first text cell matching total, grand total or sum).
- `info` = `{"sheet": str|None, "sheets": [names], "header_row": int, "title": str|None, "as_of": "YYYY-MM-DD"|None,
  "rows": int, "dropped_rows": int}`.
- `as_of` is detected from title rows ("as at 30 November 2026", "as of 11/30/2026") or the filename ("Nov-26",
  "2026-11" → last day of that month).

## 2. Profiling columns

`profile(df) -> list[dict]`, one entry per column, in file order:

```
{"name": str, "type": "number"|"money"|"date"|"text"|"category"|"id"|"percent"|"empty",
 "role": <suggested role or None>, "confidence": float 0..1,
 "non_null": int, "unique": int, "sample": [up to 5 display strings],
 "min": any|None, "max": any|None, "sum": float|None}
```

Roles:

- `entity` (customer, vendor, account, name)
- `amount` (balance, outstanding, amount due, open amount, total)
- `date` (generic)
- `due_date`
- `doc_date` (invoice date)
- `doc_id` (invoice, document or reference number)
- `category` (any grouping dimension: region, rep, segment, status, currency, terms)
- `bucket` (a pre-bucketed aging amount column such as Current, 0-30, 1–30, 31-60, 61-90, 91-120, 90+, >120, Over 90,
  "30 days", "60 days")
- `days` (days past due / days outstanding)
- `limit` (credit limit)
- `total` (a row total that equals the sum of the bucket columns; detect this by checking the sums)
- `ignore`

Money is detected from currency symbols, parentheses or `parse_amount` succeeding on 90% or more of non-null values. Dates are detected from datetime dtype, Excel serials in a plausible range, or `parse_period`-style day-level strings. A `bucket` column also carries `"bucket_range": [lo_days, hi_days|None]`, with Current as [None, 0].

## 3. Recipe (what the user wants)

```
recipe = {
  "columns": {col_name: {"role": role, "label": str}},   # confirmed roles (user overrides win)
  "measure": col_name|None,         # main amount; default = the amount, or total, or the sum of buckets
  "dimensions": [col_name, ...],    # group-bys, the first is primary (default: the entity column)
  "aging": {"enabled": bool, "basis": "due_date"|"doc_date"|"days"|"buckets",
            "buckets": [0, 30, 60, 90, 120]},   # edges; "Current" means not yet due (<= 0)
  "as_of": "YYYY-MM-DD"|None,
  "compare": {"enabled": bool, "key": col_name|None},  # compare with the previous upload, joined on key
                                                       # (default: the primary dimension)
  "top_n": 10,
  "thresholds": {"overdue_days": 90, "concentration_pct": 0.1, "limit_utilisation": 1.0},
  "filters": [{"column": c, "op": "=="|"!="|"in"|">"|"<", "value": v}],
  "title": str
}
```

- `suggest_recipe(profile, info) -> recipe`: sensible defaults from the profile.
- `parse_brief(text, profile, recipe) -> tuple[recipe, list[str]]`: an offline, rule-based parser for a plain-English
  brief. It returns the updated recipe and a list of human-readable notes describing what it understood, e.g.
  `"Using 'Balance' as the amount"`, `"Grouping by Customer, then Sales Rep"`, `"Aging from 'Due Date' in 30-day buckets"`,
  `"Comparing with the previous file on 'Customer'"`, `"Flagging items over 90 days"`, `"Top 15"`.
  It must handle:
  - `"X is the amount|balance|outstanding"`, `"X is the due date"`, `"X = customer"`
  - `"group/split/break down by A and B"`, `"by A"`
  - `"compare (with|to|vs) last month|previous|prior"`
  - `"buckets of 15 days"` or `"0-30, 31-60, 61-90, 90+"`
  - `"over|more than N days"`, `"top N"`
  - `"exclude|ignore column X"`, `"only where Region is EMEA"`
  - `"credit limit"`

  Column names are matched case-insensitively and fuzzily (difflib against names and labels). Unknown phrases are
  ignored, and a note says what was not understood.

## 4. Running

`run(df, recipe, prior_df=None, prior_label=None) -> dict`:

```
{
 "title": str, "as_of": str|None, "rows": int, "measure_label": str,
 "kpis": [{"key", "label", "value", "format": "money"|"number"|"pct"|"days"|"count",
           "prior": num|None, "delta": num|None, "delta_pct": num|None, "polarity": -1|0|1}],
 "aging": None | {"buckets": [{"key", "label", "amount", "count", "share"}], "overdue": num, "overdue_pct": num,
                  "weighted_days": num|None},
 "breakdowns": [ {"dimension": col, "label": str,
                  "rows": [{"key": str, "amount": num, "count": int, "share": num,
                            "buckets": {bucket_key: amount}|None, "overdue": num|None, "max_days": int|None,
                            "prior": num|None, "delta": num|None, "limit": num|None, "utilisation": num|None,
                            "flags": [str]}],
                  "other": {"amount", "count"}|None} ],     # rows beyond top_n fold into "other"
 "comparison": None | {"label": prior_label, "new": [keys], "gone": [keys],
                        "movers": [{"key", "prior", "current", "delta", "delta_pct"}],   # top movers by |delta|
                        "total_prior": num, "total_current": num},
 "charts": [ {"id", "type": "bar"|"stacked"|"line"|"donut-free", "title", "labels": [...],
              "series": [{"label", "values": [...]}], "format", "diverging": bool} ],
 "insights": [{"tone": "good"|"bad"|"neutral", "text": str, "topic": str}],
 "exceptions": [{"key": str, "reason": str, "amount": num, "detail": str}],   # rows needing action
 "quality": [{"status": "pass"|"warn"|"fail"|"info", "label", "detail"}],     # blanks, negatives, credit balances,
                                                                              # totals not tying, duplicates, future dates
 "table": {"columns": [{"name", "label", "format"}], "rows": [[...]]},        # the enriched detail
                                                                              # (+ computed Days, Bucket columns), max 2000 rows
 "narrative": {"headline": str, "bullets": [...same as insights...], "markdown": str},
 "recipe": <the effective recipe>
}
```

`charts` must include, when applicable:

- aging bars (bucket amounts)
- the top-N by primary dimension as horizontal bars
- stacked buckets per top-N entity (`type: "stacked"`, one series per bucket)
- a diverging movers chart when comparing
- a by-category bar for the second dimension

Insights rules (each a sentence with real numbers, formatted via `narrative.money`/`pct`):

- total and count
- overdue share and 90+ share
- concentration (top 1, top 5 share; flag a single entity above the concentration threshold)
- worst-aged entities
- credit-limit breaches
- largest increases and decreases vs prior, plus new and gone entities
- aging deterioration vs prior (90+ share up)
- weighted average days
- credit balances (negative amounts)
- data quality issues

There is no LLM in this module.

`to_excel(result, company: str) -> bytes`: workbook with sheets Summary (headline, KPIs, insights), Aging,
one sheet per breakdown, Comparison (if any), Exceptions, Data (enriched table). Use the openpyxl number formats
`#,##0;(#,##0)` and percent, bold headers, freeze panes and autofit widths, as in `export.py`.

## 5. Sample files (append to sample_data.py)

`write_aging_samples(out_dir) -> list[Path]` writes two months for a fictional company:

- `Customer_Aging_Oct-26.xlsx` and `Customer_Aging_Nov-26.xlsx`: a pre-bucketed customer aging summary (title rows,
  columns Customer, Sales Rep, Region, Credit Limit, Current, 1-30, 31-60, 61-90, 90+, Total, a TOTAL row), about 40
  customers with realistic movement month to month (one customer slipping into 90+, one breaching its credit limit,
  one new customer, one paid off).
- `Open_Invoices_Nov-26.xlsx`: invoice-level (Customer, Invoice No, Invoice Date, Due Date, Amount, Balance, Terms,
  Region).

## Decisions

Where the contract left room, the engine does the following:

- **Roles constant.** `builder.ROLES` lists `{"key", "label"}` for the column-mapping dropdown.
- **Sheet.** `sheet=None` picks the sheet with the most filled cells, because cover and notes sheets are small. If you name a sheet that does not exist, `IngestError` is raised.
- **Dropped rows.** `dropped_rows` counts non-blank rows that were removed: total and subtotal rows, repeated header rows and trailing one-cell notes. Blank rows are not counted. A row counts as a total row only when it has no other text cell (or its label is exactly "Total" or "Grand total"), so a customer called "Total Wine & More" is kept.
- **Frame attributes.** `df.attrs` carries `as_of` and `footer_totals` (the numbers on the dropped grand-total row). `run` adds a "Ties to the file's total row" check when the frame still has them.
- **As-of date.** Titles are checked for a day-level date first. Numeric dates are read month-first unless the first number is over 12. A month-only title counts only next to words such as "as at", "period" or "ending". After that the filename is used, and a month means the last day of that month.
- **Bucket headers.**
  - "90+", "Over 90" and ">90" become [91, None]. ">=90" and "90 and over" become [90, None].
  - "0-30" becomes [0, 30] and is not counted as past due. Only buckets whose lower bound is 1 or more count as overdue.
  - Open headers such as "30 days" or "60 days" end one day before the next bucket starts.
  - "Over N days" (`severe`) means bucket lower bound >= N for pre-bucketed files, and days > N for computed aging.
- **Bucket keys.** Pre-bucketed files use a slug of the header (`1_30`, `90_plus`). Computed aging uses `current`, `d1_30` … `d121p`. Aging uses invoice date when there is no due date. In that case it measures age since the invoice, so the first band is "0-30" (within terms, not overdue) and there is no Current bucket.
- **Weighted days.** For pre-bucketed files this is estimated from bucket midpoints (Current = 0, open-ended = lower bound + 30), and `aging.weighted_days_estimated` is true.
- **Missing due dates.** A missing due date is taken as invoice date + 30 days, or as Current if there is no invoice date. A quality warning says so.
- **as_of in run.** `recipe["as_of"]` is used first, then `df.attrs["as_of"]`, then the latest invoice or generic date, then today. Each fallback adds an info check. The effective value is written back to `result["recipe"]["as_of"]`.
- **Comparison.** `compare.enabled` defaults to true, but a comparison happens only when `prior_df` is passed. The prior file must have the measure column (or the bucket columns). Otherwise a "Comparison skipped" warning is shown. The prior as-of comes from `prior_df.attrs`, else the month before.
- **New, gone and movers.**
  - `gone` means non-zero before and zero or absent now.
  - `movers` holds the top `max(top_n, 10)` by |delta|, including new and gone keys.
- **Single roles.** Only one column can hold `entity`, `amount`, `due_date`, `doc_date`, `doc_id`, `days`, `limit` or `total`. Extras are demoted: entity becomes category, dates become `date`, the rest become None.
  - When a file has both Amount and Balance, Balance is the amount and Amount gets no role.
  - A brief that assigns a role demotes the previous holder.
  - A due date always beats invoice date or days as the aging basis.
- **Credit limits.** Credit limits are compared only for the entity/primary dimension (summing limits by sales rep is meaningless). Breakdown rows for other dimensions have `limit: null`.
- **Exceptions.** Exceptions are computed across all keys of the primary dimension, not only the top N. Insights about the worst-aged keys, limit breaches and keys newly over 90 days come from them, so they never miss a small customer. Reasons are "Slipped into N+ days", "Over credit limit", "Over N days", "Credit balance" and "Concentration".
- **Briefs.**
  - Filter values keep the user's casing, and matching is case-insensitive.
  - Negative phrasing ("exclude rows where …") gives `!=` or `not in`.
  - "buckets of N days" gives edges [0, N, 2N, 3N, 4N].
  - On a pre-bucketed file, a bucket request is noted and ignored.
  - Unknown clauses produce `Not understood: '<clause>'`. Unknown columns produce `Could not find a column called '<x>'`.
- **Trend chart.** The monthly line chart uses a generic `date` column, or the invoice date only when aging is off.
- **Extra keys (additive).**
  - Charts: `horizontal`.
  - Aging: bucket rows have `lo` and `hi`; the block also has `severe`, `severe_pct`, `weighted_days_estimated` and `as_of`.
  - Comparison: `key`.
  - Over-limit exceptions: `limit` and `utilisation`.
  - Table: `total_rows` and `truncated`.
  - Recipe columns: `bucket_range`.
- **Excel.** The Aging sheet is written only when aging is on. Breakdown sheets are named "By <label>", cut to Excel's 31-character limit.
