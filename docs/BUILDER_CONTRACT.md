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
