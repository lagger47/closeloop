"""Exports: a board-ready Excel pack and a standalone, printable HTML report."""

from __future__ import annotations

import html
import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .narrative import CURRENCY_SYMBOLS, money

INK = "191919"
MUTED = "666666"
GOOD = "006C10"
BAD = "C62828"
HEAD_FILL = PatternFill("solid", fgColor="F2F0EB")
TOTAL_FILL = PatternFill("solid", fgColor="FAF9F6")
THIN = Side(style="thin", color="D9D6CF")


def _money_fmt(currency: str) -> str:
    sym = CURRENCY_SYMBOLS.get(currency, "")
    return f'{sym}#,##0;[Red]-{sym}#,##0;"–"'


PCT_FMT = '0.0%;[Red]-0.0%;"–"'


def _fmt_for(kind: str, currency: str) -> str:
    return {"money": _money_fmt(currency), "pct": PCT_FMT, "ratio": "0.00"}.get(kind, "#,##0.00")


def _header(ws, row: int, values: list[str]) -> None:
    for j, v in enumerate(values, start=1):
        c = ws.cell(row=row, column=j, value=v)
        c.font = Font(bold=True, color=INK)
        c.fill = HEAD_FILL
        c.border = Border(bottom=THIN)
        c.alignment = Alignment(horizontal="left" if j == 1 else "right", vertical="center")


def _widths(ws, widths: list[int]) -> None:
    for j, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(j)].width = w


def _title(ws, report: dict, title: str) -> int:
    ws["A1"] = report["workspace"]["company_name"]
    ws["A1"].font = Font(bold=True, size=14, color=INK)
    ws["A2"] = f"{title} · {report['period_label']}"
    ws["A2"].font = Font(size=11, color=MUTED)
    return 4


