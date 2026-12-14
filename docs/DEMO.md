# Demo script: run CloseLoop on your own aging report

This walks through the Report Builder with a monthly customer aging report: the job an aging macro does, without the VBA.
It takes about 5 minutes.

## 0. Start the app

- **Windows:** unzip, then double-click `run.bat`.
- **Mac/Linux:** unzip, then run `./run.sh`.

Your browser opens at http://127.0.0.1:8000. Your files never leave your machine.

## 1. Load your first month

1. Click **New workspace**, name it (e.g. *Customer aging*), choose **Any Excel file**, and click **Create**.
2. Drag your aging file (e.g. October) onto the page.
   - Title rows, blank rows and the TOTAL row are skipped automatically.
   - The month is read from the title ("As at 31 October 2026") or the file name ("Aging_Oct-26.xlsx").
   - If your file is an invoice list with due dates, CloseLoop calculates the aging buckets itself.
   - If it is already bucketed (Current / 1–30 / 31–60 / 61–90 / 90+), it uses your buckets.

## 2. Tell it what the data is and what you need

The **Columns & brief** tab opens. Type a brief in plain English, for example:

> This is our customer aging. Balance is the amount outstanding and Due Date drives the aging.
> Group by Customer and Sales Rep, compare with last month, flag anything over 90 days and
> customers over their credit limit. Show the top 15.

Click **Apply brief**. Green tags confirm what was understood ("Using 'Balance' as the amount", "Grouping by Customer, then Sales Rep", and so on).

Then fine-tune if needed:

- **Columns table:** set what each column means (customer, amount, due date, bucket, credit limit, group-by, ignore) and the label to show.
- **What to produce:** main amount, group-bys in order, aging basis and bucket edges, as-of date, comparison, top N, and the thresholds for flags.

Click **Build my report**. The setup is saved as this workspace's recipe.

## 3. Read the dashboard

- **KPI tiles:** total, overdue, 90+, weighted average days and more. Each tile shows the change against last month once a second file is loaded.
- **Charts:** aging buckets, top customers, aging split per customer, the largest movers versus last month, and a split by your second grouping (e.g. Sales Rep). Hover any bar for exact figures.
- **Commentary:** sentences with real numbers covering concentration, worst-aged accounts, credit-limit breaches, deterioration and new or paid-off customers.
- **Needs action:** every row that breaks one of your rules.
- **By Customer / By Sales Rep tables:** buckets, before/now, limit usage and flags.

## 3a. Filter to a customer or a group

Use the **Filter by** bar at the top of the dashboard:

- Click **Customer** or **Sales Rep** (every grouping you set up appears as a button), then click one or more values. Type in the search box to find a name quickly.
- Pick one customer to drill into just them, or several to compare a group — e.g. all of one sales rep's accounts, or your three biggest customers.
- Everything recomputes for the selection: the KPI tiles, the aging and top-customer charts, the commentary and the Needs-action list. The chips at the bottom show what's applied and how many rows match.
- **Export** then downloads exactly that filtered view. Click **Clear filters** to go back to the full file.

## 4. Next month: just drop the new file

Upload the November file to the **same workspace**. The recipe is reused, and the comparison with October appears automatically: new customers, customers that are gone, the largest movers and aging drift.

## 5. Share it

- **Export → Excel:** Summary, Aging, one sheet per grouping, Comparison, Exceptions and Data. The Data sheet is your rows plus computed Days and Bucket columns.
- **Export → Printable report:** an HTML memo you can save as PDF.
- **Detailed memo** (on the dashboard): copy or download it as Markdown.
- **Ask** (`/`): "Who are the top 10?", "What changed vs last time?", "What needs action?", "Tell me about Quarry Stone". Every answer comes with a chart or table.

## Try it with the sample files first

`samples/` contains a fictional company's files:

- `Customer_Aging_Oct-26.xlsx` and `Customer_Aging_Nov-26.xlsx`: two months of a bucketed aging summary. Upload October, then November.
- `Open_Invoices_Nov-26.xlsx`: the same idea at invoice level. CloseLoop ages it from the due dates.

You can also click **Load demo company** on the welcome screen. It sets everything up, including a *Customer aging (builder demo)* workspace with both months and a saved brief.

## Other files that work

Anything tabular works: a sales extract (group by region and product, monthly trend from a date column), an expense report by cost centre, a headcount tracker. Name the amount column and the groupings in the brief, and the same dashboard, comparisons and exports follow.
