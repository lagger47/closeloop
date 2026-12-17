"""API tests for the CloseLoop AR app."""

from __future__ import annotations

import io
import json

import pandas as pd
import pytest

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


def test_start_picks_the_portfolio_to_reopen_on(client):
    # Nothing yet → open the portfolio grid.
    assert client.get("/api/start").json()["workspace"] is None
    a = client.post("/api/workspaces", json={"name": "Only one"}).json()["id"]
    # A single portfolio is always the one to open, even before any data is uploaded.
    assert client.get("/api/start").json()["workspace"] == a
    b = client.post("/api/workspaces", json={"name": "Second"}).json()["id"]
    # Two portfolios, neither viewed nor with data → ambiguous, so back to the grid.
    assert client.get("/api/start").json()["workspace"] is None
    # Viewing one records it as the one to reopen on.
    assert client.post(f"/api/workspaces/{b}/opened").status_code == 204
    assert client.get("/api/start").json()["workspace"] == b
    # A deleted last-viewed portfolio never wins; here only `a` remains → it is chosen.
    assert client.delete(f"/api/workspaces/{b}").status_code == 204
    assert client.get("/api/start").json()["workspace"] == a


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


def test_upload_explicit_period_overrides_filename(client):
    """A past day can be backfilled even when the file name carries no date."""
    ws = client.post("/api/workspaces", json={"name": "Backfill"}).json()
    wid = ws["id"]
    snaps = generate_ar(days=2)
    # filenames have NO date; set the period explicitly via the form field
    client.post(f"/api/workspaces/{wid}/upload", data={"period": snaps[1][0]},
                files={"file": ("today.csv", _csv(snaps[1][1]), "text/csv")})
    r1 = client.post(f"/api/workspaces/{wid}/upload", data={"period": snaps[0][0]},
                     files={"file": ("book.csv", _csv(snaps[0][1]), "text/csv")})
    assert r1.json()["period"] == snaps[0][0]
    periods = [p["period"] for p in client.get(f"/api/workspaces/{wid}/periods").json()]
    assert set(periods) == {snaps[0][0], snaps[1][0]}       # both days present, not collapsed onto today
    # a bad period is rejected
    bad = client.post(f"/api/workspaces/{wid}/upload", data={"period": "2026/13/40"},
                      files={"file": ("x.csv", _csv(snaps[0][1]), "text/csv")})
    assert bad.status_code == 422


def test_parse_cache_reuses_frames(client):
    """Repeated report builds reuse cached parsed frames instead of re-parsing raw files."""
    ws = client.post("/api/workspaces", json={"name": "Cached"}).json()
    wid = ws["id"]
    for day, df in generate_ar(days=3):
        client.post(f"/api/workspaces/{wid}/upload", data={"period": day},
                    files={"file": ("f.csv", _csv(df), "text/csv")})
    app = client.app
    app.state.parse_cache.clear()
    client.get(f"/api/workspaces/{wid}/report")
    assert len(app.state.parse_cache) == 3                  # one entry per day, parsed once
    snap = dict(app.state.parse_cache)
    client.get(f"/api/workspaces/{wid}/report", params={"dimension": "region"})
    # same objects reused (no re-parse): identity holds
    assert all(app.state.parse_cache[k] is snap[k] for k in snap)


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


def test_report_self_heals_stale_amount_column(demo_ws, client):
    """A new day's export whose amount header differs must not blank the dashboard:
    the stored mapping heals against the file's real columns and the book still values."""
    wid = demo_ws["id"]
    mapping = client.get(f"/api/workspaces/{wid}/mapping").json()["mapping"]
    mapping["amount"] = "Open Amount (legacy header no longer present)"
    assert client.put(f"/api/workspaces/{wid}/mapping", json={"mapping": mapping}).status_code == 200
    r = client.get(f"/api/workspaces/{wid}/report")
    assert r.status_code == 200
    j = r.json()
    assert j["team"]["open"] > 0                       # book valued despite the stale header
    assert j["mapping"]["amount"] == "Amount in USD"   # re-detected the real column