def to_excel(report: dict) -> bytes:
    if report.get("kind") in ("ar", "ap"):
        return _sub_excel(report)
    cur = report["workspace"]["currency"]
    mfmt = _money_fmt(cur)
    wb = Workbook()

    # ---- Summary
    ws = wb.active
    ws.title = "Summary"
    r = _title(ws, report, "Month-end report")
    ws.cell(row=r, column=1, value=report["narrative"]["headline"]).font = Font(bold=True, size=12)
    r += 2
    _header(ws, r, ["Metric", "This month", "Prior month", "Change", "Budget", "vs Budget"])
    for k in report["kpis"]:
        r += 1
        f = _fmt_for(k["format"], cur)
        vals = [k["label"], k["value"], k["prior"], k["delta"], k["budget"], k["vs_budget"]]
        for j, v in enumerate(vals, start=1):
            c = ws.cell(row=r, column=j, value=v)
            if j > 1:
                c.number_format = f
    r += 2
    ws.cell(row=r, column=1, value="Commentary").font = Font(bold=True)
    for b in report["narrative"]["bullets"]:
        r += 1
        c = ws.cell(row=r, column=1, value="• " + b["text"])
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=6)
        ws.row_dimensions[r].height = 32
    r += 2
    sc = report["score"]
    ws.cell(row=r, column=1, value="Close confidence score").font = Font(bold=True)
    ws.cell(row=r, column=2, value=f"{sc['value']}/100 · {sc['grade']}")
    _widths(ws, [44, 16, 16, 16, 16, 16])

    # ---- P&L
    ws = wb.create_sheet("P&L")
    r = _title(ws, report, "Income statement")
    _header(ws, r, ["", "Actual", "Prior", "Var", "Var %", "Budget", "Var vs Bud", "YTD", "YTD Budget", "Last year"])
    ws.freeze_panes = ws.cell(row=r + 1, column=2)
    for row in report["pnl"]:
        r += 1
        if row["kind"] == "header":
            ws.cell(row=r, column=1, value=row["label"]).font = Font(bold=True, color=MUTED)
            continue
        f = _fmt_for(row["format"], cur)
        ws.cell(row=r, column=1, value=("    " * row["level"]) + row["label"])
        vals = [row["current"], row["prior"], row["var"], row["var_pct"], row["budget"], row["bud_var"],
                row["ytd"], row["ytd_budget"], row["yoy"]]
        for j, v in enumerate(vals, start=2):
            c = ws.cell(row=r, column=j, value=v)
            c.number_format = PCT_FMT if j == 5 else f
            if j in (4, 7) and v is not None and row["polarity"]:
                good = (v >= 0) == (row["polarity"] > 0)
                c.font = Font(color=GOOD if good else BAD)
        if row["kind"] in ("total", "grand", "subtotal"):
            for j in range(1, 11):
                ws.cell(row=r, column=j).font = Font(bold=True, color=ws.cell(row=r, column=j).font.color)
                ws.cell(row=r, column=j).fill = TOTAL_FILL
                ws.cell(row=r, column=j).border = Border(top=THIN)
        if row["kind"] == "ratio":
            for j in range(1, 11):
                ws.cell(row=r, column=j).font = Font(italic=True, color=MUTED)
    _widths(ws, [34] + [14] * 9)

    # ---- Balance sheet
    if report["balance_sheet"]:
        ws = wb.create_sheet("Balance sheet")
        r = _title(ws, report, "Balance sheet summary")
        _header(ws, r, ["", "This month", "Prior month", "Change"])
        for row in report["balance_sheet"]:
            r += 1
            f = _fmt_for(row["format"], cur)
            ws.cell(row=r, column=1, value=row["label"]).font = Font(bold=row["kind"] != "line")
            for j, v in enumerate([row["current"], row["prior"], row["var"]], start=2):
                ws.cell(row=r, column=j, value=v).number_format = f
        _widths(ws, [32, 16, 16, 16])

    # ---- Flux
    ws = wb.create_sheet("Flux analysis")
    r = _title(ws, report, f"Variances over {money(report['flux']['threshold_abs'], cur)} and "
                           f"{report['flux']['threshold_pct']:.0%}")
    _header(ws, r, ["Account", "Name", "Category", "Actual", "Prior", "Var", "Var %", "Budget", "Var vs Bud",
                    "Triggered by", "Explanation"])
    ws.freeze_panes = ws.cell(row=r + 1, column=3)
    for a in report["flux"]["items"]:
        r += 1
        vals = [a["code"], a["name"], a["category_label"], a["current"], a["prior"], a["var"], a["var_pct"],
                a["budget"], a["bud_var"], ", ".join(a["flux_reasons"]), a["note"].get("text", "")]
        for j, v in enumerate(vals, start=1):
            c = ws.cell(row=r, column=j, value=v)
            if j in (4, 5, 6, 8, 9):
                c.number_format = mfmt
            if j == 7:
                c.number_format = PCT_FMT
        ws.cell(row=r, column=11).alignment = Alignment(wrap_text=True, vertical="top")
        if not a["note"].get("text"):
            ws.cell(row=r, column=11, value="⚠ Needs explanation").font = Font(color=BAD, italic=True)
    _widths(ws, [10, 30, 22, 14, 14, 14, 10, 14, 14, 22, 60])

    # ---- Anomalies
    ws = wb.create_sheet("Anomalies")
    r = _title(ws, report, "Statistical anomalies")
    _header(ws, r, ["Account", "Name", "Type", "Actual", "Score", "Finding", "Note"])
    for a in report["anomalies"]:
        r += 1
        an = a["anomaly"]
        for j, v in enumerate([a["code"], a["name"], an["type"], a["current"], an["score"], an["message"],
                               a["note"].get("text", "")], start=1):
            c = ws.cell(row=r, column=j, value=v)
            if j == 4:
                c.number_format = mfmt
    _widths(ws, [10, 30, 12, 14, 8, 70, 50])

    # ---- Accounts
    ws = wb.create_sheet("Account detail")
    r = _title(ws, report, "All accounts")
    _header(ws, r, ["Account", "Name", "Statement", "Category", "Sub-category", "Actual", "Prior", "Var",
                    "Budget", "Last year"])
    ws.freeze_panes = ws.cell(row=r + 1, column=3)
    ws.auto_filter.ref = f"A{r}:J{r + len(report['accounts'])}"
    for a in report["accounts"]:
        r += 1
        vals = [a["code"], a["name"], a["statement"], a["category_label"], a["subcategory_label"] or "",
                a["current"], a["prior"], a["var"], a["budget"], a["yoy"]]
        for j, v in enumerate(vals, start=1):
            c = ws.cell(row=r, column=j, value=v)
            if j >= 6:
                c.number_format = mfmt
    _widths(ws, [10, 34, 10, 26, 22, 14, 14, 14, 14, 14])

    # ---- Trend
    ws = wb.create_sheet("Trend")
    r = _title(ws, report, "12-month trend")
    t = report["trend"]
    _header(ws, r, ["Metric"] + t["labels"])
    for key, label in [("revenue", "Revenue"), ("gross_profit", "Gross profit"), ("opex", "Operating expenses"),
                       ("ebitda", "EBITDA"), ("net_income", "Net income"), ("cash", "Cash")]:
        r += 1
        ws.cell(row=r, column=1, value=label)
        for j, v in enumerate(t["series"][key], start=2):
            ws.cell(row=r, column=j, value=v).number_format = mfmt
    _widths(ws, [22] + [13] * len(t["labels"]))

    # ---- Controls
    ws = wb.create_sheet("Controls")
    r = _title(ws, report, "Data checks & close checklist")
    _header(ws, r, ["Check", "Status", "Detail"])
    for c in report["checks"]:
        r += 1
        ws.cell(row=r, column=1, value=c["label"])
        s = ws.cell(row=r, column=2, value=c["status"].upper())
        s.font = Font(bold=True, color={"pass": GOOD, "fail": BAD}.get(c["status"], MUTED))
        ws.cell(row=r, column=3, value=c["detail"] + ("\n" + "\n".join(c["items"][:15]) if c["items"] else ""))
        ws.cell(row=r, column=3).alignment = Alignment(wrap_text=True, vertical="top")
    r += 2
    _header(ws, r, ["Checklist task", "Done", "How"])
    for c in report["checklist"]:
        r += 1
        ws.cell(row=r, column=1, value=c["label"])
        ws.cell(row=r, column=2, value="✓" if c["done"] else "—")
        ws.cell(row=r, column=3, value="Automatic" if c["auto"] else "Manual sign-off")
    if report["custom_kpis"]:
        r += 2
        _header(ws, r, ["Custom KPI", "Value", "Formula"])
        for k in report["custom_kpis"]:
            r += 1
            ws.cell(row=r, column=1, value=k["name"])
            c = ws.cell(row=r, column=2, value=k["value"] if k["error"] is None else k["error"])
            c.number_format = _fmt_for(k["format"], cur)
            ws.cell(row=r, column=3, value=k["formula"])
    _widths(ws, [46, 14, 90])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# --------------------------------------------------------------------------- HTML


