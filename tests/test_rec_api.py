"""Bank reconciliation workspaces through the HTTP API."""
import io
import json

from openpyxl import load_workbook

from closeloop.sample_data import generate_bank_sample


def test_bank_rec_flow(client):
    bank, gl = generate_bank_sample()
    wid = client.post("/api/workspaces", json={"name": "Op account", "kind": "bank_rec"}).json()["id"]
    assert client.get(f"/api/workspaces/{wid}/report").status_code == 409

    # side guessed from the filename, the other side reported as missing
    r = client.post(f"/api/workspaces/{wid}/upload", files={"file": ("Bank_Statement_Nov-26.csv", bank)}).json()
    assert r["kind"] == "bank_rec" and r["side"] == "bank" and r["missing"] == ["gl"] and r["periods"] == ["2026-11"]
    partial = client.get(f"/api/workspaces/{wid}/report").json()
    assert partial["missing"] == ["gl"] and partial["score"]["value"] == 0
    assert client.get(f"/api/workspaces/{wid}/export.xlsx").status_code == 409

    # explicit side wins over the filename
    r = client.post(f"/api/workspaces/{wid}/upload", data={"side": "gl"}, files={"file": ("cash.csv", gl)}).json()
    assert r["side"] == "gl" and r["missing"] == []

    rep = client.get(f"/api/workspaces/{wid}/report").json()
    json.dumps(rep, allow_nan=False)
    assert rep["kind"] == "bank_rec" and abs(rep["statement"]["difference"] - 270.0) < 0.005
    assert [k["key"] for k in rep["kpis"]][:2] == ["difference", "match_rate"]
    assert any(x["category_key"] == "transposition" for x in rep["unmatched_bank"])
    assert not next(c for c in rep["checklist"] if c["key"] == "items_reviewed")["done"]

    # review notes on every reconciling item tick the auto checklist item
    for x in rep["unmatched_bank"] + rep["unmatched_gl"]:
        assert client.put(f"/api/workspaces/{wid}/notes/2026-11/{x['id']}", json={"text": "Reviewed"}).status_code == 200
    rep = client.get(f"/api/workspaces/{wid}/report").json()
    assert next(c for c in rep["checklist"] if c["key"] == "items_reviewed")["done"]
    assert rep["unmatched_gl"][0]["review"]["text"] == "Reviewed"
    assert client.put(f"/api/workspaces/{wid}/checklist/2026-11/approved", json={"done": True}).status_code == 200
    assert client.put(f"/api/workspaces/{wid}/checklist/2026-11/items_reviewed", json={"done": True}).status_code == 422

    x = client.get(f"/api/workspaces/{wid}/export.xlsx")
    wb = load_workbook(io.BytesIO(x.content))
    assert wb.sheetnames == ["Reconciliation", "Reconciling items", "Matches", "Checks"]
    h = client.get(f"/api/workspaces/{wid}/export.html").text
    assert "Unexplained difference" in h

    a = client.post(f"/api/workspaces/{wid}/ask", json={"question": "What makes up the difference?"}).json()
    assert a["intent"] == "difference" and "transposition" in a["answer"]
    assert client.post(f"/api/workspaces/{wid}/ask", json={"question": "how were lines matched"}).json()["chart"]
    assert client.post(f"/api/workspaces/{wid}/ask", json={"question": "outstanding cheques"}).json()["table"]
    assert "Reconciling items" in client.get(f"/api/workspaces/{wid}/memo").json()["markdown"]

    assert client.post(f"/api/workspaces/{wid}/upload", data={"side": "x"}, files={"file": ("a.csv", gl)}).status_code == 422


def test_bank_rec_demo_in_portfolio(client):
    assert client.post("/api/demo?kind=bank_rec").status_code == 201
    port = client.get("/api/portfolio").json()
    rec = next(p for p in port if p["kind"] == "bank_rec")
    assert rec["kpis"][0]["key"] == "difference" and rec["alerts"] >= 1
    assert client.get("/api/group").json() == []
