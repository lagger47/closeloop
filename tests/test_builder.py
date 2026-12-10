"""Report Builder engine: reading, profiling, recipes, briefs, running and Excel output."""

from __future__ import annotations

import io
import json
import random
import time
from datetime import date, timedelta

import pandas as pd
import pytest
from openpyxl import Workbook, load_workbook

from closeloop import builder as B
from closeloop.sample_data import AGING_PLANTED, write_aging_samples

# --------------------------------------------------------------------------- fixtures


@pytest.fixture(scope="module")
def samples(tmp_path_factory):
    paths = write_aging_samples(tmp_path_factory.mktemp("aging"))
    return {p.name: p for p in paths}


def _load(path):
    df, info = B.read_any(path.read_bytes(), path.name)
    prof = B.profile(df)
    return df, info, prof, B.suggest_recipe(prof, info)


@pytest.fixture(scope="module")
def nov(samples):
    return _load(samples["Customer_Aging_Nov-26.xlsx"])


@pytest.fixture(scope="module")
def oct_(samples):
    return _load(samples["Customer_Aging_Oct-26.xlsx"])


@pytest.fixture(scope="module")
def inv(samples):
    return _load(samples["Open_Invoices_Nov-26.xlsx"])


@pytest.fixture(scope="module")
def nov_vs_oct(nov, oct_):
    df, _info, _prof, rec = nov
    return B.run(df, rec, prior_df=oct_[0], prior_label="Oct-26")


def _xlsx(rows: list[list], sheets: dict[str, list[list]] | None = None) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    for r in rows:
        ws.append(r)
    for name, extra in (sheets or {}).items():
        s = wb.create_sheet(name)
        for r in extra:
            s.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _roles(prof):
    return {p["name"]: p["role"] for p in prof}


def _sales_df(n: int = 120) -> pd.DataFrame:
    rng = random.Random(3)
    rows = []
    for i in range(n):
        rows.append(
            {
                "Region": rng.choice(["North", "South", "East", "West"]),
                "Product": rng.choice(["Widget", "Gadget", "Gizmo"]),
                "Revenue": round(rng.uniform(100, 5000), 2),
                "Date": date(2026, 1 + i % 6, 1 + i % 27),
            }
        )
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- read_any


def test_read_bucketed_sample_skips_titles_and_total(nov):
    df, info, _prof, _rec = nov
    assert info["header_row"] == 2
    assert info["title"].endswith("Customer Aging Summary")
    assert info["as_of"] == "2026-11-30"
    assert info["rows"] == len(df) == 39
    assert info["dropped_rows"] == 1
    assert "TOTAL" not in set(df["Customer"])
    assert list(df.columns)[:4] == ["Customer", "Sales Rep", "Region", "Credit Limit"]
    assert df.attrs["footer_totals"]["Total"] == pytest.approx(pd.to_numeric(df["Total"]).sum())


def test_read_invoice_sample(inv):
    df, info, _prof, _rec = inv
    assert info["header_row"] == 0 and info["title"] is None
    assert info["as_of"] == "2026-11-30"  # from the filename "Nov-26"
    assert info["sheets"] == ["Sheet1"] and info["sheet"] == "Sheet1"
    assert len(df) == info["rows"] > 50


def test_read_csv_semicolons_and_title():
    text = (
        "Open items report\nas of 11/30/2026\n\nCustomer;Invoice;Due Date;Open Amount\n"
        "Acme;INV-1;2026-11-15;1000.00\nBeta;INV-2;2026-10-01;250\n;;;\nTotal;;;1250\n"
    )
    df, info = B.read_any(text.encode(), "open.csv")
    assert list(df.columns) == ["Customer", "Invoice", "Due Date", "Open Amount"]
    assert len(df) == 2 and info["dropped_rows"] == 1  # blank rows are not counted
    assert info["as_of"] == "2026-11-30" and info["sheet"] is None and info["sheets"] == []
    assert df.attrs["footer_totals"] == {"Open Amount": 1250.0}


def test_read_sheet_selection():
    notes = [["Read me"], ["This workbook holds the aging"]]
    data = [["Customer", "Balance"], ["A", 10], ["B", 20], ["C", 30]]
    content = _xlsx(notes, {"Aging": data})
    df, info = B.read_any(content, "book.xlsx")
    assert info["sheet"] == "Aging" and info["sheets"] == ["Data", "Aging"]  # the fuller sheet is the default
    df2, info2 = B.read_any(content, "book.xlsx", sheet="Data")
    assert info2["sheet"] == "Data" and len(df2) <= 1
    df3, info3 = B.read_any(content, "book.xlsx", sheet=None)
    assert info3["sheet"] == "Aging" and len(df3) == 3
    with pytest.raises(B.IngestError):
        B.read_any(content, "book.xlsx", sheet="Nope")