def test_mapping_endpoints_never_500(demo_ws, client):
    """Columns & rules must never return a 500 that freezes the tab, whatever the mapping."""
    wid = demo_ws["id"]
    # A mapping whose amount column is absent is tolerated (healed) rather than fatal.
    gm = client.get(f"/api/workspaces/{wid}/mapping")
    assert gm.status_code == 200
    assert "preview" in gm.json()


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
    assert "AR_leadership" in xl.headers.get("content-disposition", "")
    ht = client.get(f"/api/workspaces/{wid}/export.html")
    assert ht.status_code == 200
    # the leadership report carries every section of the management layout
    for section in ("Overall", "By credit analyst", "By dispute analyst", "Total AR", "% Collected from Past Due"):
        assert section in ht.text
    # each breakdown table names its own dimension in the first column — not all "Credit analyst"
    # (regression: plant/customer/customer-group tables reused the credit-analyst column layout).
    for header in ('<th class="l">Credit analyst</th>', '<th class="l">Plant</th>',
                   '<th class="l">Customer</th>', '<th class="l">Dispute analyst</th>'):
        assert header in ht.text
    # a Save-as-PDF toolbar is present; print mode auto-opens the dialog
    assert 'class="pdfbar"' in ht.text and "Save as PDF" in ht.text
    assert "window.print()" in client.get(f"/api/workspaces/{wid}/export.html?print=1").text
    # the executive summary (narrative + AR-movement waterfall + attention) leads the report
    for frag in ("Executive summary", "AR movement", "Needs attention"):
        assert frag in ht.text
    # the Excel workbook opens on a dedicated Executive summary sheet
    from io import BytesIO

    from openpyxl import load_workbook
    wb = load_workbook(BytesIO(xl.content))
    assert wb.sheetnames[0] == "Executive summary"

    # promise-to-pay: collectors' "Set to pay / PTP" notes surface as their own section and sheet,
    # account-level, so management can see who committed to pay and how much.
    assert "<h2>Promise to pay</h2>" in ht.text and "Promised to pay" in ht.text
    assert "Promise to pay" in wb.sheetnames
    pw = wb["Promise to pay"]
    assert [pw.cell(4, i).value for i in range(1, 8)] == \
        ["#", "Customer", "Credit analyst", "Promised to pay", "Past due", "Aging", "Status note"]
    assert isinstance(pw.cell(5, 4).value, (int, float)) and pw.cell(5, 4).value > 0  # a real promised amount

    # the export honours the as_of day — an earlier day differs from the latest, and the
    # filename and report heading name that day (fixes "export always gives the latest day").
    days = client.get(f"/api/workspaces/{wid}/report").json()["periods"]
    first, last = days[0], days[-1]
    xl_first = client.get(f"/api/workspaces/{wid}/export.xlsx?as_of={first}")
    assert first in xl_first.headers.get("content-disposition", "")
    h_first = client.get(f"/api/workspaces/{wid}/export.html?as_of={first}").text
    h_last = client.get(f"/api/workspaces/{wid}/export.html?as_of={last}").text
    assert f"as of <b>{first}</b>" in h_first and f"as of <b>{last}</b>" in h_last
    assert h_first != h_last


def test_save_xlsx_writes_the_file_to_disk(demo_ws, client, tmp_path, monkeypatch):
    # The desktop window can't use <a download>, so the server saves the workbook itself and
    # returns where it landed. Point "Downloads" at a temp folder for the test.
    monkeypatch.setenv("CLOSELOOP_DOWNLOADS", str(tmp_path))
    r = client.post(f"/api/workspaces/{demo_ws['id']}/save.xlsx")
    assert r.status_code == 200
    body = r.json()
    assert body["saved"] is True and body["filename"].endswith(".xlsx")
    saved = tmp_path / body["filename"]
    assert saved.exists() and saved.read_bytes()[:2] == b"PK"   # a real .xlsx (zip) on disk
    assert body["folder"] == str(tmp_path)


def test_report_has_buckets_and_baseline(demo_ws, client):
    r = client.get(f"/api/workspaces/{demo_ws['id']}/report").json()
    assert r["buckets"]
    assert r["team"]["target"] > 0 and r["team"]["attainment"] is not None
    assert r["rows"][0]["target"] >= 0
    assert "collected_by_bucket" in r["team"]


