import io

import pandas as pd
from openpyxl import load_workbook

from closeloop.sample_data import write_samples


def test_health_and_meta(client):
    assert client.get("/api/health").json()["status"] == "ok"
    meta = client.get("/api/meta").json()
    assert any(c["key"] == "revenue" for c in meta["categories"])
    assert client.get("/").status_code == 200
    assert client.get("/static/app.js").status_code == 200


def test_workspace_crud(client):
    ws = client.post("/api/workspaces", json={"name": "Acme"}).json()
    assert ws["n_periods"] == 0
    assert client.get("/api/workspaces").json()[0]["id"] == ws["id"]
    r = client.patch(f"/api/workspaces/{ws['id']}", json={"name": "Acme UK", "settings": {"currency": "GBP"}})
    assert r.json()["name"] == "Acme UK" and r.json()["settings"]["currency"] == "GBP"
    assert client.patch(f"/api/workspaces/{ws['id']}", json={"settings": {"bogus": 1}}).status_code == 422
    assert client.get(f"/api/workspaces/{ws['id']}/report").status_code == 409
    assert client.delete(f"/api/workspaces/{ws['id']}").status_code == 204
    assert client.get(f"/api/workspaces/{ws['id']}").status_code == 404
    assert client.post("/api/workspaces", json={"name": ""}).status_code == 422


def test_month_by_month_flow(client, tmp_path):
    """The core promise: upload history once, then just send the new month."""
    hist, latest = write_samples(tmp_path)
    ws = client.post("/api/workspaces", json={"name": "Halcyon"}).json()
    wid = ws["id"]
    up = client.post(f"/api/workspaces/{wid}/upload", files={"file": (hist.name, hist.read_bytes(), "text/csv")}).json()
    assert len(up["periods"]) == 12 and up["sign_convention"] == "tb"
    assert client.get(f"/api/workspaces/{wid}/report").json()["period"] == "2026-10"

    up2 = client.post(f"/api/workspaces/{wid}/upload", files={"file": (latest.name, latest.read_bytes())}).json()
    assert up2["periods"] == ["2026-11"]
    assert "debit" in up2["column_map"]
    rep = client.get(f"/api/workspaces/{wid}/report").json()
    assert rep["period"] == "2026-11" and rep["comparatives"]["prior"] == "2026-10"
    assert rep["comparatives"]["has_budget"]

    # re-upload replaces, does not duplicate
    client.post(f"/api/workspaces/{wid}/upload", files={"file": (latest.name, latest.read_bytes())})
    assert len(client.get(f"/api/workspaces/{wid}/periods").json()) == 13
    rep2 = client.get(f"/api/workspaces/{wid}/report").json()
    assert rep2["metrics"]["current"]["revenue"] == rep["metrics"]["current"]["revenue"]
    actions = [a["action"] for a in client.get(f"/api/workspaces/{wid}/audit").json()]
    assert "period.replaced" in actions


def test_upload_errors(client, demo_ws):
    wid = demo_ws["id"]
    r = client.post(f"/api/workspaces/{wid}/upload", files={"file": ("x.csv", b"foo,bar\n1,2\n")})
    assert r.status_code == 422
    r = client.post(f"/api/workspaces/{wid}/upload", files={"file": ("x.csv", b"Account,Amount\n4000,-5\n")},
                    data={"period": "bad"})
    assert r.status_code == 422
    r = client.post(f"/api/workspaces/{wid}/upload", files={"file": ("x.csv", b"Account,Amount\n4000,-5\n")},
                    data={"period": "March 2027"})
    assert r.json()["periods"] == ["2027-03"]


def test_enhance_endpoints(client, demo_ws):
    wid = demo_ws["id"]
    accts = client.get(f"/api/workspaces/{wid}/accounts").json()
    assert len(accts) == 35
    # remap legal fees into R&D and watch the P&L move
    assert client.put(f"/api/workspaces/{wid}/mapping/6400", json={"category": "opex", "subcategory": "rnd"}).json()["ok"]
    rep = client.get(f"/api/workspaces/{wid}/report").json()
    assert rep["metrics"]["current"]["opex_rnd"] > 40000
    assert client.put(f"/api/workspaces/{wid}/mapping/6400", json={"category": "bogus"}).status_code == 422
    client.put(f"/api/workspaces/{wid}/mapping/6400", json={"category": None})
    assert client.get(f"/api/workspaces/{wid}/report").json()["metrics"]["current"]["opex_rnd"] == 0

    k = client.post(f"/api/workspaces/{wid}/kpis", json={"name": "GM", "formula": "gross_profit / revenue", "format": "pct"})
    assert k.status_code == 201
    assert client.post(f"/api/workspaces/{wid}/kpis", json={"name": "x", "formula": "import os"}).status_code == 422
    rep = client.get(f"/api/workspaces/{wid}/report").json()
    assert rep["custom_kpis"][0]["value"] == rep["metrics"]["current"]["gross_margin"]
    assert client.delete(f"/api/workspaces/{wid}/kpis/{k.json()['id']}").status_code == 204
    assert client.delete(f"/api/workspaces/{wid}/kpis/999").status_code == 404

    before = rep["score"]["value"]
    assert client.put(f"/api/workspaces/{wid}/notes/2026-11/6400", json={"text": "Litigation settlement"}).status_code == 200
    assert client.put(f"/api/workspaces/{wid}/checklist/2026-11/bank_rec", json={"done": True}).status_code == 200
    assert client.put(f"/api/workspaces/{wid}/checklist/2026-11/tb_review", json={"done": True}).status_code == 422
    rep = client.get(f"/api/workspaces/{wid}/report").json()
    assert rep["score"]["value"] > before
    legal = next(a for a in rep["accounts"] if a["code"] == "6400")
    assert legal["note"]["text"] == "Litigation settlement"
    # clearing a note removes it
    client.put(f"/api/workspaces/{wid}/notes/2026-11/6400", json={"text": "  "})
    rep = client.get(f"/api/workspaces/{wid}/report").json()
    assert next(a for a in rep["accounts"] if a["code"] == "6400")["note"] == {}