def test_read_keeps_customer_named_total_and_drops_subtotals():
    text = (
        "Customer,Rep,Balance\nTotal Wine & More,Ann,100\nAcme,Bob,50\nSubtotal,,150\n"
        "Grand Total,,150\nPrinted by finance\n"
    )
    df, info = B.read_any(text.encode(), "x.csv")
    assert list(df["Customer"]) == ["Total Wine & More", "Acme"]
    assert info["dropped_rows"] == 3


@pytest.mark.parametrize(
    "titles,filename,expected",
    [
        (["Aging as at 30 November 2026"], "x.xlsx", "2026-11-30"),
        (["As of 11/30/2026"], "x.xlsx", "2026-11-30"),
        (["Report date 2026-10-31"], "x.xlsx", "2026-10-31"),
        (["Balances at November 30, 2026"], "x.xlsx", "2026-11-30"),
        (["Customer aging"], "Aging_Nov-26.xlsx", "2026-11-30"),
        (["Customer aging"], "aging_2026-02.csv", "2026-02-28"),
        (["Period ending March 2026"], "x.csv", "2026-03-31"),
        ([], "plain.csv", None),
    ],
)
def test_detect_as_of(titles, filename, expected):
    assert B.detect_as_of(titles, filename) == expected


def test_read_empty_file_raises():
    with pytest.raises(B.IngestError):
        B.read_any(b"   ", "x.csv")


# --------------------------------------------------------------------------- profile


@pytest.mark.parametrize(
    "header,rng",
    [
        ("Current", [None, 0]),
        ("0-30", [0, 30]),
        ("1 - 30 days", [1, 30]),
        ("31–60", [31, 60]),
        ("61-90", [61, 90]),
        ("91-120", [91, 120]),
        ("90+", [91, None]),
        (">120", [121, None]),
        ("Over 90", [91, None]),
        ("120+ days", [121, None]),
        ("Not yet due", [None, 0]),
        ("31 to 60 days past due", [31, 60]),
    ],
)
def test_bucket_headers(header, rng):
    r = B.bucket_range(header)
    assert r is not None and [r[0], r[1]] == rng


@pytest.mark.parametrize("header", ["Customer", "Q1-2026", "Amount", "Days", "2026", "Net 30"])
def test_not_bucket_headers(header):
    assert B.bucket_range(header) is None


def test_open_form_buckets_close_at_next():
    ranges = B._bucket_ranges(["Current", "30 days", "60 days", "90 days"])
    assert ranges == {"Current": [None, 0], "30 days": [30, 59], "60 days": [60, 89], "90 days": [90, None]}


def test_profile_bucketed_roles(nov):
    _df, _info, prof, _rec = nov
    roles = _roles(prof)
    assert roles == {
        "Customer": "entity",
        "Sales Rep": "category",
        "Region": "category",
        "Credit Limit": "limit",
        "Current": "bucket",
        "1-30": "bucket",
        "31-60": "bucket",
        "61-90": "bucket",
        "90+": "bucket",
        "Total": "total",
    }
    by = {p["name"]: p for p in prof}
    assert by["90+"]["bucket_range"] == [91, None]
    assert by["Current"]["bucket_range"] == [None, 0]
    assert by["Total"]["type"] == "money" and by["Total"]["sum"] > 0
    assert by["Customer"]["unique"] == 39 and len(by["Customer"]["sample"]) == 5
    assert all(0 <= p["confidence"] <= 1 for p in prof)
    json.dumps(prof, allow_nan=False)


def test_profile_many_bucket_spellings():
    cols = ["Customer", "Current", "0-30", "1 - 30 days", "31–60", "61-90", "91-120", ">120"]
    rows = [["A", 10, 1, 2, 3, 4, 5, 6], ["B", 20, 0, 0, 0, 0, 0, 7], ["C", 0, 0, 1, 0, 0, 0, 0]]
    prof = B.profile(pd.DataFrame(rows, columns=cols))
    by = {p["name"]: p for p in prof}
    assert {c for c in cols if by[c]["role"] == "bucket"} == set(cols[1:])
    assert by["1 - 30 days"]["bucket_range"] == [1, 30]
    assert by[">120"]["bucket_range"] == [121, None]
    for spelling, rng in (("Over 90", [91, None]), ("120+ days", [121, None]), ("90+", [91, None])):
        p = B.profile(pd.DataFrame({"Name": ["a", "b"], spelling: [1.0, 2.0]}))
        assert p[1]["role"] == "bucket" and p[1]["bucket_range"] == rng


def test_profile_total_detected_by_sums_not_name():
    df = pd.DataFrame(
        {
            "Customer": ["A", "B", "C"],
            "Current": [10, 20, 0],
            "1-30": [5, 0, 1],
            "Balance": [15, 20, 1],
            "Other": [3, 3, 3],
        }
    )
    roles = _roles(B.profile(df))
    assert roles["Balance"] == "total"
    assert roles["Other"] != "total"


