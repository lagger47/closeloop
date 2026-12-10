"""Ingestion of real accounting-system export layouts (synthetic fixtures in tests/fixtures/erp)."""

import importlib.util
import io
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest
from openpyxl import Workbook

from closeloop.ingest import (
    IngestError,
    detect_columns,
    detect_decimal,
    ingest_bytes,
    ingest_path,
    parse_amount,
    parse_period,
    period_from_text,
    read_table,
    split_code_name,
)
from closeloop.subledger import detect_kind, peek_headers

ERP = Path(__file__).parent / "fixtures" / "erp"

QBO = ERP / "QBO_Trial_Balance_Kestrel_Outfitters.csv"
XERO = ERP / "Xero_TrialBalance_Harbour_Lane.xlsx"
NETSUITE = ERP / "NetSuite_TrialBalance_2026-11.csv"
SAP = ERP / "SAP_S4_GL_Balances.txt"
SAGE = ERP / "Sage50_Period_Trial_Balance.csv"
PIVOT = ERP / "GL_Monthly_Activity_FY2026.csv"
COVER = ERP / "Management_Pack_Silverline.xlsx"

# file, expected column map, number of accounts, periods
CASES = [
    (QBO, {"account_name": "col0", "debit": "Debit", "credit": "Credit"}, 30, ["2026-11"]),
    (XERO, {"account_code": "Account Code", "account_name": "Account", "debit": "Debit", "credit": "Credit"},
     25, ["2026-11"]),
    (NETSUITE, {"account_code": "Account", "debit": "Debit", "credit": "Credit"}, 30, ["2026-11"]),
    (SAP, {"account_code": "G/L Account", "account_name": "G/L Acct Long Text", "amount": "Accumulated balance",
           "debit": "Debit balance", "credit": "Credit balance", "period": "Posting Period",
           "fiscal_year": "Fiscal Year"}, 30, ["2026-11"]),
    (SAGE, {"account_code": "Nominal Code", "account_name": "Name", "debit": "Debit", "credit": "Credit"},
     20, ["2026-11"]),
    (PIVOT, {"account_code": "Account", "account_name": "Description", "period": "(period columns)",
             "amount": "(amount)"}, 20, [f"2026-{m:02d}" for m in range(1, 12)]),
    (COVER, {"account_code": "Account Number", "account_name": "Account Name", "department": "Department",
             "amount": "Closing Balance"}, 30, ["2026-11"]),
]


def lines_of(path: Path) -> pd.DataFrame:
    return ingest_path(path).lines


def amount(lines: pd.DataFrame, code: str, period: str | None = None) -> float:
    sel = lines[lines["account_code"] == code]
    if period:
        sel = sel[sel["period"] == period]
    return round(float(sel["amount"].sum()), 2)


@pytest.mark.parametrize("path,cmap,n_accounts,periods", CASES, ids=[c[0].stem for c in CASES])
def test_fixture_mapping_accounts_periods_and_balance(path, cmap, n_accounts, periods):
    res = ingest_path(path)
    assert res.column_map == cmap
    assert res.periods == periods
    assert res.lines["account_code"].nunique() == n_accounts
    assert len(res.lines) == res.lines[["period", "account_code", "department"]].drop_duplicates().shape[0]
    # every trial balance / every month of GL activity nets to zero
    for _, grp in res.lines.groupby("period"):
        assert abs(grp["amount"].sum()) < 0.005
    # no totals, section headings or footers survive
    names = res.lines["account_name"].str.lower()
    assert not names.str.contains(r"^total|accrual basis|^revenue$|^expense$|^assets$|^equity$").any()
    assert (res.lines["account_code"] != "").all()


@pytest.mark.parametrize("path", [c[0] for c in CASES], ids=[c[0].stem for c in CASES])
def test_fixtures_route_as_ledger(path):
    assert detect_kind(peek_headers(path.read_bytes(), path.name), path.name)[0] == "ledger"


