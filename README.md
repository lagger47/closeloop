# CloseLoop

**Month-end reporting on autopilot.** Upload your data once. Every month after, send only the new numbers and get the full report back, already checked, explained and laid out the way your team likes it.

CloseLoop covers the reports every finance team runs each month, plus any Excel file you explain to it:

| Report | You upload | You get |
|---|---|---|
| **Record to report** | Trial balance or GL export | P&L, balance sheet, KPIs, flux analysis with materiality, anomaly detection, EBITDA bridge, forecast and cash runway, commentary, close checklist |
| **Receivables** | Open-invoice register | Aging, DSO, customer risk scores, collections forecast from each customer's payment history, bad-debt allowance |
| **Payables** | Open-bill register | Aging, DPO, payment schedule, duplicate-bill detection |
| **Bank reconciliation** | Bank statement + GL cash account (CSV/Excel) | Auto-matching (reference, amount + date, batched deposits, description), reconciliation statement, outstanding cheques, deposits in transit, transposition-error detection |
| **Report Builder (any Excel file)** | Any spreadsheet, e.g. a customer aging, plus a plain-English brief ("Balance is the amount, group by Customer and Sales Rep, flag over 90 days and over credit limit") | Dashboard with KPIs, charts, breakdowns, month-on-month comparison, exceptions and commentary, rebuilt every time you upload the next month. See [docs/DEMO.md](docs/DEMO.md) |
| **Collections contest** | The daily SAP open-AR dump, with the collections analyst on each row | A daily analyst leaderboard: how much each analyst collected from current vs past due, derived from the day-on-day drop in open balances (no payments feed needed). Podium, day-over-day rank movement, week-on-week comparison, a daily trend and drafted commentary. History stays as you upload each day |
| **Your own report** | The report your team already makes | CloseLoop learns its layout, checks that it reconciles to the ledger, and rebuilds it every month in the same format |

You don't choose a report type. CloseLoop reads the file's columns and works out what it is.

![Command centre](docs/img/command-centre.png)

## Why it is different

- **One upload, then just the delta.** A workspace remembers history, account mappings, custom KPIs, explanations and sign-offs. Each new month only adds data, and comparisons, trends and checks come from what is already stored.
- **Bring your own report.** Upload last month's management accounts. CloseLoop finds the columns (actual, prior, budget, variance), matches each line to the ledger, and detects thousands or millions and per-line sign conventions. It then shows that, for example, *15/15 lines reconcile to your October report*. You can download any month in the same layout.
- **Numbers you can defend.** Every commentary line comes from a computed figure. The optional AI layer is held to the same rule: if a model's draft contains a number that isn't in the data, CloseLoop throws the draft away and shows the verified answer.
- **A close score, not just a report.** The Close Confidence Score (0–100) is built from data checks, explained variances, reviewed anomalies and the checklist. It tells a controller when the pack is ready to publish.
- **Filter to a customer or a group.** On any Report Builder dashboard, filter by customer, sales rep, region or any grouping. Pick one or several and the KPIs, charts, commentary and Excel export all recompute for just that selection.
- **Classify rows by your own rules.** Every team identifies an invoice, credit memo or deduction differently — some by document type alone, others by document type *and* posting key. In the collections contest you set those rules visually (first match wins, with AND/OR conditions on any column), see a live preview of how each day's dump is classified, and only the "collectible" types count toward the book; credits and deductions are reported separately, never counted as collections.
- **Ask your data.** "Why did EBITDA change?", "Which customers are high risk?", "Any duplicate bills?" Each answer comes with a chart or table, drawn from the same verified numbers.
- **Command centre.** Every entity and every report type on one screen, each with its score, headline and alerts.

| Month-end close | Ask your data |
|---|---|
| ![Close overview](docs/img/close-overview.png) | ![Ask your data](docs/img/ask-your-data.png) |
| **My report (learned template)** | **Receivables** |
| ![My report](docs/img/my-report.png) | ![Receivables](docs/img/receivables.png) |

## Quick start

```bash
pip install -e ".[dev]"
closeloop serve            # http://127.0.0.1:8000
```

Click **Load the demo company**. You get six linked workspaces (close pack, receivables, payables, bank reconciliation, a Report Builder customer aging and a collections contest with ten daily SAP dumps) for a fictional SaaS company, with planted month-end surprises: an unbudgeted legal bill, a hosting cost spike, a missing audit accrual, a distressed customer and a duplicated vendor bill.

To try your own data, run `closeloop demo --out samples` to write example input files, or drop in your own CSV/Excel. Common header names, debit/credit columns, title rows, total rows, parentheses negatives and periods in the filename are all handled.

**Desktop app (own window, no browser, no Python needed to run it):**

Build a single self-contained executable with [PyInstaller](https://pyinstaller.org):

```bash
pip install -e ".[desktop]"
pyinstaller --noconfirm packaging/closeloop.spec   # or: ./build_exe.sh  (build_exe.bat on Windows)
```

This produces `dist/CloseLoop` (`dist/CloseLoop.exe` on Windows) — one file you can copy anywhere and double-click. It starts the server on a private loopback port, keeps data in a per-user folder (`%LOCALAPPDATA%\CloseLoop`), and opens the UI in a native window via [pywebview](https://pywebview.flowrl.com). `closeloop desktop` runs the same window mode from a dev install. Build each platform's binary on that platform.

**Command line, no server:**

```bash
closeloop report samples/history_with_budget.csv samples/TB_2026-11.xlsx \
  --company "Halcyon" --xlsx pack.xlsx --html pack.html
```

**Docker:**

```bash
docker build -t closeloop . && docker run -p 8000:8000 -v closeloop-data:/data closeloop
```

## AI (optional)

CloseLoop runs fully offline. Its built-in engine answers questions and writes the memo deterministically. To add a Hugging Face model for more conversational answers and memo rewriting:

```bash
export HF_TOKEN=hf_...                                   # uses the HF Inference router
export CLOSELOOP_HF_MODEL=Qwen/Qwen2.5-7B-Instruct      # optional, this is the default
# or run a small model locally:
pip install -e ".[ai]" && export CLOSELOOP_LLM=local     # Qwen/Qwen2.5-0.5B-Instruct
```

Model output is always checked against the numbers. If it fails the check, the verified engine answer is shown instead, and the UI says which source produced the text.

## Keyboard

`⌘K` command palette · `/` or `⌘J` ask your data · `[` `]` previous/next month · `1`–`9` tabs · `U` upload

## Engineering

- **Stack:** Python 3.10+, FastAPI, pandas, openpyxl and SQLite. The frontend is dependency-free JavaScript with hand-built SVG charts, so there is no build step.
- **Tests:** 380+ tests, including a Playwright end-to-end walkthrough (`pytest -m e2e`).
- **CI:** ruff and pytest on Python 3.10–3.13 (`.github/workflows/ci.yml`).
- **Safety:** the formula language uses a whitelisted AST evaluator (no `eval`). User text is HTML-escaped in exports, and uploads are limited in size.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design.

```bash
ruff check . && pytest            # unit + API (+ e2e if Chromium is available)
pytest --cov=closeloop
```

## License

MIT