def test_profile_invoice_roles(inv):
    _df, _info, prof, _rec = inv
    roles = _roles(prof)
    assert roles["Customer"] == "entity"
    assert roles["Invoice No"] == "doc_id"
    assert roles["Invoice Date"] == "doc_date"
    assert roles["Due Date"] == "due_date"
    assert roles["Balance"] == "amount"
    assert roles["Amount"] is None  # the original amount is not the measure
    assert roles["Terms"] == "category" and roles["Region"] == "category"
    by = {p["name"]: p for p in prof}
    assert by["Due Date"]["type"] == "date" and by["Due Date"]["min"] <= by["Due Date"]["max"]
    assert by["Invoice No"]["type"] == "id"


def test_profile_types_from_strings():
    df = pd.DataFrame(
        {
            "Account Name": ["Acme", "Beta", "Gamma", "Delta", "Eps", "Zeta"],
            "Customer ID": ["1001", "1002", "1003", "1004", "1005", "1006"],
            "Amount Due": ["$1,200.00", "(300.00)", "45.10", "1,000", "0", "12"],
            "Days Past Due": ["0", "15", "45", "100", "3", "9"],
            "Credit Limit": ["5000", "5000", "1000", "2000", "500", "100"],
            "Utilisation %": ["24%", "10%", "5%", "50%", "0%", "12%"],
            "Posted": ["2026-11-01", "2026-10-15", "15/10/2026", "2026-09-01", "Nov 3, 2026", "2026-11-02"],
            "Status": ["Open", "Open", "Disputed", "Open", "Open", "Disputed"],
            "Notes": [None, None, None, None, None, None],
        }
    )
    prof = {p["name"]: p for p in B.profile(df)}
    assert prof["Account Name"]["role"] == "entity"
    assert prof["Customer ID"]["type"] == "id"
    assert prof["Amount Due"]["type"] == "money" and prof["Amount Due"]["role"] == "amount"
    assert prof["Amount Due"]["sum"] == pytest.approx(1957.1)
    assert prof["Days Past Due"]["type"] == "number" and prof["Days Past Due"]["role"] == "days"
    assert prof["Credit Limit"]["role"] == "limit"
    assert prof["Utilisation %"]["type"] == "percent"
    assert prof["Posted"]["type"] == "date" and prof["Posted"]["role"] == "date"
    assert prof["Status"]["type"] == "category" and prof["Status"]["role"] == "category"
    assert prof["Notes"]["type"] == "empty" and prof["Notes"]["role"] == "ignore"


def test_profile_excel_serial_dates_need_a_date_header():
    df = pd.DataFrame({"Due Date": [46000, 46010, 46020], "Amount": [46000, 46010, 46020]})
    prof = {p["name"]: p for p in B.profile(df)}
    assert prof["Due Date"]["type"] == "date" and prof["Due Date"]["role"] == "due_date"
    assert prof["Amount"]["type"] == "money"


# --------------------------------------------------------------------------- suggest_recipe


def test_suggest_recipe_bucketed(nov):
    _df, _info, _prof, rec = nov
    assert rec["measure"] == "Total"
    assert rec["dimensions"] == ["Customer", "Sales Rep"]
    assert rec["aging"]["enabled"] and rec["aging"]["basis"] == "buckets"
    assert rec["as_of"] == "2026-11-30"
    assert rec["compare"] == {"enabled": True, "key": "Customer"}
    assert rec["top_n"] == 10 and rec["filters"] == []
    assert rec["thresholds"] == {"overdue_days": 90, "concentration_pct": 0.1, "limit_utilisation": 1.0}
    assert rec["columns"]["90+"] == {"role": "bucket", "label": "90+", "bucket_range": [91, None]}
    assert "Aging" in rec["title"]


def test_suggest_recipe_invoice(inv):
    _df, _info, _prof, rec = inv
    assert rec["measure"] == "Balance"
    assert rec["dimensions"] == ["Customer", "Region"]  # region ranks above payment terms
    assert rec["aging"] == {"enabled": True, "basis": "due_date", "buckets": [0, 30, 60, 90, 120]}


def test_suggest_recipe_generic():
    prof = B.profile(_sales_df())
    rec = B.suggest_recipe(prof, {})
    assert rec["measure"] == "Revenue"
    assert rec["dimensions"] == ["Region", "Product"]
    assert rec["aging"]["enabled"] is False
    assert rec["title"] == "Report"


def test_roles_constant():
    keys = [r["key"] for r in B.ROLES]
    assert keys[0] == "entity" and "ignore" in keys and len(keys) == len(set(keys)) == 12


# --------------------------------------------------------------------------- parse_brief


