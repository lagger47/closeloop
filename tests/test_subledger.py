import io
from datetime import date

import pandas as pd
import pytest
from openpyxl import load_workbook

from closeloop.export import to_excel, to_html
from closeloop.ingest import IngestError
from closeloop.sample_data import register_snapshots, write_register_sample
from closeloop.subledger import (
    _bucket,
    build_subledger_report,
    detect_kind,
    ingest_docs,
    month_end,
    peek_headers,
)


@pytest.mark.parametrize("headers,fname,kind", [
    (["Customer", "Invoice #", "Invoice Date", "Due Date", "Amount"], "x.csv", "ar"),
    (["Vendor", "Bill No", "Bill Date", "Due Date", "Amount"], "x.csv", "ap"),
    (["Name", "Invoice", "Date", "Due Date", "Balance"], "AP_aging_nov.csv", "ap"),
    (["Party", "Reference", "Date", "Due", "Open"], "supplier_bills.csv", "ap"),
    (["Party", "Reference", "Date", "Due", "Open"], "receivables.csv", "ar"),
    (["Account", "Description", "Debit", "Credit"], "tb.csv", "ledger"),
])
def test_detect_kind(headers, fname, kind):
    assert detect_kind(headers, fname)[0] == kind


def test_buckets_and_month_end():
    assert [_bucket(d) for d in (-5, 0, 1, 30, 31, 61, 91)] == ["current", "current", "d1_30", "d1_30", "d31_60", "d61_90", "d90p"]
    assert month_end("2026-02") == date(2026, 2, 28)


def test_ar_demo_report():
    r = build_subledger_report(register_snapshots("ar"), kind="ar", workspace_name="Demo")
    assert r["period"] == "2026-11" and r["as_of"] == "2026-11-30"
    assert sum(a["amount"] for a in r["aging"]) == pytest.approx(r["totals"]["open"])
    quarry = next(p for p in r["counterparties"] if p["name"] == "Quarry Stone Ltd")
    assert quarry["risk_level"] == "high" and quarry["buckets"]["d90p"] > 0
    assert r["allowance"]["total"] > 0
    assert len(r["trend"]["periods"]) == 6
    assert r["kpis"][2]["value"] == pytest.approx(r["totals"]["days"])
    assert any(c["key"] == "risk_review" and not c["done"] for c in r["checklist"])
    notes = {"Quarry Stone Ltd": {"text": "On credit hold; payment plan agreed"}}
    r2 = build_subledger_report(register_snapshots("ar"), kind="ar", notes=notes,
                                checklist_state={k: True for k in ["dunning", "disputes", "reserve", "credit_holds", "gl_tieout"]})
    assert r2["score"]["value"] > r["score"]["value"] and r2["score"]["value"] >= 90


def test_ap_demo_finds_duplicate():
    r = build_subledger_report(register_snapshots("ap"), kind="ap")
    assert len(r["duplicates"]) == 1
    assert r["duplicates"][0]["counterparty"] == "PwC Advisory"
    assert next(c for c in r["checks"] if c["key"] == "dup_bills")["status"] == "warn"
    assert r["allowance"] is None
    assert r["vocab"]["days"] == "DPO"


def test_ingest_register_variants(tmp_path):
    path = write_register_sample(tmp_path, "ar")
    res = ingest_docs(path.read_bytes(), path.name)
    assert res.periods == ["2026-11"] and res.as_of == "2026-11-30"
    assert {"counterparty", "doc_no", "doc_date", "due_date", "amount", "open_amount"} <= set(res.column_map)
    r = build_subledger_report(res.docs, kind="ar")
    assert r["totals"]["open"] > 0
    assert detect_kind(peek_headers(path.read_bytes(), path.name), path.name)[0] == "ar"


def test_ingest_status_column_and_missing_due_dates():
    csv = (b"Supplier,Bill,Date,Amount,Status\nAcme,1,2026-10-01,100,Open\nAcme,2,2026-10-05,50,Paid\n"
           b"Beta,3,2026-11-20,70,open\nTotal,,,220,\n")
    res = ingest_docs(csv, "bills.csv", period="2026-11")
    assert len(res.docs) == 3
    r = build_subledger_report(res.docs, kind="ap")
    assert r["totals"]["open"] == 170
    assert any("no due date" in w for w in r["warnings"])