def test_period_navigation_and_delete(client, demo_ws):
    wid = demo_ws["id"]
    assert client.get(f"/api/workspaces/{wid}/report?period=2026-06").json()["period"] == "2026-06"
    assert client.get(f"/api/workspaces/{wid}/report?period=2030-01").status_code == 422
    assert client.get(f"/api/workspaces/{wid}/report?period=nope").status_code == 422
    assert client.delete(f"/api/workspaces/{wid}/periods/2026-11").status_code == 204
    assert client.get(f"/api/workspaces/{wid}").json()["latest_period"] == "2026-10"
    assert client.delete(f"/api/workspaces/{wid}/periods/2026-11").status_code == 404


def test_exports(client, demo_ws):
    wid = demo_ws["id"]
    x = client.get(f"/api/workspaces/{wid}/export.xlsx")
    assert x.status_code == 200 and "attachment" in x.headers["content-disposition"]
    wb = load_workbook(io.BytesIO(x.content))
    assert {"Summary", "P&L", "Balance sheet", "Flux analysis", "Anomalies", "Account detail", "Trend",
            "Controls"} <= set(wb.sheetnames)
    h = client.get(f"/api/workspaces/{wid}/export.html?period=2026-10")
    assert h.status_code == 200 and "October 2026" in h.text and "<script" not in h.text


def test_html_export_escapes_user_text(client, demo_ws):
    wid = demo_ws["id"]
    client.put(f"/api/workspaces/{wid}/notes/2026-11/6400", json={"text": "<script>alert(1)</script>"})
    h = client.get(f"/api/workspaces/{wid}/export.html").text
    assert "<script>alert" not in h and "&lt;script&gt;" in h


def test_unknown_workspace_404s(client):
    for path in ["/report", "/periods", "/accounts", "/kpis", "/audit", "/export.xlsx"]:
        assert client.get(f"/api/workspaces/nope{path}").status_code == 404


def test_upload_pl_only_natural(client):
    wid = client.post("/api/workspaces", json={"name": "Shop"}).json()["id"]
    df = pd.DataFrame({"Account": ["Sales", "Cost of goods sold", "Rent"], "Amount": [1000, 400, 100]})
    r = client.post(f"/api/workspaces/{wid}/upload", files={"file": ("pl_2026-04.csv", df.to_csv(index=False).encode())})
    assert r.json()["sign_convention"] == "natural"
    rep = client.get(f"/api/workspaces/{wid}/report").json()
    assert rep["metrics"]["current"]["ebitda"] == 500


def test_ap_duplicate_note_round_trip_and_checklist(client):
    wid = client.post("/api/demo?kind=ap").json()["id"]
    r = client.get(f"/api/workspaces/{wid}/report").json()
    dup = r["duplicates"][0]
    assert dup["note"] == {}
    assert not next(c for c in r["checklist"] if c["key"] == "duplicates")["done"]
    ok = client.put(f"/api/workspaces/{wid}/notes/{r['period']}/dup:{dup['id']}", json={"text": "Voided B1144"})
    assert ok.status_code == 200
    r = client.get(f"/api/workspaces/{wid}/report").json()
    assert r["duplicates"][0]["note"]["text"] == "Voided B1144"
    assert next(c for c in r["checklist"] if c["key"] == "duplicates")["done"]


def test_portfolio_lists_every_kind(client):
    for k in ("ledger", "ar", "ap"):
        client.post(f"/api/demo?kind={k}")
    client.post("/api/workspaces", json={"name": "Empty"})
    p = client.get("/api/portfolio").json()
    assert sorted(x["kind"] for x in p if not x.get("empty")) == ["ap", "ar", "ledger"]
    assert any(x.get("empty") for x in p)
    assert all(0 <= x["score"]["value"] <= 100 for x in p if not x.get("empty"))


def test_group_rollup_combines_ar_and_ap_into_cash_outlook(client):
    for k in ("ledger", "ar", "ap"):
        client.post(f"/api/demo?kind={k}")
    [g] = client.get("/api/group").json()
    assert g["currency"] == "USD" and len(g["entities"]) == 3
    assert g["has_ledger"] and g["has_ar"] and g["has_ap"]
    w = g["weeks"]
    assert abs(sum(x["inflow"] - x["outflow"] for x in w) - g["net_4w"]) < 0.01
    assert abs(w[-1]["cumulative"] - g["net_4w"]) < 0.01
    assert abs(g["ending_cash_4w"] - (g["cash"] + g["net_4w"])) < 0.01
    assert g["headline"].startswith("Group:")


def test_group_empty(client):
    assert client.get("/api/group").json() == []
