import io

import pytest
from openpyxl import load_workbook

from closeloop.engine import build_report
from closeloop.ingest import IngestError
from closeloop.sample_data import generate, write_team_report_sample
from closeloop.template import _bind, calibrate, column_role, learn, render, to_excel


@pytest.fixture(scope="module")
def names():
    df = generate()
    return df.drop_duplicates("account_code").set_index("account_code")["account_name"].to_dict()


@pytest.mark.parametrize("header,role", [
    ("Oct-26 Actual", "current"), ("Actual", "current"), ("Sep-26", "month"), ("Budget", "budget"), ("Var vs Bud", "bud_var"),
    ("Var", "var"), ("Var %", "var_pct"), ("Bud var %", "bud_var_pct"), ("YTD", "ytd"), ("YTD Budget", "ytd_budget"),
    ("PY", "yoy"), ("Prior month", "prior"), ("Notes", "unknown"), ("", "unknown"),
])
def test_column_roles(header, role):
    assert column_role(header) == role


@pytest.mark.parametrize("label,expected", [
    ("Net Sales", ("metric", "revenue")), ("Total overheads", ("metric", "opex")), ("IT & software", ("metric", "opex_software")),
    ("of which: 6400 Legal Fees", ("account", "6400")), ("Legal Fees", ("account", "6400")),
    ("Net profit", ("metric", "net_income")), ("EBITDA margin", ("metric", "ebitda_margin")),
    ("Salaries & Wage", ("metric", "opex_payroll")), ("Hosting & Infrastructure", ("account", "5000")), ("Customer NPS", ("none", None)), ("", ("none", None)),
])
def test_bind(names, label, expected):
    b, _ = _bind(label, names)
    assert (b["type"], b.get("key")) == expected


def test_learn_calibrate_render(tmp_path, names):
    path = write_team_report_sample(tmp_path)
    spec = learn(path.read_bytes(), path.name, names)
    assert spec["period"] == "2026-10"
    assert [c["role"] for c in spec["columns"]] == ["current", "prior", "var", "budget", "bud_var"]
    lines = generate()
    spec = calibrate(spec, build_report(lines, "2026-10"))
    v = spec["validation"]
    assert v["rate"] == 1.0 and v["checked"] >= 13 and v["scale_label"] == "thousands"
    cogs = next(r for r in spec["rows"] if r["label"] == "Cost of Sales")
    assert cogs["sign"] == -1  # learned: team shows expenses negative

    out = render(spec, build_report(lines, "2026-11"))
    assert out["period"] == "2026-11" and out["coverage"]["bound"] == out["coverage"]["lines"] - 1
    rev = next(r for r in out["rows"] if r["label"] == "Net Sales")
    nov = build_report(lines, "2026-11")["metrics"]["current"]["revenue"]
    assert rev["values"][0] == pytest.approx(nov / 1000)
    nps = next(r for r in out["rows"] if r["label"] == "Customer NPS")
    assert nps["status"] == "unmatched"

    wb = load_workbook(io.BytesIO(to_excel(out, "Halcyon")))
    ws = wb.active
    assert ws.cell(row=4, column=2).value == "November 2026 Actual"
    assert ws.cell(row=4, column=3).value == "October 2026"
    assert "thousands" in ws["A2"].value


def test_learn_errors(names):
    with pytest.raises(IngestError):
        learn(b"a,b\nfoo,bar\n", "x.csv", names)
    with pytest.raises(IngestError):
        learn(b"Line,Actual\nRevenue,abc\n", "x.csv", names)


def test_csv_template_month_columns(names):
    csv = b"Line,Nov 2026,Oct 2026\nRevenue,1,2\nRandom thing,3,4\n"
    spec = learn(csv, "x.csv", names)
    assert [c["role"] for c in spec["columns"]] == ["current", "prior"]


def test_template_api(client, demo_ws, tmp_path):
    wid = demo_ws["id"]
    assert client.get(f"/api/workspaces/{wid}/template").status_code == 404
    path = write_team_report_sample(tmp_path)
    r = client.post(f"/api/workspaces/{wid}/template", files={"file": (path.name, path.read_bytes())})
    assert r.status_code == 200
    body = r.json()
    assert body["validation"]["rate"] == 1.0 and body["period"] == "2026-11"
    idx = next(i for i, row in enumerate(body["rows"]) if row["label"] == "Customer NPS")
    bad = client.put(f"/api/workspaces/{wid}/template/rows/{idx}", json={"type": "formula", "key": "import os"})
    assert bad.status_code == 422
    ok = client.put(f"/api/workspaces/{wid}/template/rows/{idx}", json={"type": "formula", "key": "revenue / 1000"}).json()
    assert ok["rows"][idx]["status"] == "ok"
    assert client.put(f"/api/workspaces/{wid}/template/rows/999", json={"type": "none"}).status_code == 404
    assert client.get(f"/api/workspaces/{wid}/template?period=2026-09").json()["period"] == "2026-09"
    x = client.get(f"/api/workspaces/{wid}/template/export.xlsx")
    assert x.status_code == 200
    assert client.delete(f"/api/workspaces/{wid}/template").status_code == 204
    ar = client.post("/api/demo?kind=ar").json()
    assert client.get(f"/api/workspaces/{ar['id']}/template").status_code == 422
    empty = client.post("/api/workspaces", json={"name": "e"}).json()
    assert client.post(f"/api/workspaces/{empty['id']}/template", files={"file": (path.name, path.read_bytes())}).status_code == 409
