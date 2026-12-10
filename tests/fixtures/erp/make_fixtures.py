"""Generate synthetic ERP / accounting-system export fixtures for ``tests/test_ingest_erp.py``.

Every company name and figure here is fictional. The files imitate the *layout* of
common exports (title rows, section rows, footers, number formats), not real data.

    python tests/fixtures/erp/make_fixtures.py
"""

from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook

HERE = Path(__file__).resolve().parent

# (code, name, closing balance in cents; debit positive). Retained earnings is the plug.
CHART: list[tuple[str, str, int]] = [
    ("1000", "Operating Bank", 8_425_035), ("1010", "Savings Account", 4_000_000),
    ("1100", "Accounts Receivable", 6_241_080), ("1200", "Prepaid Expenses", 780_000),
    ("1500", "Equipment", 4_560_000), ("1510", "Accumulated Depreciation", -1_235_000),
    ("2000", "Accounts Payable", -2_894_015), ("2100", "Accrued Liabilities", -980_000),
    ("2200", "Sales Tax Payable", -521_540), ("2300", "Payroll Liabilities", -1_142_000),
    ("2700", "Loan Payable", -3_000_000), ("3000", "Share Capital", -5_000_000),
    ("3100", "Retained Earnings", 0), ("4000", "Product Revenue", -24_860_000),
    ("4100", "Service Revenue", -7_315_000), ("4900", "Discounts Given", 312_000),
    ("5000", "Cost of Goods Sold", 11_248_025), ("5100", "Freight In", 431_000),
    ("6010", "Advertising", 985_000), ("6100", "Salaries", 9_640_000),
    ("6110", "Payroll Taxes", 821_060), ("6200", "Rent", 2_200_000),
    ("6300", "Utilities", 348_020), ("6400", "Software Subscriptions", 612_000),
    ("6500", "Insurance", 440_000), ("6600", "Professional Fees", 735_000),
    ("6700", "Travel", 296_075), ("6800", "Depreciation Expense", 495_000),
    ("7000", "Interest Expense", 125_000), ("7100", "Bank Fees", 34_560),
]
_plug = -sum(c for _, _, c in CHART)
CHART = [(k, n, _plug if k == "3100" else c) for k, n, c in CHART]
assert sum(c for _, _, c in CHART) == 0


def us(cents: int, dollar: bool = False) -> str:
    """12345 -> '123.45' with thousands commas (optionally $)."""
    s = f"{abs(cents) / 100:,.2f}"
    return ("$" if dollar else "") + s


def eu(cents: int) -> str:
    """-123456 -> '1.234,56-' (SAP: '.' thousands, ',' decimals, trailing minus)."""
    s = f"{abs(cents) / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return s + ("-" if cents < 0 else "")


def write_csv(name: str, rows: list[list[object]], delimiter: str = ",") -> None:
    buf = io.StringIO()
    csv.writer(buf, delimiter=delimiter, lineterminator="\n").writerows(rows)
    (HERE / name).write_text(buf.getvalue(), encoding="utf-8")


def save_wb(wb: Workbook, name: str) -> None:
    for ws in wb.worksheets:  # fixed metadata keeps the files reproducible-ish
        ws.sheet_view.tabSelected = ws is wb.worksheets[0]
    wb.properties.created = wb.properties.modified = datetime(2026, 12, 1)
    wb.save(HERE / name)


# --------------------------------------------------------------------------- QuickBooks Online

def quickbooks() -> None:
    names = {"3000": None, "7100": None, "6100": "6000 Payroll Expenses:6100 Salaries",
             "6110": "6000 Payroll Expenses:6110 Payroll Taxes"}
    no_code = {"3000": "Opening Balance Equity", "7100": "Bank Service Charges"}
    rows: list[list[object]] = [["Kestrel Outfitters LLC"], ["Trial Balance"], ["November 1-30, 2026"], [],
                                ["", "Debit", "Credit"]]
    dr = cr = 0
    for code, name, c in CHART:
        label = no_code.get(code) or names.get(code) or f"{code} {name}"
        rows.append([label, us(c, True) if c > 0 else "", us(-c, True) if c < 0 else ""])
        dr, cr = dr + max(c, 0), cr + max(-c, 0)
    rows += [["TOTAL", us(dr, True), us(cr, True)], [], [],
             ["Accrual Basis Monday, December 7, 2026 10:15 AM GMT-08:00"]]
    write_csv("QBO_Trial_Balance_Kestrel_Outfitters.csv", rows)


