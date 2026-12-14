"""API tests for the CloseLoop AR app."""

from __future__ import annotations

import io
import json

import pandas as pd

from closeloop.sample_data import generate_analyst_map, generate_ar


def _csv(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False).encode()


def test_health_and_meta(client):
    assert client.get("/api/health").json()["ok"] is True
    meta = client.get("/api/meta").json()
    keys = {d["key"] for d in meta["dimensions"]}
    assert {"credit_analyst", "dispute_analyst", "region", "plant", "customer"} <= keys
    assert {t["type"] for t in meta["types"]} >= {"invoice", "credit", "deduction"}


def test_workspace_crud(client):
    ws = client.post("/api/workspaces", json={"name": "EMEA AR", "currency": "EUR"}).json()
    assert ws["kind"] == "ar" and ws["settings"]["currency"] == "EUR"
    wid = ws["id"]
    assert client.get(f"/api/workspaces/{wid}").json()["name"] == "EMEA AR"
    client.patch(f"/api/workspaces/{wid}", json={"name": "EMEA Receivables"})
    assert client.get(f"/api/workspaces/{wid}").json()["name"] == "EMEA Receivables"
    assert client.delete(f"/api/workspaces/{wid}").status_code == 204
    assert client.get(f"/api/workspaces/{wid}").status_code == 404


def test_demo_seeds_snapshots_mapping_and_analysts(demo_ws, client):
    wid = demo_ws["id"]
    assert demo_ws["kind"] == "ar"
    assert demo_ws["n_periods"] == 10
    assert client.get(f"/api/workspaces/{wid}/analysts").json()["count"] == 24
    mp = client.get(f"/api/workspaces/{wid}/mapping").json()
    assert mp["mapping"]["amount"] == "Amount in USD"


def test_report_dimensions_filters_and_top_n(demo_ws, client):
    wid = demo_ws["id"]
    r = client.get(f"/api/workspaces/{wid}/report").json()
    assert r["dimension"] == "credit_analyst"
    assert r["team"]["open"] > 0 and 0 <= r["team"]["pastdue_pct"] <= 1
    assert len(r["trend"]["points"]) == 10
    assert r["has_prior"] is True
    # region view, top 2
    r2 = client.get(f"/api/workspaces/{wid}/report", params={"dimension": "region", "top_n": 2}).json()
    assert len(r2["rows"]) == 2
    assert r2["rows"][0]["open"] >= r2["rows"][1]["open"]
    # filter to one region narrows the team total
    f = json.dumps([{"column": "region", "op": "in", "value": [r2["rows"][0]["name"]]}])
    r3 = client.get(f"/api/workspaces/{wid}/report", params={"dimension": "credit_analyst", "filters": f}).json()
    assert r3["team"]["open"] <= r["team"]["open"]
    assert abs(r3["team"]["open"] - r2["rows"][0]["open"]) < 1.0


def test_customers_and_aging_present(demo_ws, client):
    r = client.get(f"/api/workspaces/{demo_ws['id']}/report", params={"dimension": "customer"}).json()
    assert r["rows"] and r["customers"]
    assert len(r["aging"]) >= 2


def test_upload_detects_date_and_appends_snapshot(client):
    ws = client.post("/api/workspaces", json={"name": "Manual"}).json()
    wid = ws["id"]
    snaps = generate_ar(days=2)
    for day, df in snaps:
        res = client.post(f"/api/workspaces/{wid}/upload",
                          files={"file": (f"Global_AR_Report_{day}.csv", _csv(df), "text/csv")})
        assert res.status_code == 200, res.text
        assert res.json()["period"] == day
    assert client.get(f"/api/workspaces/{wid}").json()["n_periods"] == 2
    r = client.get(f"/api/workspaces/{wid}/report").json()
    assert r["as_of"] == snaps[-1][0]
    assert r["team"]["collected"] >= 0


def test_mapping_edit_and_preview(demo_ws, client):
    wid = demo_ws["id"]
    mp = client.get(f"/api/workspaces/{wid}/mapping").json()
    mapping = mp["mapping"]
    out = client.put(f"/api/workspaces/{wid}/mapping", json={"mapping": mapping}).json()
    assert out["ok"] is True
    labels = {t["type"]: t for t in out["preview"]["types"]}
    assert labels["invoice"]["collectible"] is True
    assert labels["deduction"]["collectible"] is False
    # amount is required
    bad = client.put(f"/api/workspaces/{wid}/mapping", json={"mapping": {"customer_no": "Account"}})
    assert bad.status_code == 422


def test_analyst_map_upload_and_edit(client):
    ws = client.post("/api/workspaces", json={"name": "Mapping test"}).json()
    wid = ws["id"]
    amap = generate_analyst_map()
    res = client.post(f"/api/workspaces/{wid}/analysts/upload",
                      files={"file": ("Analyst_Mapping.csv", _csv(amap), "text/csv")})
    assert res.status_code == 200 and res.json()["count"] == 24
    rows = client.get(f"/api/workspaces/{wid}/analysts").json()["rows"]
    rows[0]["credit_analyst"] = "New Owner"
    client.put(f"/api/workspaces/{wid}/analysts", json={"rows": rows})
    back = client.get(f"/api/workspaces/{wid}/analysts").json()["rows"]
    assert any(r["credit_analyst"] == "New Owner" for r in back)


def test_periods_delete(demo_ws, client):
    wid = demo_ws["id"]
    ps = client.get(f"/api/workspaces/{wid}/periods").json()
    assert len(ps) == 10 and ps[0]["label"]
    assert client.delete(f"/api/workspaces/{wid}/periods/{ps[0]['period']}").status_code == 204
    assert len(client.get(f"/api/workspaces/{wid}/periods").json()) == 9


def test_exports(demo_ws, client):
    wid = demo_ws["id"]
    xl = client.get(f"/api/workspaces/{wid}/export.xlsx")
    assert xl.status_code == 200 and xl.content[:2] == b"PK"
    ht = client.get(f"/api/workspaces/{wid}/export.html", params={"dimension": "region"})
    assert ht.status_code == 200 and "AR by region" in ht.text


def test_portfolio(demo_ws, client):
    pf = client.get("/api/portfolio").json()
    assert pf["workspaces"] and pf["workspaces"][0]["open"] > 0


def test_report_needs_data(client):
    ws = client.post("/api/workspaces", json={"name": "Empty"}).json()
    assert client.get(f"/api/workspaces/{ws['id']}/report").status_code == 409


def test_bad_file_is_rejected(client):
    ws = client.post("/api/workspaces", json={"name": "Junk"}).json()
    res = client.post(f"/api/workspaces/{ws['id']}/upload",
                      files={"file": ("empty.csv", io.BytesIO(b"").read(), "text/csv")})
    assert res.status_code == 422