def test_analyst_detail_endpoint(demo_ws, client):
    wid = demo_ws["id"]
    name = client.get(f"/api/workspaces/{wid}/report").json()["rows"][0]["name"]
    d = client.get(f"/api/workspaces/{wid}/analyst", params={"name": name}).json()
    assert d["name"] == name
    assert len(d["daily"]) == 10
    assert d["customers"] and d["aging"]


def test_baseline_patch_changes_targets(demo_ws, client):
    wid = demo_ws["id"]
    name = client.get(f"/api/workspaces/{wid}/report").json()["rows"][0]["name"]
    client.patch(f"/api/workspaces/{wid}", json={"settings": {
        "baseline": {"basis": "past_due", "pct": 0.2, "overrides": {name: 12345}}}})
    row = {x["name"]: x for x in client.get(f"/api/workspaces/{wid}/report").json()["rows"]}[name]
    assert round(row["target"]) == 12345


def test_explore_endpoint_every_dimension_and_comparison(demo_ws, client):
    wid = demo_ws["id"]
    x = client.get(f"/api/workspaces/{wid}/explore").json()
    assert x["kind"] == "explore"
    # one block per dimension that actually varies, each carrying the full measure set
    assert len(x["dimensions"]) >= 5
    blk = next(d for d in x["dimensions"] if d["key"] == "region")
    assert blk["rows"] and {"open", "past_due", "collected", "attainment"} <= set(blk["rows"][0])
    assert {m["key"] for m in x["measures"]} >= {"open", "collected", "deductions_resolved", "attainment"}
    # a default comparison day is chosen, and each row carries its prior-day levels for deltas
    assert x["compare"] and x["compare"] != x["as_of"]
    assert "prev" in blk["rows"][0] and "open" in blk["rows"][0]["prev"]


def test_explore_respects_explicit_compare_and_filters(demo_ws, client):
    wid = demo_ws["id"]
    periods = client.get(f"/api/workspaces/{wid}/report").json()["periods"]
    f = json.dumps([{"column": "region", "op": "in", "value": ["North America"]}])
    x = client.get(f"/api/workspaces/{wid}/explore",
                   params={"as_of": periods[-1], "compare": periods[0], "filters": f}).json()
    assert x["compare"] == periods[0]
    # the filter narrows the book — region now resolves to a single value, so it drops out
    assert all(d["key"] != "region" for d in x["dimensions"])
    assert x["active_filters"] == [{"column": "region", "op": "in", "value": ["North America"]}]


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


def test_auto_import_scans_folder_and_dedups(demo_ws, client, tmp_path):
    wid = demo_ws["id"]
    folder = tmp_path / "synced"
    folder.mkdir()
    # a day not already in the demo (demo ends 2026-12-11)
    df = generate_ar()[-1][1]
    (folder / "Global_AR_Report_2026-12-13.csv").write_bytes(_csv(df))

    # default config: off
    cfg = client.get(f"/api/workspaces/{wid}/auto-import").json()
    assert cfg["enabled"] is False and cfg["ingested"] == 0 and cfg["interval_secs"] >= 15

    # configure + enable
    cfg = client.put(f"/api/workspaces/{wid}/auto-import",
                     json={"enabled": True, "path": str(folder)}).json()
    assert cfg["enabled"] is True and cfg["path"] == str(folder)

    # first scan imports the new day
    out = client.post(f"/api/workspaces/{wid}/auto-import/scan").json()
    assert out["result"]["ok"] is True
    assert [i["period"] for i in out["result"]["imported"]] == ["2026-12-13"]
    assert out["config"]["ingested"] == 1
    assert "2026-12-13" in {p["period"] for p in client.get(f"/api/workspaces/{wid}/periods").json()}

    # second scan is idempotent — nothing new
    out2 = client.post(f"/api/workspaces/{wid}/auto-import/scan").json()
    assert out2["result"]["imported"] == [] and out2["result"]["scanned"] == 1


def test_auto_import_missing_path_is_reported_not_thrown(demo_ws, client, tmp_path):
    wid = demo_ws["id"]
    client.put(f"/api/workspaces/{wid}/auto-import",
               json={"enabled": True, "path": str(tmp_path / "does-not-exist")})
    out = client.post(f"/api/workspaces/{wid}/auto-import/scan").json()
    assert out["result"]["ok"] is False and "not found" in out["result"]["error"].lower()