def test_brief_full_example(inv):
    _df, _info, prof, rec = inv
    brief = (
        "Balance is the outstanding amount, group by Customer and Region, compare with last month, "
        "flag anything over 60 days, top 15"
    )
    new, notes = B.parse_brief(brief, prof, rec)
    assert new["measure"] == "Balance"
    assert new["dimensions"] == ["Customer", "Region"]
    assert new["compare"] == {"enabled": True, "key": "Customer"}
    assert new["thresholds"]["overdue_days"] == 60
    assert new["top_n"] == 15
    assert notes == [
        "Using 'Balance' as the amount",
        "Grouping by Customer, then Region",
        "Comparing with the previous file on 'Customer'",
        "Flagging items over 60 days",
        "Top 15",
    ]
    assert rec["top_n"] == 10  # the input recipe is not mutated


def test_brief_fuzzy_columns(nov, inv):
    _df, _info, prof, rec = nov
    new, notes = B.parse_brief("break down by sales rep", prof, rec)
    assert new["dimensions"] == ["Sales Rep"] and notes == ["Grouping by Sales Rep"]
    new, notes = B.parse_brief("by reg", prof, rec)
    assert new["dimensions"] == ["Region"]
    _df, _info, prof2, rec2 = inv
    new, notes = B.parse_brief("bal is the amount", prof2, rec2)
    assert new["measure"] == "Balance" and notes == ["Using 'Balance' as the amount"]
    assert B.match_column("custmer", prof2) == "Customer"
    assert B.match_column("INVOICE NO", prof2) == "Invoice No"
    assert B.match_column("zzz", prof2) is None


def test_brief_overrides_suggested_roles(inv):
    _df, _info, prof, rec = inv
    new, notes = B.parse_brief("Amount is the amount. Region = customer", prof, rec)
    assert new["measure"] == "Amount"
    assert new["columns"]["Amount"]["role"] == "amount"
    assert new["columns"]["Balance"]["role"] is None  # demoted: only one amount
    assert new["columns"]["Region"]["role"] == "entity"
    assert new["columns"]["Customer"]["role"] == "category"
    assert new["dimensions"][0] == "Region" and new["compare"]["key"] == "Region"
    assert "Treating 'Region' as the customer / name" in notes


def test_brief_dates_and_days():
    df = pd.DataFrame(
        {
            "Client": ["a", "b"],
            "Inv Dt": ["2026-11-01", "2026-10-01"],
            "Pay By": ["2026-12-01", "2026-11-01"],
            "Owed": [1.0, 2.0],
        }
    )
    prof = B.profile(df)
    rec = B.suggest_recipe(prof, {})
    new, notes = B.parse_brief("Pay By is the due date; Inv Dt is the invoice date", prof, rec)
    assert new["columns"]["Pay By"]["role"] == "due_date"
    assert new["columns"]["Inv Dt"]["role"] == "doc_date"
    assert new["aging"]["enabled"] and new["aging"]["basis"] == "due_date"
    assert notes[0] == "Treating 'Pay By' as the due date"


def test_brief_bucket_sizes(inv, nov):
    _df, _info, prof, rec = inv
    new, notes = B.parse_brief("buckets of 15 days", prof, rec)
    assert new["aging"]["buckets"] == [0, 15, 30, 45, 60]
    assert notes == ["Aging from 'Due Date' in 15-day buckets"]
    new, notes = B.parse_brief("use buckets 0-30, 31-60, 61-90, 90+", prof, rec)
    assert new["aging"]["buckets"] == [0, 30, 60, 90]
    assert notes == ["Aging from 'Due Date' in buckets Current, 1-30, 31-60, 61-90, 90+"]
    _df, _info, prof2, rec2 = nov
    _new, notes = B.parse_brief("30 day buckets", prof2, rec2)
    assert notes == ["The file is already bucketed, so its own bucket columns are used"]


def test_brief_filters_and_exclusions(inv):
    _df, _info, prof, rec = inv
    new, notes = B.parse_brief("only where Region is EMEA. exclude column Terms", prof, rec)
    assert new["filters"] == [{"column": "Region", "op": "==", "value": "EMEA"}]
    assert new["columns"]["Terms"]["role"] == "ignore"
    assert notes == ["Only rows where Region is EMEA", "Treating 'Terms' as ignored"]
    new, _ = B.parse_brief("Exclude rows where region is APAC or LATAM", prof, rec)
    assert new["filters"] == [{"column": "Region", "op": "not in", "value": ["APAC", "LATAM"]}]
    new, _ = B.parse_brief("only where balance over 1000", prof, rec)
    assert new["filters"] == [{"column": "Balance", "op": ">", "value": 1000.0}]