def test_quickbooks_online():
    res = ingest_path(QBO)
    ln = res.lines.set_index("account_code")
    assert ln.loc["4000", "account_name"] == "Product Revenue"
    assert ln.loc["4000", "amount"] == -248600.0
    assert ln.loc["1000", "amount"] == 84250.35
    # Parent:Child sub-accounts keep the leaf
    assert ln.loc["6100", "account_name"] == "Salaries"
    assert ln.loc["6110", "account_name"] == "Payroll Taxes"
    # accounts without numbers use the name as the code
    assert ln.loc["Opening Balance Equity", "amount"] == -50000.0
    assert "Bank Service Charges" in ln.index
    assert any("total" in w for w in res.warnings)
    assert any("report title" in n for n in res.notes)


def test_xero():
    res = ingest_path(XERO)
    ln = res.lines.set_index("account_code")
    assert ln.loc["200", "account_name"] == "Sales"
    assert ln.loc["200", "amount"] == -21500.0  # month column, not YTD
    assert ln.loc["711", "amount"] == -450.0
    # bank account with no code in Xero falls back to its name
    assert ln.loc["Business Bank Account", "account_name"] == "Business Bank Account"
    assert not set(ln["account_name"]) & {"Revenue", "Direct Costs", "Expense", "Assets", "Liabilities", "Equity"}


def test_netsuite_codes_names_and_parentheses():
    ln = lines_of(NETSUITE).set_index("account_code")
    assert ln.loc["4000", "account_name"] == "Product Revenue"
    assert ln.loc["6100", "account_name"] == "Salaries"  # "6000 Operating Expenses : 6100 Salaries"
    assert "6000" not in ln.index
    assert ln.loc["1510", "amount"] == -12350.0  # (12,350.00) in the Debit column
    assert ln.loc["2000", "amount"] == -28940.15


def test_sap_european_numbers_and_posting_period():
    res = ingest_path(SAP)
    ln = res.lines.set_index("account_code")
    assert ln.loc["400000", "account_name"] == "Product Revenue"
    assert ln.loc["400000", "amount"] == -248600.0  # "248.600,00-"
    assert ln.loc["100000", "amount"] == 84250.35  # "84.250,35"
    assert ln.loc["151000", "amount"] == -12350.0
    assert any("comma decimals" in n for n in res.notes)
    assert res.warnings == []


def test_sage_semicolon_and_title_period():
    res = ingest_path(SAGE)
    ln = res.lines.set_index("account_code")
    assert ln.loc["0030", "amount"] == 18500.0  # leading zero kept
    assert ln.loc["4000", "account_name"] == "Sales - Joinery"
    assert ln.loc["2210", "amount"] == -2980.0
    assert res.periods == ["2026-11"]


def test_pivot_unpivots_months_and_ignores_total_column():
    raw = read_table(PIVOT.read_bytes(), PIVOT.name)
    res = ingest_path(PIVOT)
    assert len(res.lines) == 20 * 11
    totals = {str(c): float(t) for c, t in zip(raw["Account"], raw["Total"], strict=True) if str(c) != "Total"}
    for code, total in totals.items():
        assert amount(res.lines, code) == pytest.approx(total, abs=0.01)
    assert amount(res.lines, "1100", "2026-03") == pytest.approx(float(raw.loc[1, "Mar 2026"]))
    assert res.warnings == ["Ignored 1 subtotal/total row(s) so nothing is double counted."]
    assert any("Unpivoted 11" in n for n in res.notes)


def test_cover_page_workbook_uses_data_sheet_and_cover_period():
    raw = read_table(COVER.read_bytes(), COVER.name)
    assert raw.attrs["sheet"] == "TB"
    res = ingest_path(COVER)
    ln = res.lines
    assert set(ln["department"]) == {"", "Operations", "Sales", "Admin"}
    assert amount(ln, "6100") == 96400.0
    assert ln["account_code"].str.fullmatch(r"\d{4}").all()  # 1000 not "1000.0"
    assert any("cover sheet" in n for n in res.notes)