def test_auto_import_config_survives_runtime_state(demo_ws, client, tmp_path):
    # editing the path/enable from the UI must not wipe the watcher's ingested-file memory
    wid = demo_ws["id"]
    folder = tmp_path / "s2"
    folder.mkdir()
    (folder / "Global_AR_Report_2026-12-14.csv").write_bytes(_csv(generate_ar()[-1][1]))
    client.put(f"/api/workspaces/{wid}/auto-import", json={"enabled": True, "path": str(folder)})
    client.post(f"/api/workspaces/{wid}/auto-import/scan")
    # toggle enable off then on — ingested count (seen set) is preserved
    client.put(f"/api/workspaces/{wid}/auto-import", json={"enabled": False})
    cfg = client.put(f"/api/workspaces/{wid}/auto-import", json={"enabled": True}).json()
    assert cfg["ingested"] == 1


def test_leaders_endpoint_carries_month_trend_regions_top5_and_deltas(demo_ws, client):
    wid = demo_ws["id"]
    lead = client.get(f"/api/workspaces/{wid}/leaders").json()
    month = lead["month"]
    assert month["days_uploaded"] >= 2 and len(month["days"]) == month["days_uploaded"]
    assert month["days"][0]["date"] == month["first_day"]
    assert "vs_prior" in month["compare"]["open"] and "vs_start" in month["compare"]["open"]
    assert len(lead["top_customers"]) == 5
    assert lead["has_region"] and lead["regions"]
    assert all("open_vs_start" in r and "collected_mtd" in r for r in lead["credit_analysts"])
    assert lead["overall"]["collected_mtd"] >= lead["overall"]["collected"] > 0
    # the three exports carry the same pack
    html = client.get(f"/api/workspaces/{wid}/export.html").text
    assert "Month trend" in html and "By region" in html and "Top 5 customers" in html
    book = client.get(f"/api/workspaces/{wid}/export.xlsx")
    assert book.status_code == 200 and len(book.content) > 1000


def test_breakdown_endpoint_changes_vs_last_day_month_start_and_any_day(demo_ws, client):
    wid = demo_ws["id"]
    base = f"/api/workspaces/{wid}/breakdown"
    b = client.get(f"{base}?dimension=credit_analyst").json()
    periods = b["periods"]
    assert b["as_of"] == periods[-1] and b["prior"] == periods[-2]
    assert b["compare"] is None and b["rows"]
    total = sum(r["open"] for r in b["rows"])
    prior = client.get(f"{base}?dimension=credit_analyst&as_of={b['prior']}").json()
    # the change vs last day adds up to the book's move between the two days
    assert abs(sum(r["open_vs_prior"] for r in b["rows"]) - (total - sum(r["open"] for r in prior["rows"]))) < 0.02 * max(1, total)
    for r in b["rows"]:
        assert r["open_vs_compare"] is None
        assert "collected_mtd" in r and "pastdue_collected_pct_mtd" in r and "deductions_resolved_pct_mtd" in r
    # any earlier day can be the comparison
    pick = periods[0]
    c = client.get(f"{base}?dimension=region&compare={pick}").json()
    assert c["compare"] == pick and c["dimension"] == "region"
    then = {r["name"]: r for r in client.get(f"{base}?dimension=region&as_of={pick}").json()["rows"]}
    for r in c["rows"]:
        expect = r["open"] - (then[r["name"]]["open"] if r["name"] in then else 0.0)
        assert abs(r["open_vs_compare"] - expect) < 0.01
    # a bad compare day is ignored, a bad dimension falls back
    assert client.get(f"{base}?compare=1999-01-01").json()["compare"] is None
    assert client.get(f"{base}?dimension=nope").json()["dimension"] == "credit_analyst"


def test_exports_rank_analysts_the_contest_way(demo_ws, client):
    import io

    import openpyxl
    wid = demo_ws["id"]
    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/api/workspaces/{wid}/export.xlsx").content))
    ws = wb["By dispute analyst"]
    head = [c.value for c in ws[4]]
    assert "% of deductions resolved (MTD)" in head and not any("Collected" in str(h) for h in head)
    col = head.index("% of deductions resolved (MTD)")
    rates = [row[col].value for row in ws.iter_rows(min_row=5) if row[col].value is not None]
    assert rates and rates == sorted(rates, reverse=True)
    ws = wb["By credit analyst"]
    head = [c.value for c in ws[4]]
    col = head.index("% of portfolio collected from past due (MTD)")
    rates = [row[col].value for row in ws.iter_rows(min_row=5) if row[col].value is not None]
    assert rates and rates == sorted(rates, reverse=True)