def test_brief_credit_limit_and_misc(nov, inv):
    _df, _info, prof, rec = nov
    new, notes = B.parse_brief(
        "check credit limit, flag above 90% of limit. concentration above 20%", prof, rec
    )
    assert new["thresholds"]["limit_utilisation"] == 0.9
    assert new["thresholds"]["concentration_pct"] == 0.2
    assert "Checking balances against 'Credit Limit' (flag above 90% of limit)" in notes
    _df, _info, prof2, rec2 = inv
    _new, notes = B.parse_brief("credit limit", prof2, rec2)
    assert notes[0].startswith("No credit limit column found")
    new, notes = B.parse_brief("Title: Debtors Nov; as at 30 Nov 2026", prof2, rec2)
    assert new["title"] == "Debtors Nov"
    assert new["as_of"] == "2026-11-30"


def test_brief_unknown_and_missing_column(inv):
    _df, _info, prof, rec = inv
    new, notes = B.parse_brief("please make it pretty with unicorns. Widget is the amount", prof, rec)
    assert "Not understood: 'please make it pretty with unicorns'" in notes
    assert "Could not find a column called 'widget'" in notes
    assert new["measure"] == "Balance"
    _new, notes = B.parse_brief("", prof, rec)
    assert notes == []


def test_brief_compare_variants(nov):
    _df, _info, prof, rec = nov
    rec = {**rec, "compare": {"enabled": False, "key": None}}
    for text in ("compare to previous", "vs prior month", "compare with last month on Sales Rep"):
        new, notes = B.parse_brief(text, prof, rec)
        assert new["compare"]["enabled"], text
    assert new["compare"]["key"] == "Sales Rep" and notes == [
        "Comparing with the previous file on 'Sales Rep'"
    ]


# --------------------------------------------------------------------------- run: bucketed


def test_run_bucketed_ties_to_file_total(nov, nov_vs_oct):
    df = nov[0]
    res = nov_vs_oct
    footer = df.attrs["footer_totals"]
    kpi = {k["key"]: k for k in res["kpis"]}
    assert kpi["total"]["value"] == pytest.approx(footer["Total"])
    assert sum(b["amount"] for b in res["aging"]["buckets"]) == pytest.approx(footer["Total"])
    for b in res["aging"]["buckets"]:
        assert b["amount"] == pytest.approx(footer[b["label"]])
    assert res["aging"]["severe"] == pytest.approx(footer["90+"])
    assert res["aging"]["overdue"] == pytest.approx(footer["Total"] - footer["Current"])
    assert {q["label"]: q["status"] for q in res["quality"]}["Ties to the file's total row"] == "pass"
    assert res["as_of"] == "2026-11-30" and res["rows"] == 39


def test_run_planted_stories(nov_vs_oct):
    res = nov_vs_oct
    text = " ".join(i["text"] for i in res["insights"])
    exc = {(e["key"], e["reason"]) for e in res["exceptions"]}
    assert (AGING_PLANTED["slipped_90"], "Slipped into 90+ days") in exc
    assert (AGING_PLANTED["over_limit"], "Over credit limit") in exc
    assert AGING_PLANTED["new"] in text and AGING_PLANTED["paid_off"] in text
    assert res["comparison"]["new"] == [AGING_PLANTED["new"]]
    assert res["comparison"]["gone"] == [AGING_PLANTED["paid_off"]]
    assert "Brightwater Logistics ($61.2K vs $50K, 122.5%)" in text
    assert "Slipped past 90 days this month: Quarry Stone Ltd ($22.1K)" in text
    assert any(i["topic"] == "deterioration" and i["tone"] == "bad" for i in res["insights"])


def test_run_comparison_movers(nov_vs_oct):
    cmp_ = nov_vs_oct["comparison"]
    assert cmp_["label"] == "Oct-26"
    deltas = [abs(m["delta"]) for m in cmp_["movers"]]
    assert deltas == sorted(deltas, reverse=True) and len(deltas) == 10
    assert cmp_["total_current"] - cmp_["total_prior"] == pytest.approx(
        next(k for k in nov_vs_oct["kpis"] if k["key"] == "total")["delta"], abs=0.01
    )
    gone = next(m for m in cmp_["movers"] if m["key"] == "Oakridge Analytics")
    assert gone["current"] == 0 and gone["delta_pct"] == -1.0
    chart = next(c for c in nov_vs_oct["charts"] if c["id"] == "movers")
    assert chart["diverging"] is True