# --------------------------------------------------------------------------- unit level


@pytest.mark.parametrize("text,expected", [
    ("As at 30 November 2026", "2026-11"),
    ("As of November 30, 2026", "2026-11"),
    ("November 1-30, 2026", "2026-11"),
    ("January - November 2026", "2026-11"),
    ("January 1, 2026 - November 30, 2026", "2026-11"),
    ("Period 11 2026", "2026-11"),
    ("Period 11/2026", "2026-11"),
    ("Fiscal Year 2026 Posting Period 011", "2026-11"),
    ("Posting period 011 Fiscal year 2026", "2026-11"),
    ("Period 13 2026", "2026-12"),
    ("End of Nov 2026", "2026-11"),
    ("Date To: 30/11/2026", "2026-11"),
    ("For the period ending 11/30/2026", "2026-11"),
    (["Trial Balance", "Date From: 01/10/2026", "Date To: 30/11/2026"], "2026-11"),
    (["Printed 07/12/2026", "Balance as at 31 October 2026"], "2026-10"),
    ("Kestrel Outfitters LLC\nTrial Balance", None),
    ([], None),
])
def test_period_from_text(text, expected):
    assert period_from_text(text) == expected


def test_parse_period_date_ranges():
    assert parse_period("November 1-30, 2026") == "2026-11"
    assert parse_period("30 November 2026") == "2026-11"


@pytest.mark.parametrize("raw,expected", [
    ("1.234,56", 1234.56), ("1.234,56-", -1234.56), ("(1.234,56)", -1234.56), ("12,5", 12.5),
    ("1.234.567", 1234567.0), ("€ 1.234,56", 1234.56), ("1 234,56", 1234.56),
    # US formats are unchanged
    ("1,234.56", 1234.56), ("1,234", 1234.0), ("1,000,000", 1000000.0), ("$3,400", 3400.0), ("1.5", 1.5),
])
def test_parse_amount_number_formats(raw, expected):
    assert parse_amount(raw) == expected


def test_parse_amount_forced_decimal():
    assert parse_amount("1.234", decimal=",") == 1234.0
    assert parse_amount("1.234", decimal=".") == 1.234
    assert parse_amount("1,234", decimal=",") == 1.234


def test_detect_decimal():
    assert detect_decimal(["1.234,56", "12,00-", "7.000,00", None, 3.5]) == ","
    assert detect_decimal(["1,234.56", "12.00", "(7,000.00)"]) == "."
    assert detect_decimal([]) == "."


def test_european_file_reads_ambiguous_values_as_thousands():
    csv = b"Konto;Bezeichnung;Saldo\n4000;Umsatz;1.234\n1000;Bank;1.234,50-\n"
    res = ingest_bytes(csv, "x_2026-11.csv", column_map={"account_code": "Konto", "account_name": "Bezeichnung",
                                                          "amount": "Saldo"})
    assert res.lines.set_index("account_code")["amount"].to_dict() == {"4000": 1234.0, "1000": -1234.5}


def test_us_file_keeps_us_parsing():
    csv = b'Account,Name,Balance\n4000,Sales,"-1,234"\n1000,Cash,1.234\n6000,Rent,"1,234.50"\n'
    ln = ingest_bytes(csv, "TB_2026-11.csv").lines.set_index("account_code")["amount"]
    assert ln.to_dict() == {"4000": -1234.0, "1000": 1.23, "6000": 1234.5}


@pytest.mark.parametrize("raw,expected", [
    ("4000 - Product Revenue", ("4000", "Product Revenue")),
    ("4000 Sales", ("4000", "Sales")),
    ("6000 Operating Expenses : 6100 Salaries", ("6100", "Salaries")),
    ("6000 Payroll Expenses:6110 Payroll Taxes", ("6110", "Payroll Taxes")),
    ("6100-01 Travel", ("6100-01", "Travel")),
    ("Sales", None), ("4000", None),
    ("Accrual Basis Monday, December 7, 2026 10:15 AM", None),
])
def test_split_code_name(raw, expected):
    assert split_code_name(raw) == expected


