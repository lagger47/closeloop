import io

import pandas as pd
import pytest

from closeloop.ingest import (
    IngestError,
    clean_code,
    detect_columns,
    ingest_bytes,
    normalize_header,
    parse_amount,
    parse_period,
)


@pytest.mark.parametrize("raw,expected", [
    ("(1,200.50)", -1200.5), ("1,000 CR", -1000.0), ("1,000 DR", 1000.0), ("-", 0.0), ("", 0.0),
    ("$3,400", 3400.0), ("500-", -500.0), (12.5, 12.5), (None, 0.0), ("€ 2 000", 2000.0), (float("nan"), 0.0),
])
def test_parse_amount(raw, expected):
    assert parse_amount(raw) == expected


def test_parse_amount_rejects_text():
    with pytest.raises(ValueError):
        parse_amount("hello")
    with pytest.raises(ValueError):
        parse_amount("12%")


@pytest.mark.parametrize("raw,expected", [
    ("TB_2026-03", "2026-03"), ("tb_march_2026", "2026-03"), ("Mar-26", "2026-03"), ("03/2026", "2026-03"),
    ("2026 Mar", "2026-03"), ("Dec 31 2026", "2026-12"), ("202611", "2026-11"), ("2026-3", "2026-03"),
    ("31/12/2026", "2026-12"), ("September 2025", "2025-09"), (pd.Timestamp("2026-07-31"), "2026-07"),
    ("trial balance", None), ("", None), (None, None),
])
def test_parse_period(raw, expected):
    assert parse_period(raw) == expected


def test_header_detection_variants():
    m = detect_columns(["GL Code", "Account Description", "Cost Centre", "Dr", "Cr", "Plan", "Posting Period"])
    assert m == {"account_code": "GL Code", "account_name": "Account Description", "department": "Cost Centre",
                 "debit": "Dr", "credit": "Cr", "budget": "Plan", "period": "Posting Period"}
    assert normalize_header("  Account_No. ") == "account no"


def test_clean_code():
    assert clean_code(4000.0) == "4000"
    assert clean_code("4000.0") == "4000"
    assert clean_code(" 6100-01 ") == "6100-01"
    assert clean_code(None) == ""


def test_csv_with_title_rows_totals_and_dupes():
    csv = (
        b"Acme Ltd\nTrial Balance March 2026\n\n"
        b"Account,Description,Debit,Credit\n"
        b"1000,Cash,\"1,000.00\",\n4000,Sales,,\"1,500.00\"\n6000,Rent,250,\n6000,Rent,250,\n"
        b"Total,,1500,1500\n"
    )
    res = ingest_bytes(csv, "TB_2026-03.csv")
    assert res.periods == ["2026-03"]
    assert len(res.lines) == 3
    rent = res.lines.set_index("account_code").loc["6000", "amount"]
    assert rent == 500
    assert res.lines["amount"].sum() == 0
    assert any("subtotal" in w for w in res.warnings)
    assert any("summed" in w for w in res.warnings)


def test_semicolon_and_period_column():
    csv = b"Period;Account;Name;Amount\n2026-01;4000;Revenue;-100\n2026-02;4000;Revenue;-120\n"
    res = ingest_bytes(csv, "x.csv")
    assert res.periods == ["2026-01", "2026-02"]


def test_excel_round_trip():
    df = pd.DataFrame({"Account": [4000, 6000], "Account Name": ["Sales", "Rent"], "Balance": [-100, 40]})
    buf = io.BytesIO()
    df.to_excel(buf, index=False)
    res = ingest_bytes(buf.getvalue(), "nov.xlsx", period="2026-11")
    assert list(res.lines["account_code"]) == ["4000", "6000"]
    assert res.periods == ["2026-11"]


def test_errors():
    with pytest.raises(IngestError, match="empty"):
        ingest_bytes(b"   ", "a.csv")
    with pytest.raises(IngestError, match="amount"):
        ingest_bytes(b"Account,Name\n1,x\n", "TB_2026-01.csv")
    with pytest.raises(IngestError, match="which month"):
        ingest_bytes(b"Account,Amount\n1,5\n", "tb.csv")
    with pytest.raises(IngestError, match="account"):
        ingest_bytes(b"Foo,Amount\n1,5\n", "TB_2026-01.csv")


def test_non_numeric_rows_skipped():
    res = ingest_bytes(b"Account,Amount\n4000,abc\n6000,10\n", "TB_2026-01.csv")
    assert len(res.lines) == 1
    assert any("non-numeric" in w for w in res.warnings)