def test_run_breakdowns_top_n_and_other(nov, oct_):
    df, _info, _prof, rec = nov
    rec = {**rec, "top_n": 5}
    res = B.run(df, rec, prior_df=oct_[0])
    bd = res["breakdowns"][0]
    assert bd["dimension"] == "Customer" and len(bd["rows"]) == 5
    assert bd["other"]["count"] == 34
    total = sum(r["amount"] for r in bd["rows"]) + bd["other"]["amount"]
    assert total == pytest.approx(res["kpis"][0]["value"])
    amounts = [r["amount"] for r in bd["rows"]]
    assert amounts == sorted(amounts, reverse=True)
    row = bd["rows"][0]
    assert set(row["buckets"]) == {b["key"] for b in res["aging"]["buckets"]}
    assert row["prior"] is not None and row["delta"] == pytest.approx(row["amount"] - row["prior"])
    assert row["limit"] > 0 and row["utilisation"] == pytest.approx(row["amount"] / row["limit"], abs=1e-3)
    reps = res["breakdowns"][1]
    assert reps["dimension"] == "Sales Rep" and reps["other"] is None
    assert all(r["limit"] is None for r in reps["rows"])  # limits only make sense per customer
    ids = [c["id"] for c in res["charts"]]
    assert ids[:4] == ["aging", "top", "top_aging", "movers"] and "by_sales_rep" in ids
    stacked = next(c for c in res["charts"] if c["id"] == "top_aging")
    assert stacked["type"] == "stacked" and len(stacked["series"]) == 5 and len(stacked["labels"]) == 5


def test_run_flags_on_breakdown_rows(nov, oct_):
    df, _info, _prof, rec = nov
    res = B.run(df, {**rec, "top_n": 50}, prior_df=oct_[0])
    rows = {r["key"]: r for r in res["breakdowns"][0]["rows"]}
    assert "over credit limit" in rows["Brightwater Logistics"]["flags"]
    assert "newly over 90 days" in rows["Quarry Stone Ltd"]["flags"]
    assert "over 90 days" in rows["Orchid Hospitality"]["flags"]
    assert "new" in rows["Juniper Health Partners"]["flags"]
    assert rows["Quarry Stone Ltd"]["max_days"] == 91


def test_run_without_prior(nov):
    df, _info, _prof, rec = nov
    res = B.run(df, rec)
    assert res["comparison"] is None
    assert all(k["prior"] is None for k in res["kpis"])
    assert not any(c["id"] == "movers" for c in res["charts"])
    json.dumps(res, allow_nan=False)


def test_run_prior_missing_columns(nov):
    df, _info, _prof, rec = nov
    prior = pd.DataFrame({"Customer": ["A"], "Something": [1]})
    res = B.run(df, rec, prior_df=prior)
    assert res["comparison"] is None
    assert any(q["label"] == "Comparison skipped" for q in res["quality"])


def test_run_bucket_total_mismatch_fails_quality():
    df = pd.DataFrame({"Customer": ["A", "B"], "Current": [10, 20], "1-30": [5, 0], "Total": [15, 25]})
    rec = B.suggest_recipe(B.profile(df), {})
    rec["columns"]["Total"]["role"] = "total"
    rec["measure"] = "Total"
    res = B.run(df, rec)
    q = {x["label"]: x for x in res["quality"]}
    assert q["Buckets add up to total"]["status"] == "fail"
    assert any(i["topic"] == "quality" for i in res["insights"])


# --------------------------------------------------------------------------- run: invoice level


def test_run_invoice_level_matches_summary(inv, nov):
    df, _info, _prof, rec = inv
    rec = {**rec, "aging": {**rec["aging"], "buckets": [0, 30, 60, 90]}}
    res = B.run(df, rec)
    got = {b["label"]: b["amount"] for b in res["aging"]["buckets"]}
    footer = nov[0].attrs["footer_totals"]
    assert got == {k: pytest.approx(footer[k]) for k in ("Current", "1-30", "31-60", "61-90", "90+")}
    assert not res["aging"]["weighted_days_estimated"]
    assert res["aging"]["weighted_days"] > 0
    table = res["table"]
    names = [c["name"] for c in table["columns"]]
    assert names[-2:] == ["Days", "Bucket"]
    assert {c["name"]: c["format"] for c in table["columns"]}["Due Date"] == "date"
    assert len(table["rows"]) == len(df)


def test_invoice_buckets_from_due_dates():
    as_of = date(2026, 11, 30)
    rows = [
        ("A", as_of + timedelta(days=10), 100.0),  # not yet due -> Current
        ("A", as_of, 50.0),  # due today -> Current
        ("B", as_of - timedelta(days=1), 20.0),  # 1-30
        ("B", as_of - timedelta(days=45), 30.0),  # 31-60
        ("C", as_of - timedelta(days=95), 40.0),  # 91-120
        ("C", as_of - timedelta(days=400), 60.0),
    ]  # 120+
    df = pd.DataFrame(rows, columns=["Customer", "Due Date", "Open Amount"])
    rec = B.suggest_recipe(B.profile(df), {"as_of": "2026-11-30"})
    res = B.run(df, rec)
    got = {b["label"]: (b["amount"], b["count"]) for b in res["aging"]["buckets"]}
    assert got == {
        "Current": (150.0, 2),
        "1-30": (20.0, 1),
        "31-60": (30.0, 1),
        "61-90": (0.0, 0),
        "91-120": (40.0, 1),
        "120+": (60.0, 1),
    }
    assert res["aging"]["overdue"] == 150.0 and res["aging"]["severe"] == 100.0
    weighted = (1 * 20 + 45 * 30 + 95 * 40 + 400 * 60) / 300
    assert res["aging"]["weighted_days"] == pytest.approx(weighted, abs=0.05)
    worst = next(e for e in res["exceptions"] if e["key"] == "C")
    assert worst["reason"] == "Over 90 days" and worst["amount"] == 100.0


