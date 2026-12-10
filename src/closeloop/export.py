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
