"""Store, CLI and narrative-helper tests."""

from __future__ import annotations

from closeloop.cli import main
from closeloop.narrative import money, pct
from closeloop.store import NotFound, Store


def test_store_workspace_snapshot_and_analyst_map():
    s = Store(":memory:")
    ws = s.create_workspace("Acme AR")
    wid = ws["id"]
    assert ws["kind"] == "ar"
    s.save_snapshot(wid, "2026-12-10", "d1.csv", b"a,b\n1,2\n", {"as_of": "2026-12-10"}, 1, [])
    s.save_snapshot(wid, "2026-12-11", "d2.csv", b"a,b\n3,4\n", {"as_of": "2026-12-11"}, 1, [])
    assert [d["period"] for d in s.get_all_snapshots(wid)] == ["2026-12-10", "2026-12-11"]
    assert s.get_workspace(wid)["n_periods"] == 2
    s.set_column_map(wid, {"amount": "b"})
    assert s.get_workspace(wid)["column_map"]["amount"] == "b"
    s.save_analyst_map(wid, {"100": {"customer_no": "100", "credit_analyst": "A"}}, "m.csv")
    assert s.get_analyst_map(wid)["rows"] == 1
    s.delete_period(wid, "2026-12-10")
    assert s.get_workspace(wid)["n_periods"] == 1
    s.close()


def test_store_missing_workspace():
    s = Store(":memory:")
    try:
        s.get_workspace("nope")
        raise AssertionError("expected NotFound")
    except NotFound:
        pass
    s.close()


def test_cli_demo_writes_samples(tmp_path, capsys):
    rc = main(["demo", "--out", str(tmp_path)])
    assert rc == 0
    files = sorted(p.name for p in tmp_path.iterdir())
    assert any(f.startswith("Global_AR_Report_") for f in files)
    assert "Analyst_Mapping.csv" in files


def test_money_and_pct_helpers():
    assert money(1234567, "USD").startswith("$")
    assert "%" in pct(0.1234)