def test_invoice_aging_by_doc_date_and_days():
    df = pd.DataFrame(
        {
            "Customer": ["A", "B", "C"],
            "Invoice Date": ["2026-11-20", "2026-10-01", "2026-06-01"],
            "Amount": [10.0, 20.0, 30.0],
        }
    )
    rec = B.suggest_recipe(B.profile(df), {"as_of": "2026-11-30"})
    assert rec["aging"]["basis"] == "doc_date"
    res = B.run(df, rec)
    labels = [b["label"] for b in res["aging"]["buckets"]]
    assert labels[0] == "0-30" and "Current" not in labels
    assert res["aging"]["overdue"] == 50.0
    df2 = pd.DataFrame({"Customer": ["A", "B"], "Days Past Due": [0, 120], "Balance": [5.0, 7.0]})
    rec2 = B.suggest_recipe(B.profile(df2), {})
    assert rec2["aging"]["basis"] == "days"
    res2 = B.run(df2, rec2)
    assert res2["aging"]["severe"] == 7.0


def test_run_as_of_fallbacks():
    df = pd.DataFrame(
        {"Customer": ["A"], "Invoice Date": ["2026-11-02"], "Due Date": ["2026-12-02"], "Balance": [5.0]}
    )
    rec = B.suggest_recipe(B.profile(df), {})
    assert rec["as_of"] is None
    res = B.run(df, rec)
    assert res["as_of"] == "2026-11-02"
    assert any(q["label"] == "As-of date assumed" for q in res["quality"])
    df2 = pd.DataFrame({"Customer": ["A"], "Due Date": ["2026-12-02"], "Balance": [5.0]})
    res2 = B.run(df2, B.suggest_recipe(B.profile(df2), {}))
    assert res2["as_of"] == date.today().isoformat()


def test_run_quality_checks_invoice_problems():
    df = pd.DataFrame(
        {
            "Customer": ["A", "B", None, "D"],
            "Invoice No": ["1", "1", "3", "4"],
            "Invoice Date": ["2026-11-01", "2026-12-25", "2026-10-01", "2026-10-01"],
            "Due Date": ["2026-12-01", "2026-12-01", None, "2026-11-01"],
            "Balance": ["100", "abc", "-40", "10"],
        }
    )
    prof = B.profile(df)
    assert _roles(prof)["Balance"] is None  # 1 in 4 values is not a number, so it is not money
    rec, notes = B.parse_brief("Balance is the amount", prof, B.suggest_recipe(prof, {"as_of": "2026-11-30"}))
    res = B.run(df, rec)
    q = {x["label"]: x["status"] for x in res["quality"]}
    assert q["Duplicates"] == "warn"
    assert q["Future-dated documents"] == "warn"
    assert q["Due before invoice date"] == "warn"
    assert q["Missing due dates"] == "warn"
    assert q["Non-numeric amounts"] == "warn"
    assert q["Credit balances"] == "info"
    assert q["Blank Customer"] == "warn"
    assert any(e["reason"] == "Credit balance" for e in res["exceptions"])
    assert any(i["topic"] == "credit_balance" for i in res["insights"])
    json.dumps(res, allow_nan=False)


def test_run_filters(inv):
    df, _info, _prof, rec = inv
    full = B.run(df, rec)
    emea = B.run(df, {**rec, "filters": [{"column": "Region", "op": "==", "value": "EMEA"}]})
    rest = B.run(df, {**rec, "filters": [{"column": "Region", "op": "!=", "value": "emea"}]})
    assert emea["kpis"][0]["value"] + rest["kpis"][0]["value"] == pytest.approx(full["kpis"][0]["value"])
    assert {r["key"] for r in emea["breakdowns"][1]["rows"]} == {"EMEA"}
    big = B.run(df, {**rec, "filters": [{"column": "Balance", "op": ">", "value": 10000}]})
    assert all(r[5] > 10000 for r in big["table"]["rows"])
    some = B.run(df, {**rec, "filters": [{"column": "Region", "op": "in", "value": ["APAC", "LATAM"]}]})
    assert {r["key"] for r in some["breakdowns"][1]["rows"]} == {"APAC", "LATAM"}
    bad = B.run(df, {**rec, "filters": [{"column": "Nope", "op": "==", "value": 1}]})
    assert any(q["label"] == "Filter skipped" for q in bad["quality"])