def test_leader_collections_disputes_and_ptp_by_bucket_add_up(demo_ws, client):
    wid = demo_ws["id"]
    L = client.get(f"/api/workspaces/{wid}/leaders").json()
    ov = L["overall"]
    # promise to pay: the bucket split covers every promise, and current + past due = total
    p = L["ptp"]
    assert p["total"] > 0 and abs(sum(b["amount"] for b in p["by_bucket"]) - p["total"]) < 0.01
    assert abs(p["current"] + p["past_due"] - p["total"]) < 0.01
    assert abs(sum(a["amount"] for a in p["by_analyst"]) - p["total"]) < 0.01
    assert abs(p["total"] - ov["ptp"]) < 0.01
    assert all(b["when"] for b in p["by_bucket"])
    assert any(b["is_current"] for b in p["by_bucket"]) and any(not b["is_current"] for b in p["by_bucket"])
    # collections: every breakdown and the bucket split tie to the month-to-date total
    co = L["collections"]
    mtd = co["kpis"]["collected_mtd"]
    assert mtd == ov["collected_mtd"] > 0
    assert abs(sum(b["amount"] for b in co["by_bucket"]) - mtd) < 0.5
    keys = {d["key"] for d in co["dims"]}
    assert {"region", "plant", "credit_analyst"} <= keys
    for d in co["dims"]:
        assert abs(sum(r["collected_mtd"] for r in d["rows"]) - mtd) < 0.5, d["key"]
        vals = [r["collected_mtd"] for r in d["rows"]]
        assert vals == sorted(vals, reverse=True)
    assert co["days"][-1]["collected_mtd"] == pytest.approx(mtd)
    # disputes: deduction figures only, analysts ranked by % resolved, reasons tie to the totals
    di = L["disputes"]
    k = di["kpis"]
    assert k["resolved_mtd"] == pytest.approx(ov["deductions_resolved_mtd"])
    assert k["deductions"] == pytest.approx(ov["deductions"])
    assert k["new_mtd"] == pytest.approx(max(0.0, k["deductions"] - k["opening"] + k["resolved_mtd"]))
    assert sum(r["deductions_resolved_mtd"] for r in di["reasons"]) == pytest.approx(k["resolved_mtd"], abs=0.5)
    assert sum(r["deductions"] for r in di["reasons"]) == pytest.approx(k["deductions"], abs=0.5)
    rates = [a["deductions_resolved_pct_mtd"] for a in di["analysts"]]
    assert rates == sorted(rates, reverse=True)
    # the summary narrative mentions the promises, and the overview payload carries the same split
    assert any("promised to pay" in b["text"] for b in L["insights"]["narrative"]["bullets"])
    rep = client.get(f"/api/workspaces/{wid}/report").json()
    assert rep["ptp"]["total"] == pytest.approx(p["total"])
    # exports carry all three
    html = client.get(f"/api/workspaces/{wid}/export.html").text
    for t in ("Collections — month to date", "Disputes — deductions", "when it should be collected",
              "Promised · not yet due"):
        assert t in html
    import io

    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/api/workspaces/{wid}/export.xlsx").content))
    for name in ("Collections by bucket", "Collected by Region", "Disputes by reason", "PTP by bucket",
                 "PTP by analyst & bucket"):
        assert name in wb.sheetnames
    es = wb["Executive summary"]
    labels = {es.cell(r, 1).value: es.cell(r, 2).value for r in range(1, 40)}
    assert labels.get("Promised to pay") == pytest.approx(p["total"])