def test_ingest_infers_as_of_and_errors():
    res = ingest_docs(b"Customer,Invoice Date,Amount\nA,2026-09-14,10\n", "ar.csv")
    assert res.periods == ["2026-09"] and res.warnings
    with pytest.raises(IngestError):
        ingest_docs(b"Foo,Amount\n1,2\n", "ar.csv")
    with pytest.raises(IngestError):
        ingest_docs(b"Customer,Note\nA,x\n", "ar.csv")
    with pytest.raises(IngestError):
        ingest_docs(b"Customer,Amount\nA,10\n", "ar.csv")


def test_controls_flag_bad_data():
    df = pd.DataFrame([
        {"period": "2026-11", "counterparty": "A", "doc_no": "1", "doc_date": date(2026, 12, 5), "due_date": date(2027, 1, 4),
         "amount": 100.0, "open_amount": 100.0, "paid_date": None},
        {"period": "2026-11", "counterparty": "A", "doc_no": "1", "doc_date": date(2026, 1, 5), "due_date": date(2026, 2, 4),
         "amount": 100.0, "open_amount": 150.0, "paid_date": None},
        {"period": "2026-11", "counterparty": "B", "doc_no": "9", "doc_date": date(2026, 11, 5), "due_date": date(2026, 12, 5),
         "amount": -20.0, "open_amount": -20.0, "paid_date": None},
    ])
    r = build_subledger_report(df, kind="ar")
    st = {c["key"]: c["status"] for c in r["checks"]}
    assert st["future"] == "warn" and st["open_le_amount"] == "fail" and st["doc_numbers"] == "warn"
    assert st["credits"] == "warn" and st["stale"] == "warn"
    with pytest.raises(ValueError):
        build_subledger_report(df, "1999-01", kind="ar")
    with pytest.raises(ValueError):
        build_subledger_report(df.iloc[0:0], kind="ar")


def test_sub_exports():
    for kind in ("ar", "ap"):
        r = build_subledger_report(register_snapshots(kind), kind=kind, workspace_name="Demo")
        wb = load_workbook(io.BytesIO(to_excel(r)))
        assert "Aging" in wb.sheetnames and "Controls" in wb.sheetnames
        assert "aging" in to_html(r)


def test_api_ar_ap_flow(client, tmp_path):
    ar = client.post("/api/demo?kind=ar").json()
    assert ar["kind"] == "ar" and ar["n_periods"] == 6
    rep = client.get(f"/api/workspaces/{ar['id']}/report").json()
    assert rep["kind"] == "ar"
    assert client.put(f"/api/workspaces/{ar['id']}/notes/2026-11/Quarry%20Stone%20Ltd", json={"text": "Payment plan"}).status_code == 200
    assert client.put(f"/api/workspaces/{ar['id']}/checklist/2026-11/dunning", json={"done": True}).status_code == 200
    assert client.put(f"/api/workspaces/{ar['id']}/checklist/2026-11/bank_rec", json={"done": True}).status_code == 422
    rep2 = client.get(f"/api/workspaces/{ar['id']}/report").json()
    assert rep2["score"]["value"] > rep["score"]["value"]
    assert client.get(f"/api/workspaces/{ar['id']}/export.xlsx").status_code == 200
    assert client.get(f"/api/workspaces/{ar['id']}/accounts").json() == []
    assert client.post("/api/demo?kind=zz").status_code == 422

    # auto-detect on first upload into a blank workspace
    ws = client.post("/api/workspaces", json={"name": "Bills"}).json()
    path = write_register_sample(tmp_path, "ap")
    up = client.post(f"/api/workspaces/{ws['id']}/upload", files={"file": (path.name, path.read_bytes())}).json()
    assert up["kind"] == "ap" and up["detected"]
    assert client.get(f"/api/workspaces/{ws['id']}").json()["kind"] == "ap"
    assert client.delete(f"/api/workspaces/{ws['id']}/periods/2026-11").status_code == 204

    port = client.get("/api/portfolio").json()
    kinds = {p["kind"] for p in port}
    assert {"ar"} <= kinds and any(p.get("empty") for p in port)