# --------------------------------------------------------------------------- Xero

XERO = [  # section, code, name, month cents, ytd cents
    ("Revenue", "200", "Sales", -2_150_000, -24_860_000),
    ("Revenue", "260", "Other Revenue", -610_000, -7_315_000),
    ("Direct Costs", "310", "Cost of Goods Sold", 990_000, 11_248_025),
    ("Expense", "400", "Advertising", 85_000, 985_000),
    ("Expense", "404", "Bank Fees", 3_100, 34_560),
    ("Expense", "416", "Depreciation", 45_000, 495_000),
    ("Expense", "429", "General Expenses", 12_500, 140_000),
    ("Expense", "433", "Insurance", 40_000, 440_000),
    ("Expense", "437", "Interest Expense", 11_400, 125_000),
    ("Expense", "469", "Rent", 200_000, 2_200_000),
    ("Expense", "477", "Wages and Salaries", 880_000, 9_640_000),
    ("Expense", "478", "Superannuation", 75_000, 821_060),
    ("Expense", "489", "Telephone & Internet", 31_000, 348_020),
    ("Expense", "493", "Travel - National", 27_000, 296_075),
    ("Assets", "", "Business Bank Account", 0, 8_425_035),
    ("Assets", "610", "Accounts Receivable", 160_000, 6_241_080),
    ("Assets", "620", "Prepayments", -65_000, 780_000),
    ("Assets", "710", "Office Equipment", 0, 4_560_000),
    ("Assets", "711", "Less Accumulated Depreciation on Office Equipment", -45_000, -1_235_000),
    ("Liabilities", "800", "Accounts Payable", -120_000, -2_894_015),
    ("Liabilities", "820", "GST", -47_000, -521_540),
    ("Liabilities", "825", "Employee Tax Payable", -95_000, -1_142_000),
    ("Liabilities", "900", "Loan", 250_000, -3_000_000),
    ("Equity", "960", "Retained Earnings", 0, 0),
    ("Equity", "970", "Owner A Share Capital", 0, -5_000_000),
]


def xero() -> None:
    rows = list(XERO)
    # plug month to the bank and ytd to retained earnings so both column pairs balance
    bank = next(i for i, r in enumerate(rows) if r[2] == "Business Bank Account")
    rows[bank] = (*rows[bank][:3], -sum(r[3] for r in rows), rows[bank][4])
    re_i = next(i for i, r in enumerate(rows) if r[2] == "Retained Earnings")
    rows[re_i] = (*rows[re_i][:4], -sum(r[4] for r in rows))
    wb = Workbook()
    ws = wb.active
    ws.title = "Trial Balance"
    for line in (["Trial Balance"], ["Harbour Lane Studio Limited"], ["As at 30 November 2026"], []):
        ws.append(line)
    ws.append(["Account", "Account Code", "Debit", "Credit", "YTD Debit", "YTD Credit"])
    section = None
    for sec, code, name, m, y in rows:
        if sec != section:
            ws.append([sec])
            section = sec
        ws.append([name, code or None, m / 100 if m > 0 else None, -m / 100 if m < 0 else None,
                   y / 100 if y > 0 else None, -y / 100 if y < 0 else None])
    tot = [sum(max(r[i], 0) for r in rows) / 100 for i in (3, 4)]
    ws.append(["Total", None, tot[0], tot[0], tot[1], tot[1]])
    save_wb(wb, "Xero_TrialBalance_Harbour_Lane.xlsx")