def test_cached_views_never_serve_stale_numbers(demo_ws, client):
    """Every input a report depends on must invalidate the cached view."""
    wid = demo_ws["id"]
    base = f"/api/workspaces/{wid}"

    def team():
        return client.get(f"{base}/report?dimension=credit_analyst").json()["team"]

    first = team()
    assert team() == first                                    # a repeat is served from cache, same numbers
    periods = [p["period"] for p in client.get(f"{base}/periods").json()]

    # 1. delete the latest day -> the report moves to the day before
    assert client.delete(f"{base}/periods/{periods[-1]}").status_code == 204
    after_delete = client.get(f"{base}/report?dimension=credit_analyst").json()
    assert after_delete["as_of"] == periods[-2] and after_delete["team"]["open"] != first["open"]

    # 2. upload it again -> back to the original figures
    snaps = generate_ar()
    d, df = snaps[-1]
    r = client.post(f"{base}/upload", files={"file": (f"Global_AR_Report_{d}.csv", _csv(df), "text/csv")})
    assert r.status_code == 200
    assert team()["open"] == first["open"]

    # 3. baseline (workspace settings) change -> the target changes
    before = team()["target"]
    ws = client.get(f"{base}").json()
    client.patch(base, json={"settings": {"baseline": {**(ws["settings"].get("baseline") or {}),
                                                         "basis": "open", "pct": 0.37}}})
    assert team()["target"] != before

    # 4. analyst map replaced -> the grouping changes
    rows_before = {r["name"] for r in client.get(f"{base}/report?dimension=credit_analyst").json()["rows"]}
    amap = generate_analyst_map()
    amap["Credit Analyst"] = "Solo Analyst"
    r = client.post(f"{base}/analysts/upload", files={"file": ("map.csv", _csv(amap), "text/csv")})
    assert r.status_code == 200, r.text
    rows_after = {r["name"] for r in client.get(f"{base}/report?dimension=credit_analyst").json()["rows"]}
    assert rows_after != rows_before and "Solo Analyst" in rows_after


def test_relaunch_reuses_the_on_disk_copies_with_identical_numbers(tmp_path):
    from fastapi.testclient import TestClient

    from closeloop.api import create_app
    db = str(tmp_path / "relaunch.db")
    with TestClient(create_app(db)) as c1:
        wid = c1.post("/api/demo").json()["id"]
        first = c1.get(f"/api/workspaces/{wid}/leaders").json()
    cache_dir = tmp_path / "relaunch.db.cache"
    assert cache_dir.is_dir() and any(cache_dir.glob("*.pkl"))   # parsed copies written next to the db
    with TestClient(create_app(db)) as c2:                         # a fresh process-level app
        again = c2.get(f"/api/workspaces/{wid}/leaders").json()
    assert again["overall"] == first["overall"] and again["month"] == first["month"]


def test_cfo_endpoint_groups_customers_promises_and_filters(demo_ws, client):
    wid = demo_ws["id"]
    base = f"/api/workspaces/{wid}/cfo"
    d = client.get(base).json()
    assert d["group"] == "plant" and d["groups"] and d["customers"] and d["has_ptp"]
    book = client.get(f"/api/workspaces/{wid}/report").json()["team"]
    assert abs(d["total"]["open"] - book["open"]) < 0.01 * max(1, abs(book["open"]))
    assert abs(sum(g["open"] for g in d["groups"]) - d["total"]["open"]) < 0.01
    for g in d["groups"]:
        assert abs(sum(c["open"] for c in g["customers"]) - g["open"]) < 0.02 * max(1, abs(g["open"])) or g["customer_count"] > len(g["customers"])
        assert set(g) >= {"reasons", "ptp_by_bucket", "promise_kept_pct", "collected_on_promise_mtd"}
    assert len(d["trend"]["customers"]) <= 12 and len(d["trend"]["dates"]) >= 2
    r = client.get(f"{base}?group=region").json()
    assert r["group"] == "region"
    first = d["groups"][0]["name"]
    flt = json.dumps([{"column": "plant", "op": "in", "value": [first]}])
    f = client.get(base, params={"filters": flt}).json()
    assert [g["name"] for g in f["groups"]] == [first]
    assert client.get(base, params={"filters": "nope"}).status_code == 422