def _h(v) -> str:
    return html.escape(str(v)) if v is not None else ""


def _num(v, fmt: str, cur: str) -> str:
    if v is None:
        return "–"
    if fmt == "pct":
        return f"{v:.1%}"
    if fmt == "ratio":
        return f"{v:.2f}"
    return money(v, cur, precise=True)


def _var_cls(v, polarity) -> str:
    if v is None or not polarity or abs(v) < 0.005:
        return ""
    return "good" if (v > 0) == (polarity > 0) else "bad"


def to_html(report: dict) -> str:
    if report.get("kind") in ("ar", "ap"):
        return _sub_html(report)
    cur = report["workspace"]["currency"]
    co = _h(report["workspace"]["company_name"])
    kpis = "".join(
        f'<div class="kpi"><div class="kl">{_h(k["label"])}</div><div class="kv">{_num(k["value"], k["format"], cur)}</div>'
        f'<div class="kd {_var_cls(k["delta"], k["polarity"])}">'
        f'{("%+.1f%%" % (k["delta_pct"] * 100)) if k["delta_pct"] is not None else _num(k["delta"], k["format"], cur)} vs prior</div></div>'
        for k in report["kpis"])
    bullets = "".join(f'<li class="{b["tone"]}">{_h(b["text"])}</li>' for b in report["narrative"]["bullets"])
    pnl = []
    for r in report["pnl"]:
        if r["kind"] == "header":
            pnl.append(f'<tr class="hdr"><td colspan="7">{_h(r["label"])}</td></tr>')
            continue
        f = r["format"]
        pnl.append(
            f'<tr class="{r["kind"]} l{r["level"]}"><td>{_h(r["label"])}</td><td>{_num(r["current"], f, cur)}</td>'
            f'<td>{_num(r["prior"], f, cur)}</td><td class="{_var_cls(r["var"], r["polarity"])}">{_num(r["var"], f, cur)}</td>'
            f'<td>{_num(r["budget"], f, cur)}</td><td class="{_var_cls(r["bud_var"], r["polarity"])}">{_num(r["bud_var"], f, cur)}</td>'
            f'<td>{_num(r["ytd"], f, cur)}</td></tr>')
    flux = "".join(
        f'<tr><td>{_h(a["code"])} · {_h(a["name"])}</td><td>{_num(a["current"], "money", cur)}</td>'
        f'<td class="{_var_cls(a["var"], a["polarity"])}">{_num(a["var"], "money", cur)}</td>'
        f'<td class="{_var_cls(a["bud_var"], a["polarity"])}">{_num(a["bud_var"], "money", cur)}</td>'
        f'<td class="note">{_h(a["note"].get("text")) or "<em>Needs explanation</em>"}</td></tr>'
        for a in report["flux"]["items"])
    checks = "".join(f'<li class="st-{c["status"]}"><b>{c["status"].upper()}</b> {_h(c["label"])} — {_h(c["detail"])}</li>'
                     for c in report["checks"])
    sc = report["score"]
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{co} · {_h(report["period_label"])} month-end report</title>
<style>
:root{{--ink:#191919;--muted:#666;--line:#e7e5df;--good:#006c10;--bad:#c62828;--bg:#fbfaf7}}
*{{box-sizing:border-box}}body{{font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--ink);background:var(--bg);margin:0;padding:48px}}
main{{max-width:980px;margin:auto}}h1{{font-size:28px;margin:0;letter-spacing:-.02em}}h2{{font-size:15px;margin:40px 0 12px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted)}}
.sub{{color:var(--muted);margin:4px 0 24px}}.headline{{font-size:18px;font-weight:600;margin:0 0 8px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}}
.kpi{{background:#fff;border:1px solid var(--line);border-radius:12px;padding:14px}}.kl{{color:var(--muted);font-size:12px}}.kv{{font-size:22px;font-weight:600}}.kd{{font-size:12px;color:var(--muted)}}
.good{{color:var(--good)}}.bad{{color:var(--bad)}}
ul.nar{{padding-left:18px}}ul.nar li{{margin:4px 0}}
table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);border-radius:12px;overflow:hidden}}
td,th{{padding:7px 12px;text-align:right;font-variant-numeric:tabular-nums;border-bottom:1px solid var(--line)}}td:first-child,th:first-child{{text-align:left}}
th{{font-size:12px;color:var(--muted);font-weight:500;background:#f6f5f1}}
tr.total td,tr.grand td,tr.subtotal td{{font-weight:600;background:#faf9f6}}tr.grand td{{border-top:2px solid var(--ink)}}tr.ratio td{{color:var(--muted);font-style:italic}}
tr.hdr td{{font-weight:600;color:var(--muted)}}tr.l1 td:first-child{{padding-left:28px}}td.note{{text-align:left;max-width:320px}}
ul.checks{{list-style:none;padding:0}}ul.checks li{{padding:6px 0;border-bottom:1px solid var(--line)}}.st-pass b{{color:var(--good)}}.st-fail b{{color:var(--bad)}}.st-warn b{{color:#9a6700}}.st-info b{{color:var(--muted)}}
.score{{float:right;text-align:right}}.score b{{font-size:28px}}
@media print{{body{{padding:0;background:#fff}}h2{{break-after:avoid}}table{{break-inside:auto}}}}
</style></head><body><main>
<div class="score"><b>{sc["value"]}</b>/100<div class="sub">{_h(sc["grade"])}</div></div>
<h1>{co}</h1><p class="sub">Month-end report · {_h(report["period_label"])} · {_h(cur)}</p>
<p class="headline">{_h(report["narrative"]["headline"])}</p>
<div class="kpis">{kpis}</div>
<h2>Commentary</h2><ul class="nar">{bullets}</ul>
<h2>Income statement</h2>
<table><thead><tr><th></th><th>Actual</th><th>Prior</th><th>Var</th><th>Budget</th><th>Var vs bud</th><th>YTD</th></tr></thead><tbody>{"".join(pnl)}</tbody></table>
<h2>Material variances ({report["flux"]["explained"]}/{report["flux"]["total"]} explained)</h2>
<table><thead><tr><th>Account</th><th>Actual</th><th>vs prior</th><th>vs budget</th><th>Explanation</th></tr></thead><tbody>{flux or '<tr><td colspan="5">No material variances.</td></tr>'}</tbody></table>
<h2>Controls</h2><ul class="checks">{checks}</ul>
<p class="sub">Generated by CloseLoop.</p>
</main></body></html>"""


# --------------------------------------------------------------------------- AR / AP


def _kpi_text(k: dict, cur: str) -> str:
    v = k["value"]
    if v is None:
        return "–"
    return {"pct": f"{v:.1%}", "days": f"{v:.0f} days", "count": f"{v:.0f}"}.get(k["format"], money(v, cur))


def _sub_excel(r: dict) -> bytes:
    cur, v = r["workspace"]["currency"], r["vocab"]
    mfmt = _money_fmt(cur)
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    row = _title(ws, r, f"{v['title']} aging pack · as of {r['as_of']}")
    ws.cell(row=row, column=1, value=r["narrative"]["headline"]).font = Font(bold=True, size=12)
    row += 2
    _header(ws, row, ["Metric", "Value"])
    for k in r["kpis"]:
        row += 1
        ws.cell(row=row, column=1, value=k["label"])
        ws.cell(row=row, column=2, value=_kpi_text(k, cur)).alignment = Alignment(horizontal="right")
    row += 2
    ws.cell(row=row, column=1, value="Commentary").font = Font(bold=True)
    for b in r["narrative"]["bullets"]:
        row += 1
        c = ws.cell(row=row, column=1, value="• " + b["text"])
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
        ws.row_dimensions[row].height = 30
    _widths(ws, [48, 18, 14, 14])

    ws = wb.create_sheet("Aging")
    row = _title(ws, r, "Aging buckets")
    _header(ws, row, ["Bucket", "Open amount", "Items", "% of total"])
    for a in r["aging"]:
        row += 1
        for j, val in enumerate([a["label"], a["amount"], a["count"], a["share"]], start=1):
            c = ws.cell(row=row, column=j, value=val)
            c.number_format = mfmt if j == 2 else PCT_FMT if j == 4 else "General"
    if r.get("allowance"):
        row += 2
        _header(ws, row, ["Allowance matrix", "Balance", "Rate", "Reserve"])
        for a in r["allowance"]["rows"]:
            row += 1
            for j, val in enumerate([a["label"], a["balance"], a["rate"], a["reserve"]], start=1):
                ws.cell(row=row, column=j, value=val).number_format = PCT_FMT if j == 3 else mfmt
        row += 1
        ws.cell(row=row, column=1, value="Suggested allowance").font = Font(bold=True)
        ws.cell(row=row, column=4, value=r["allowance"]["total"]).number_format = mfmt
    _widths(ws, [26, 16, 10, 14])

    ws = wb.create_sheet(f"By {v['party'].lower()}")
    row = _title(ws, r, f"Open balance by {v['party'].lower()}")
    hdr = [v["party"], "Open", "Current", "1-30", "31-60", "61-90", "90+", "Risk", "Avg days late", "Action note"]
    _header(ws, row, hdr)
    ws.freeze_panes = ws.cell(row=row + 1, column=2)
    for p in r["counterparties"]:
        row += 1
        b = p["buckets"]
        vals = [p["name"], p["open"], b["current"], b["d1_30"], b["d31_60"], b["d61_90"], b["d90p"],
                f"{p['risk']} ({p['risk_level']})", p["avg_days_late"], p["note"].get("text", "")]
        for j, val in enumerate(vals, start=1):
            c = ws.cell(row=row, column=j, value=val)
            if 2 <= j <= 7:
                c.number_format = mfmt
        if p["risk_level"] == "high":
            ws.cell(row=row, column=8).font = Font(bold=True, color=BAD)
    _widths(ws, [32, 14, 13, 13, 13, 13, 13, 14, 14, 50])

    ws = wb.create_sheet("Overdue items")
    row = _title(ws, r, "Oldest overdue documents")
    _header(ws, row, [v["party"], v["doc"], "Doc date", "Due date", "Days overdue", "Open"])
    for it in r["items"]:
        row += 1
        for j, val in enumerate([it["counterparty"], it["doc_no"], it["doc_date"], it["due_date"], it["days_past_due"],
                                 it["open"]], start=1):
            c = ws.cell(row=row, column=j, value=val)
            if j == 6:
                c.number_format = mfmt
    _widths(ws, [32, 14, 12, 12, 13, 14])

    ws = wb.create_sheet("Cash forecast")
    row = _title(ws, r, f"Expected {v['flow']}")
    _header(ws, row, ["Week starting", "Amount"])
    for w in r["forecast"]["weeks"]:
        row += 1
        ws.cell(row=row, column=1, value=w["start"])
        ws.cell(row=row, column=2, value=w["amount"]).number_format = mfmt
    row += 1
    ws.cell(row=row, column=1, value="Later")
    ws.cell(row=row, column=2, value=r["forecast"]["later"]).number_format = mfmt
    if r["duplicates"]:
        row += 2
        _header(ws, row, ["Possible duplicate", "Documents", "Amount", "Reason"])
        for d in r["duplicates"]:
            row += 1
            for j, val in enumerate([d["counterparty"], ", ".join(d["docs"]), d["amount"], d["reason"]], start=1):
                ws.cell(row=row, column=j, value=val).number_format = mfmt if j == 3 else "General"
    _widths(ws, [30, 22, 14, 28])

    ws = wb.create_sheet("Controls")
    row = _title(ws, r, "Checks & checklist")
    _header(ws, row, ["Check", "Status", "Detail"])
    for c in r["checks"]:
        row += 1
        ws.cell(row=row, column=1, value=c["label"])
        ws.cell(row=row, column=2, value=c["status"].upper()).font = Font(bold=True, color={"pass": GOOD, "fail": BAD}.get(c["status"], MUTED))
        ws.cell(row=row, column=3, value=c["detail"])
    row += 2
    _header(ws, row, ["Checklist task", "Done", "How"])
    for c in r["checklist"]:
        row += 1
        ws.cell(row=row, column=1, value=c["label"])
        ws.cell(row=row, column=2, value="✓" if c["done"] else "—")
        ws.cell(row=row, column=3, value="Automatic" if c["auto"] else "Manual sign-off")
    _widths(ws, [48, 12, 80])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _sub_html(r: dict) -> str:
    cur, v = r["workspace"]["currency"], r["vocab"]
    co = _h(r["workspace"]["company_name"])
    kpis = "".join(f'<div class="kpi"><div class="kl">{_h(k["label"])}</div><div class="kv">{_h(_kpi_text(k, cur))}</div></div>'
                   for k in r["kpis"])
    aging = "".join(f'<tr><td>{_h(a["label"])}</td><td>{money(a["amount"], cur, precise=True)}</td><td>{a["count"]}</td>'
                    f'<td>{_share(a["share"])}</td></tr>' for a in r["aging"])
    parties = "".join(
        f'<tr><td>{_h(p["name"])}</td><td>{money(p["open"], cur, precise=True)}</td><td>{money(p["overdue"], cur, precise=True)}</td>'
        f'<td class="{"bad" if p["risk_level"] == "high" else ""}">{p["risk"]}</td><td class="note">{_h(p["note"].get("text", ""))}</td></tr>'
        for p in r["counterparties"][:25])
    bullets = "".join(f'<li>{_h(b["text"])}</li>' for b in r["narrative"]["bullets"])
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{co} · {_h(v['title'])} · {_h(r['period_label'])}</title>
<style>body{{font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;color:#191919;background:#fbfaf7;margin:0;padding:48px}}main{{max-width:980px;margin:auto}}
h1{{margin:0;font-size:28px}}h2{{font-size:14px;text-transform:uppercase;letter-spacing:.06em;color:#666;margin:36px 0 10px}}.sub{{color:#666}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}}.kpi{{background:#fff;border:1px solid #e7e5df;border-radius:12px;padding:14px}}
.kl{{color:#666;font-size:12px}}.kv{{font-size:21px;font-weight:600}}table{{width:100%;border-collapse:collapse;background:#fff}}td,th{{padding:7px 12px;border-bottom:1px solid #eee;text-align:right;font-variant-numeric:tabular-nums}}
td:first-child,th:first-child{{text-align:left}}th{{font-size:12px;color:#666;font-weight:500}}.bad{{color:#c62828;font-weight:600}}td.note{{text-align:left}}</style></head>
<body><main><h1>{co}</h1><p class="sub">{_h(v['title'])} aging · as of {_h(r['as_of'])} · {_h(cur)}</p><p><b>{_h(r['narrative']['headline'])}</b></p>
<div class="kpis">{kpis}</div><h2>Commentary</h2><ul>{bullets}</ul>
<h2>Aging</h2><table><thead><tr><th>Bucket</th><th>Open</th><th>Items</th><th>Share</th></tr></thead><tbody>{aging}</tbody></table>
<h2>{_h(v['parties'])}</h2><table><thead><tr><th>{_h(v['party'])}</th><th>Open</th><th>Overdue</th><th>Risk</th><th>Note</th></tr></thead><tbody>{parties}</tbody></table>
<p class="sub">Close confidence {r['score']['value']}/100 · Generated by CloseLoop.</p></main></body></html>"""


def _share(x) -> str:
    return "" if x is None else f"{x:.1%}"


def markdown_html(md: str, title: str) -> str:
    """Printable HTML from the memo Markdown (headings, bullets, numbered lists, tables, bold)."""
    import re

    def inline(t: str) -> str:
        return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", re.sub(r"(?<!\*)_(.+?)_(?!\w)", r"<i>\1</i>", _h(t)))

    out, lines, i = [], md.splitlines(), 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("#"):
            n = len(ln) - len(ln.lstrip("#"))
            out.append(f"<h{n}>{inline(ln[n:].strip())}</h{n}>")
            i += 1
        elif ln.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append([c.strip() for c in lines[i].strip("|").split("|")])
                i += 1
            head, body = rows[0], [r for r in rows[1:] if not all(set(c) <= set("-: ") for c in r)]
            out.append("<table><thead><tr>" + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in body)
                       + "</tbody></table>")
        elif re.match(r"^(- |\d+\. )", ln):
            tag = "ol" if ln[0].isdigit() else "ul"
            items = []
            while i < len(lines) and re.match(r"^(- |\d+\. )", lines[i]):
                text = re.sub(r"^(- |\d+\. )", "", lines[i])
                items.append(f"<li>{inline(text)}</li>")
                i += 1
            out.append(f"<{tag}>{''.join(items)}</{tag}>")
        else:
            if ln.strip():
                out.append(f"<p>{inline(ln)}</p>")
            i += 1
    style = ("body{font:14px/1.55 system-ui,-apple-system,'Segoe UI',sans-serif;color:#191919;background:#fbfaf7;margin:0;"
             "padding:48px}main{max-width:900px;margin:auto;background:#fff;padding:40px 48px;border:1px solid #e6e3dc;"
             "border-radius:12px}h1{font-size:24px;margin:0 0 12px}h2{font-size:16px;margin:26px 0 8px}"
             "table{border-collapse:collapse;width:100%;margin:8px 0;font-variant-numeric:tabular-nums}"
             "th,td{padding:6px 10px;border-bottom:1px solid #ecebe6;text-align:right}th:first-child,td:first-child"
             "{text-align:left}th{color:#666;font-weight:520;font-size:12px}@media print{body{padding:0;background:#fff}"
             "main{border:0;padding:0}}")
    return (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>{_h(title)}</title><style>{style}</style>"
            f"</head><body><main>{''.join(out)}</main></body></html>")


def rec_excel(r: dict) -> bytes:
    """Bank reconciliation workpaper: Statement, Reconciling items, Matches, Checks."""
    cur = r["workspace"]["currency"]
    mfmt = _money_fmt(cur)
    st = r["statement"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Reconciliation"
    row = _title(ws, r, "Bank reconciliation")
    ws.cell(row=row, column=1, value=r["narrative"]["headline"]).font = Font(bold=True, size=12)
    lines = [("Balance per bank statement", st["bank_closing"], True), ("Add: deposits in transit", st["add_deposits_in_transit"], False),
             ("Less: outstanding payments", -(st["less_outstanding_payments"] or 0), False),
             ("Adjusted bank balance", st["adjusted_bank"], True), (None, None, False),
             ("Balance per general ledger", st["gl_closing"], True),
             ("Add: bank credits not in GL", st["add_bank_credits_not_in_gl"], False),
             ("Less: bank charges not in GL", -(st["less_bank_charges_not_in_gl"] or 0), False),
             ("Adjusted GL balance", st["adjusted_gl"], True), (None, None, False),
             ("Unexplained difference", st["difference"], True)]
    row += 2
    for label, v, bold in lines:
        row += 1
        if label is None:
            continue
        ws.cell(row=row, column=1, value=label).font = Font(bold=bold)
        c = ws.cell(row=row, column=2, value=v)
        c.number_format, c.font = mfmt, Font(bold=bold, color=BAD if label.startswith("Unexplained") and v else INK)
    for n in st.get("notes") or []:
        row += 1
        ws.cell(row=row, column=1, value=n).font = Font(italic=True, color=MUTED)
    _widths(ws, [44, 18])

    ws = wb.create_sheet("Reconciling items")
    _header(ws, 1, ["Side", "ID", "Date", "Description", "Reference", "Amount", "Category", "Age (days)", "Note", "Review"])
    i = 1
    for side, items in (("Bank", r["unmatched_bank"]), ("GL", r["unmatched_gl"])):
        for x in items:
            i += 1
            vals = [side, x["id"], x["date"], x["description"], x["ref"], x["amount"], x["category"], x.get("age_days"),
                    x.get("note", ""), (x.get("review") or {}).get("text", "")]
            for j, v in enumerate(vals, start=1):
                c = ws.cell(row=i, column=j, value=v)
                if j == 6:
                    c.number_format = mfmt
    _widths(ws, [8, 8, 12, 40, 14, 16, 26, 11, 36, 36])
    ws.freeze_panes = "A2"

    ws = wb.create_sheet("Matches")
    _header(ws, 1, ["Match", "Rule", "Confidence", "Amount", "Days apart", "Bank lines", "GL lines"])
    for i, m in enumerate(r["matches"], start=2):
        vals = [m["id"], m["rule_label"], m["confidence"], m["amount"], m["days_apart"],
                "; ".join(f"{b['date']} {b['description']}" for b in m["bank"]),
                "; ".join(f"{g['date']} {g['description']}" for g in m["gl"])]
        for j, v in enumerate(vals, start=1):
            c = ws.cell(row=i, column=j, value=v)
            c.number_format = mfmt if j == 4 else ("0%" if j == 3 else c.number_format)
    _widths(ws, [8, 22, 11, 16, 11, 50, 50])
    ws.freeze_panes = "A2"

    ws = wb.create_sheet("Checks")
    _header(ws, 1, ["Check", "Status", "Detail"])
    for i, c in enumerate(r["checks"], start=2):
        ws.cell(row=i, column=1, value=c["label"])
        ws.cell(row=i, column=2, value=c["status"].upper()).font = Font(bold=True, color=GOOD if c["status"] == "pass" else BAD)
        ws.cell(row=i, column=3, value=c["detail"])
    _widths(ws, [44, 10, 80])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