# --------------------------------------------------------------------------- NetSuite

def netsuite() -> None:
    parents = {"5": "5000 Cost of Sales", "6": "6000 Operating Expenses", "7": "7000 Other Expenses"}
    rows: list[list[object]] = [["Northwind Analytics Inc."], ["Trial Balance"], ["Parent Company (Consolidated)"],
                                [], ["Account", "Debit", "Credit"]]
    dr = cr = 0
    for code, name, c in CHART:
        label = f"{parents[code[0]]} : {code} {name}" if code[0] in parents else f"{code} - {name}"
        if code == "1510":  # contra asset shown as a negative debit in parentheses
            rows.append([label, f"({us(-c)})", ""])
            dr += c
            continue
        rows.append([label, us(c) if c > 0 else "", us(-c) if c < 0 else ""])
        dr, cr = dr + max(c, 0), cr + max(-c, 0)
    rows.append(["Total", f"${us(dr)}", f"${us(cr)}"])
    write_csv("NetSuite_TrialBalance_2026-11.csv", rows)


# --------------------------------------------------------------------------- SAP S/4

def sap() -> None:
    header = ["G/L Account", "G/L Acct Long Text", "Company Code", "Fiscal Year", "Posting Period",
              "Balance carryforward", "Debit balance", "Credit balance", "Accumulated balance"]
    lines = [["G/L Account Balances"], ["Lumen Werkstatt GmbH"], [], header]
    moves = []
    for code, _name, c in CHART:
        bs = code[0] in "123"
        moves.append(round(c * 0.08) if bs else round(c / 11))
    bank = next(i for i, (k, _, _) in enumerate(CHART) if k == "1000")
    moves[bank] -= sum(moves)
    for (code, name, c), mv in zip(CHART, moves, strict=True):
        sap_code = f"{code}00"
        cf = c - mv
        if code[0] not in "123":
            cf, mv = 0, c  # P&L opens the fiscal year at zero
        debit, credit = (mv, 0) if mv >= 0 else (0, -mv)
        lines.append([sap_code, name, "1000", "2026", "011", eu(cf), eu(debit), eu(credit), eu(c)])
    write_csv("SAP_S4_GL_Balances.txt", lines, delimiter="\t")


# --------------------------------------------------------------------------- Sage

SAGE = [("0030", "Office Equipment and IT", 1_850_000), ("0031", "Office Equipment Depreciation", -462_500),
        ("1100", "Debtors Control Account", 2_744_000), ("1200", "Bank Current Account", 3_120_475),
        ("1230", "Petty Cash", 25_000), ("2100", "Creditors Control Account", -1_587_210),
        ("2200", "Sales Tax Control Account", -684_300), ("2201", "Purchase Tax Control Account", 211_840),
        ("2210", "P.A.Y.E.", -298_000), ("3000", "Ordinary Shares", -1_000_000),
        ("3200", "Profit and Loss Account", 0), ("4000", "Sales - Joinery", -6_420_000),
        ("4010", "Sales - Fitting", -1_865_500), ("5000", "Materials Purchased", 2_976_000),
        ("7000", "Gross Wages", 2_410_000), ("7006", "Employers N.I.", 248_500),
        ("7100", "Rent", 660_000), ("7200", "Electricity", 95_640),
        ("7502", "Telephone", 31_220), ("8200", "Donations", 5_000)]


def sage() -> None:
    rows = list(SAGE)
    pl = next(i for i, r in enumerate(rows) if r[0] == "3200")
    rows[pl] = (*rows[pl][:2], -sum(r[2] for r in rows))
    out: list[list[object]] = [["Ashgrove Joinery Ltd"], ["Period Trial Balance"], ["Date From: 01/11/2026"],
                               ["Date To: 30/11/2026"], [], ["Nominal Code", "Name", "Debit", "Credit"]]
    for code, name, c in rows:
        out.append([code, name, f"{c / 100:.2f}" if c > 0 else "", f"{-c / 100:.2f}" if c < 0 else ""])
    dr = sum(max(r[2], 0) for r in rows) / 100
    out.append(["", "Totals:", f"{dr:.2f}", f"{dr:.2f}"])
    buf = io.StringIO()
    csv.writer(buf, delimiter=";", quoting=csv.QUOTE_ALL, lineterminator="\r\n").writerows(out)
    (HERE / "Sage50_Period_Trial_Balance.csv").write_text(buf.getvalue(), encoding="utf-8")