def test_run_brief_end_to_end(inv):
    df, _info, prof, rec = inv
    rec2, _notes = B.parse_brief(
        "group by Region, top 2, flag over 60 days, only where Terms is Net 30", prof, rec
    )
    res = B.run(df, rec2)
    assert res["recipe"]["dimensions"] == ["Region"]
    assert len(res["breakdowns"][0]["rows"]) <= 2
    assert res["kpis"][5]["label"] == "Over 60 days"
    assert all(row[6] == "Net 30" for row in res["table"]["rows"])


# --------------------------------------------------------------------------- run: generic files


def test_run_generic_sales_table():
    df = _sales_df()
    prof = B.profile(df)
    res = B.run(df, B.suggest_recipe(prof, {}))
    assert res["aging"] is None
    assert [b["dimension"] for b in res["breakdowns"]] == ["Region", "Product"]
    trend = next(c for c in res["charts"] if c["id"] == "trend")
    assert trend["type"] == "line" and trend["labels"][0] == "2026-01" and len(trend["labels"]) == 6
    assert sum(trend["series"][0]["values"]) == pytest.approx(df["Revenue"].sum())
    assert res["measure_label"] == "Revenue"
    assert any(i["topic"] == "trend" for i in res["insights"])
    assert not any(k["key"] == "overdue" for k in res["kpis"])
    json.dumps(res, allow_nan=False)


def test_run_count_only_and_no_dimensions():
    df = pd.DataFrame({"Note": ["x", "y", "z"]})
    res = B.run(df, B.suggest_recipe(B.profile(df), {}))
    assert res["measure_label"] == "Count" and res["kpis"][0]["value"] == 3
    assert res["breakdowns"] == [] and res["exceptions"] == []
    json.dumps(res, allow_nan=False)


def test_run_partial_recipe_and_nan_safety():
    df = pd.DataFrame({"Customer": ["A", "B", "C"], "Balance": [float("nan"), float("inf"), 5.0]})
    res = B.run(
        df,
        {
            "columns": {"Customer": {"role": "entity"}, "Balance": {"role": "amount"}},
            "measure": "Balance",
            "dimensions": ["Customer", "Missing"],
        },
    )
    json.dumps(res, allow_nan=False)
    assert res["recipe"]["dimensions"] == ["Customer"]


def test_all_results_json_safe(nov_vs_oct, inv):
    json.dumps(nov_vs_oct, allow_nan=False)
    json.dumps(B.run(inv[0], inv[3]), allow_nan=False)
    assert nov_vs_oct["narrative"]["markdown"].startswith("**")
    assert nov_vs_oct["narrative"]["bullets"] == nov_vs_oct["insights"]
    assert "-1.6% vs Oct-26" in nov_vs_oct["narrative"]["headline"]


# --------------------------------------------------------------------------- to_excel


def test_to_excel_sheets(nov_vs_oct):
    data = B.to_excel(nov_vs_oct, "Halcyon")
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames == [
        "Summary",
        "Aging",
        "By Customer",
        "By Sales Rep",
        "Comparison",
        "Exceptions",
        "Data",
    ]
    assert wb["Summary"]["A1"].value == "Halcyon"
    aging = wb["Aging"]
    assert aging["B5"].number_format == "#,##0;(#,##0)" and aging["D5"].number_format == "0.0%"
    assert aging.freeze_panes == "B5"
    assert wb["Data"].max_row == 4 + 39
    assert wb["Exceptions"]["A5"].value == "Quarry Stone Ltd"


def test_to_excel_generic():
    df = _sales_df()
    res = B.run(df, B.suggest_recipe(B.profile(df), {}))
    wb = load_workbook(io.BytesIO(B.to_excel(res, "")))
    assert wb.sheetnames == ["Summary", "By Region", "By Product", "Exceptions", "Data"]


# --------------------------------------------------------------------------- performance


def test_performance_20k_invoices():
    rng = random.Random(1)
    as_of = date(2026, 11, 30)
    lines = ["Customer,Invoice No,Invoice Date,Due Date,Balance,Region,Sales Rep"]
    for i in range(20_000):
        inv_date = as_of - timedelta(days=rng.randint(0, 300))
        lines.append(
            f"Customer {rng.randint(1, 800)},INV-{i},{inv_date.isoformat()},"
            f"{(inv_date + timedelta(days=30)).isoformat()},{rng.uniform(-50, 9000):.2f},"
            f"{rng.choice(['EMEA', 'APAC', 'NA'])},Rep {rng.randint(1, 12)}"
        )
    content = "\n".join(lines).encode()
    t0 = time.perf_counter()
    df, info = B.read_any(content, "AR_2026-11.csv")
    prof = B.profile(df)
    rec = B.suggest_recipe(prof, info)
    res = B.run(df, rec, prior_df=df, prior_label="same")
    elapsed = time.perf_counter() - t0
    assert res["rows"] == 20_000 and len(res["table"]["rows"]) == 2000 and res["table"]["truncated"]
    assert elapsed < 3.0, f"took {elapsed:.2f}s"