def test_detect_columns_prefers_specific_account_headers():
    assert detect_columns(["Account", "Account Code", "Debit", "Credit", "YTD Debit", "YTD Credit"]) == {
        "account_code": "Account Code", "account_name": "Account", "debit": "Debit", "credit": "Credit"}
    m = detect_columns(["G/L Account", "G/L Acct Long Text", "Fiscal Year", "Posting Period", "Accumulated balance"])
    assert m["account_code"] == "G/L Account" and m["fiscal_year"] == "Fiscal Year"
    # fiscal year is exact-only: "Prior Year" is not a year column
    assert "fiscal_year" not in detect_columns(["Account", "Current Year", "Prior Year"])


def test_period_precedence():
    body = b"Trial Balance\nAs at 31 October 2026\n\nAccount,Name,Balance\n4000,Sales,-10\n1000,Cash,10\n"
    assert ingest_bytes(body, "tb.csv").periods == ["2026-10"]  # title
    assert ingest_bytes(body, "TB_2026-09.csv").periods == ["2026-09"]  # filename beats title
    assert ingest_bytes(body, "TB_2026-09.csv", period="2026-08").periods == ["2026-08"]  # explicit wins
    no_title = b"Account,Name,Balance\n4000,Sales,-10\n"
    with pytest.raises(IngestError, match="which month"):
        ingest_bytes(no_title, "tb.csv")


def test_numeric_period_column_uses_year_from_filename():
    csv = b"Account,Name,Period,Amount\n4000,Sales,10,-5\n4000,Sales,11,-6\n"
    assert ingest_bytes(csv, "GL_FY2026.csv").periods == ["2026-10", "2026-11"]


def test_iso_pivot_and_excel_date_headers():
    csv = b"Account,Account Name,2026-01,2026-02,FY Total\n4000,Sales,-10,-20,-30\n1000,Cash,10,20,30\n"
    res = ingest_bytes(csv, "pivot.csv")
    assert res.periods == ["2026-01", "2026-02"]
    assert amount(res.lines, "4000", "2026-02") == -20.0

    wb = Workbook()
    ws = wb.active
    ws.append(["GL Code", "Description", datetime(2026, 1, 31), datetime(2026, 2, 28), "Total"])
    ws.append([4000, "Sales", -10, -20, -30])
    ws.append([1000, "Cash", 10, 20, 30])
    buf = io.BytesIO()
    wb.save(buf)
    res = ingest_bytes(buf.getvalue(), "pivot.xlsx")
    assert res.periods == ["2026-01", "2026-02"]
    assert amount(res.lines, "1000", "2026-01") == 10.0


def test_comparative_columns_are_not_a_pivot():
    csv = b"Account,Name,Balance,Budget\n4000,Sales,-10,-12\n"
    res = ingest_bytes(csv, "TB_2026-11.csv")
    assert res.column_map["amount"] == "Balance" and res.lines["budget"].tolist() == [-12.0]


def test_existing_code_name_columns_are_not_split():
    csv = b"Account,Account Name,Amount\n4000,Sales : Online,-10\n"
    ln = ingest_bytes(csv, "TB_2026-11.csv").lines
    assert ln.loc[0, "account_code"] == "4000" and ln.loc[0, "account_name"] == "Sales : Online"


def test_generator_reproduces_committed_text_fixtures(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("make_fixtures", ERP / "make_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "HERE", tmp_path)
    mod.main()
    for p in (QBO, NETSUITE, SAP, SAGE, PIVOT):
        assert (tmp_path / p.name).read_bytes() == p.read_bytes(), p.name
