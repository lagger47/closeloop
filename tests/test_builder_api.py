"""Report Builder through the HTTP API: upload any file, brief it, compare months, export, ask."""
import io
import json

from openpyxl import Workbook, load_workbook

from closeloop.sample_data import write_aging_samples


def _samples(tmp_path):
    return {p.name: p for p in write_aging_samples(tmp_path)}


def _upload(client, wid, path):
    with open(path, "rb") as fh:
        return client.post(f"/api/workspaces/{wid}/upload", files={"file": (path.name, fh)})


def test_any_file_flow_with_two_months(client, tmp_path):
    s = _samples(tmp_path)
    wid = client.post("/api/workspaces", json={"name": "Aging", "kind": "custom"}).json()["id"]
    r1 = _upload(client, wid, s["Customer_Aging_Oct-26.xlsx"])
    assert r1.status_code == 200, r1.text
    body = r1.json()
    assert body["kind"] == "custom" and body["periods"] == ["2026-10"] and not body["has_recipe"]
    assert any(c["role"] == "bucket" for c in body["profile"])

    st = client.get(f"/api/workspaces/{wid}/builder").json()
    assert st["period"] == "2026-10" and st["roles"] and not st["saved"]

    brief = "Group by Customer and Sales Rep, compare with last month, flag anything over 90 days. Show the top 15."
    res = client.put(f"/api/workspaces/{wid}/builder/recipe", json={"brief": brief}).json()
    assert res["notes"] and res["recipe"]["top_n"] == 15
    assert client.get(f"/api/workspaces/{wid}/builder").json()["brief"] == brief

    assert _upload(client, wid, s["Customer_Aging_Nov-26.xlsx"]).json()["periods"] == ["2026-11"]
    rep = client.get(f"/api/workspaces/{wid}/report").json()
    json.dumps(rep, allow_nan=False)
    assert rep["kind"] == "custom" and rep["period"] == "2026-11" and rep["periods"] == ["2026-10", "2026-11"]
    assert rep["comparison"] and rep["comparison"]["movers"]
    assert rep["aging"]["buckets"] and rep["charts"] and rep["insights"] and rep["kpis"]
    assert 0 <= rep["score"]["value"] <= 100 and rep["narrative"]["headline"]

    older = client.get(f"/api/workspaces/{wid}/report?period=2026-10").json()
    assert older["comparison"] is None

    x = client.get(f"/api/workspaces/{wid}/export.xlsx")
    assert x.status_code == 200
    wb = load_workbook(io.BytesIO(x.content))
    assert "Summary" in wb.sheetnames and "Data" in wb.sheetnames
    h = client.get(f"/api/workspaces/{wid}/export.html")
    assert h.status_code == 200 and h.text.startswith("<!DOCTYPE html>") and "<table>" in h.text

    a = client.post(f"/api/workspaces/{wid}/ask", json={"question": "What changed vs last time?"}).json()
    assert a["intent"] == "compare" and a["chart"]["diverging"]
    assert client.post(f"/api/workspaces/{wid}/ask", json={"question": "show the aging"}).json()["intent"] == "aging"
    assert client.post(f"/api/workspaces/{wid}/ask", json={"question": "top 5"}).json()["intent"] == "top"
    m = client.get(f"/api/workspaces/{wid}/memo").json()
    assert m["markdown"].startswith("# ")

    reset = client.put(f"/api/workspaces/{wid}/builder/recipe", json={"reset": True}).json()
    assert reset["recipe"]["top_n"] != 15 or reset["notes"] == []