def test_table_export_and_save_to_a_chosen_folder(client, tmp_path):
    import base64

    from openpyxl import load_workbook

    body = {"title": "Top customers", "label": "Customer",
            "columns": [{"key": "open", "label": "Total AR", "kind": "money"}, {"key": "pastdue_pct", "label": "PD %", "kind": "pct"}],
            "rows": [{"name": "Acme", "open": 1234.5, "pastdue_pct": 0.25}, {"name": "Globex", "open": None, "pastdue_pct": None}]}
    r = client.post("/api/table.xlsx", json=body)
    assert r.status_code == 200
    ws = load_workbook(io.BytesIO(r.content)).active
    assert [c.value for c in ws[4]] == ["Customer", "Total AR", "PD %"]
    assert ws["A5"].value == "Acme" and ws["B5"].value == 1234.5 and ws["C5"].number_format == "0.0%"
    # a JSON body is required (a plain form post from another site can't write files)
    assert client.post("/api/files/save", data={"filename": "x.csv", "data_b64": ""}).status_code in (415, 422)

    # "always save to this folder"
    s = client.put("/api/export-settings", json={"mode": "folder", "folder": str(tmp_path)}).json()
    assert s["mode"] == "folder" and s["folder"] == str(tmp_path)
    b64 = base64.b64encode(r.content).decode()
    one = client.post("/api/files/save", json={"filename": "Top customers.xlsx", "data_b64": b64}).json()
    two = client.post("/api/files/save", json={"filename": "Top customers.xlsx", "data_b64": b64}).json()
    assert one["folder"] == str(tmp_path) and (tmp_path / "Top customers.xlsx").read_bytes() == r.content
    assert two["filename"] == "Top customers (1).xlsx"          # never overwrites
    # folders in the name are stripped; only export file types; a missing folder is refused
    sub = client.post("/api/files/save", json={"filename": "../../evil.csv", "data_b64": "YQ=="}).json()
    assert sub["path"] == str(tmp_path / "evil.csv")
    assert client.post("/api/files/save", json={"filename": "run.exe", "data_b64": "YQ=="}).status_code == 422
    assert client.put("/api/export-settings", json={"mode": "folder", "folder": str(tmp_path / "nope")}).status_code == 422
    assert client.put("/api/export-settings", json={"mode": "ask"}).json()["mode"] == "ask"


def test_summary_customers_carry_past_due_by_bucket(demo_ws, client):
    d = client.get(f"/api/workspaces/{demo_ws['id']}/cfo").json()
    late = [c for c in d["customers"] if c["past_due"] > 1]
    assert late
    for c in late[:10]:
        assert abs(sum(c["past_due_by_bucket"].values()) - c["past_due"]) < 0.01 * max(1, c["past_due"])
    lead = client.get(f"/api/workspaces/{demo_ws['id']}/leaders").json()
    assert len(lead["customers_ranked"]) >= len(lead["top_customers"])


def test_excel_report_has_top_n_sheets_for_customers_and_plant_disputes(demo_ws, client):
    from openpyxl import load_workbook

    r = client.get(f"/api/workspaces/{demo_ws['id']}/export.xlsx")
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    for name in ("Customers by past due", "Plant disputes by reason", "Plant x reason list"):
        assert name in wb.sheetnames
    cs = wb["Customers by past due"]
    assert cs["B3"].value == "Show top →" and cs["C3"].value == 10
    head = [c.value for c in cs[5]]
    assert head[:5] == ["#", "Customer", "Customer no", "Credit analyst", "Past due (USD)"] and head[-1] == "In top N"
    past = [cs.cell(r, 5).value for r in range(6, cs.max_row + 1)]
    assert past == sorted(past, reverse=True) and len(past) > 10
    assert cs.cell(6, len(head)).value == '=IF(A6<=$C$3,"Yes","No")'
    assert cs.row_dimensions[16].hidden and not cs.row_dimensions[15].hidden   # rank 11 starts hidden
    ps = wb["Plant disputes by reason"]
    ph = [c.value for c in ps[5]]
    assert ph[1] == "Plant" and "Damaged goods" in ph and ph[-1] == "In top N"
    n_reasons = len(ph) - 7          # #, plant, disputes open … open disputes, resolved, % resolved, in top N
    total_by_reason = sum(ps.cell(r, c).value or 0 for r in range(6, ps.max_row + 1) for c in range(4, 4 + n_reasons))
    total_open = sum(ps.cell(r, 3).value or 0 for r in range(6, ps.max_row + 1))
    assert abs(total_by_reason - total_open) < 1