# --------------------------------------------------------------------------- monthly pivot

PIVOT_ACCOUNTS = [("1000", "Cash at Bank"), ("1100", "Trade Debtors"), ("1300", "Inventory"),
                  ("2000", "Trade Creditors"), ("2100", "Accruals"), ("2200", "VAT"),
                  ("4000", "Bread Sales"), ("4010", "Pastry Sales"), ("4020", "Wholesale Sales"),
                  ("5000", "Flour & Grain"), ("5010", "Dairy"), ("5020", "Packaging"),
                  ("6000", "Bakery Wages"), ("6010", "Shop Wages"), ("6100", "Rent"),
                  ("6200", "Gas & Electricity"), ("6300", "Van Running Costs"), ("6400", "Marketing"),
                  ("6500", "Repairs"), ("7000", "Bank Charges")]
PIVOT_MONTHS = [f"{m} 2026" for m in ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov")]


def pivot_amount(i: int, m: int) -> int:
    """Deterministic monthly activity in cents; account 1000 (cash) is the per-month plug."""
    sign = -1 if PIVOT_ACCOUNTS[i][0][0] in "24" else 1
    return sign * (((i + 3) * 7919 + (m + 1) * 104_729) % 900_000 + 50_000)


def pivot() -> None:
    grid = [[pivot_amount(i, m) for m in range(len(PIVOT_MONTHS))] for i in range(len(PIVOT_ACCOUNTS))]
    for m in range(len(PIVOT_MONTHS)):
        grid[0][m] = 0
        grid[0][m] = -sum(r[m] for r in grid)
    rows: list[list[object]] = [["Ferncroft Bakery Co."], ["General Ledger - Monthly Net Activity"],
                                ["January - November 2026"], [], ["Account", "Description", *PIVOT_MONTHS, "Total"]]
    for (code, name), vals in zip(PIVOT_ACCOUNTS, grid, strict=True):
        rows.append([code, name, *[f"{v / 100:.2f}" for v in vals], f"{sum(vals) / 100:.2f}"])
    rows.append(["Total", "", *["0.00"] * len(PIVOT_MONTHS), "0.00"])
    write_csv("GL_Monthly_Activity_FY2026.csv", rows)


# --------------------------------------------------------------------------- cover page workbook

def cover_workbook() -> None:
    wb = Workbook()
    cover = wb.active
    cover.title = "Cover"
    for line in (["Silverline Freight Pty Ltd"], ["Management Reporting Pack"], ["Period 11 2026"],
                 ["Prepared by: Group Finance"], ["Status: Draft for review"]):
        cover.append(line)
    tb = wb.create_sheet("TB")
    tb.append(["Account Number", "Account Name", "Department", "Closing Balance"])
    split = {"6100": ("Operations", "Sales"), "6200": ("Operations", "Admin"), "6010": ("Sales", None)}
    for code, name, c in CHART:
        depts = split.get(code)
        if not depts:
            tb.append([int(code), name, None, c / 100])
        elif depts[1] is None:
            tb.append([int(code), name, depts[0], c / 100])
        else:
            tb.append([int(code), name, depts[0], round(c * 0.6) / 100])
            tb.append([int(code), name, depts[1], (c - round(c * 0.6)) / 100])
    save_wb(wb, "Management_Pack_Silverline.xlsx")


def main() -> None:
    quickbooks()
    xero()
    netsuite()
    sap()
    sage()
    pivot()
    cover_workbook()


if __name__ == "__main__":
    main()