def test_report_filters_by_customer_and_group(client, tmp_path):
    s = _samples(tmp_path)
    wid = client.post("/api/workspaces", json={"name": "Aging", "kind": "custom"}).json()["id"]
    _upload(client, wid, s["Customer_Aging_Oct-26.xlsx"])
    _upload(client, wid, s["Customer_Aging_Nov-26.xlsx"])

    full = client.get(f"/api/workspaces/{wid}/report").json()
    opts = {o["column"]: o for o in full["filter_options"]}
    assert "Customer" in opts and "Sales Rep" in opts
    assert full["active_filters"] == [] and full["unfiltered_rows"] == full["rows"]
    total = full["kpis"][0]["value"]

    # filter to one sales rep's book of customers
    rep = opts["Sales Rep"]["values"][0]["value"]
    f = json.dumps([{"column": "Sales Rep", "op": "in", "value": [rep]}])
    one = client.get(f"/api/workspaces/{wid}/report?filters={f}").json()
    assert one["rows"] < full["rows"] and one["kpis"][0]["value"] < total
    assert one["active_filters"][0]["value"] == [rep]
    assert one["unfiltered_rows"] == full["unfiltered_rows"]
    # every breakdown row belongs to the selected rep
    rep_bd = next(b for b in one["breakdowns"] if b["label"].lower().startswith("sales"))
    assert [r["key"] for r in rep_bd["rows"]] == [rep]

    # a group of two specific customers
    c1, c2 = (v["value"] for v in opts["Customer"]["values"][:2])
    f2 = json.dumps([{"column": "Customer", "op": "in", "value": [c1, c2]}])
    two = client.get(f"/api/workspaces/{wid}/report?filters={f2}").json()
    cust_bd = next(b for b in two["breakdowns"] if b["label"] == opts["Customer"]["label"])
    assert sorted(r["key"] for r in cust_bd["rows"]) == sorted([c1, c2])

    # filtered export only contains the selection
    x = client.get(f"/api/workspaces/{wid}/export.xlsx?filters={f2}")
    assert x.status_code == 200
    wb = load_workbook(io.BytesIO(x.content))
    data = "\n".join(str(c.value) for row in wb["Data"].iter_rows() for c in row if c.value is not None)
    assert c1 in data and c2 in data

    # bad filter payloads are rejected, unknown columns ignored
    assert client.get(f"/api/workspaces/{wid}/report?filters=notjson").status_code == 422
    assert client.get(f'/api/workspaces/{wid}/report?filters={json.dumps([{"column": "Sales Rep", "op": "sql", "value": "x"}])}').status_code == 422
    nf = client.get(f'/api/workspaces/{wid}/report?filters={json.dumps([{"column": "Ghost", "op": "in", "value": ["x"]}])}').json()
    assert nf["active_filters"] == [] and nf["rows"] == full["rows"]


def test_unknown_file_auto_routes_to_builder(client):
    wb = Workbook()
    ws = wb.active
    ws.append(["Region", "Product", "Order date", "Revenue"])
    for i in range(30):
        ws.append(["EMEA" if i % 2 else "Americas", f"P{i % 4}", f"2026-{(i % 6) + 1:02d}-15", 1000 + i * 37])
    buf = io.BytesIO()
    wb.save(buf)
    wid = client.post("/api/workspaces", json={"name": "Sales"}).json()["id"]
    r = client.post(f"/api/workspaces/{wid}/upload", files={"file": ("sales_2026-06.xlsx", buf.getvalue())})
    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "custom" and r.json()["detected"]
    rep = client.get(f"/api/workspaces/{wid}/report").json()
    assert rep["breakdowns"] and rep["aging"] is None
    json.dumps(rep, allow_nan=False)


def test_builder_validation(client, demo_ws):
    assert client.get(f"/api/workspaces/{demo_ws['id']}/builder").status_code == 422
    wid = client.post("/api/workspaces", json={"name": "Empty", "kind": "custom"}).json()["id"]
    assert client.get(f"/api/workspaces/{wid}/builder").status_code == 409
    assert client.get(f"/api/workspaces/{wid}/report").status_code == 409


def test_bad_recipe_column_rejected(client, tmp_path):
    s = _samples(tmp_path)
    wid = client.post("/api/workspaces", json={"name": "Aging", "kind": "custom"}).json()["id"]
    _upload(client, wid, s["Customer_Aging_Nov-26.xlsx"])
    recipe = client.get(f"/api/workspaces/{wid}/builder").json()["recipe"]
    recipe["columns"]["Nope"] = {"role": "amount", "label": "Nope"}
    assert client.put(f"/api/workspaces/{wid}/builder/recipe", json={"recipe": recipe}).status_code == 422


def test_custom_demo_and_portfolio(client):
    r = client.post("/api/demo?kind=custom")
    assert r.status_code == 201
    wid = r.json()["id"]
    rep = client.get(f"/api/workspaces/{wid}/report").json()
    assert rep["comparison"] and rep["exceptions"]
    port = client.get("/api/portfolio").json()
    assert any(p["kind"] == "custom" for p in port)
    client.post("/api/demo?kind=ar")
    assert client.get("/api/group").status_code == 200


def test_invoice_level_file_routes_and_delete_period(client, tmp_path):
    s = _samples(tmp_path)
    wid = client.post("/api/workspaces", json={"name": "Inv", "kind": "custom"}).json()["id"]
    assert _upload(client, wid, s["Open_Invoices_Nov-26.xlsx"]).status_code == 200
    rep = client.get(f"/api/workspaces/{wid}/report").json()
    assert rep["aging"] and any(c["name"].lower().startswith(("days", "bucket")) for c in rep["table"]["columns"])
    assert client.delete(f"/api/workspaces/{wid}/periods/{rep['period']}").status_code == 204
    assert client.get(f"/api/workspaces/{wid}").json()["n_periods"] == 0
