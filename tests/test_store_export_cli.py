import pytest
from openpyxl import load_workbook

from closeloop.cli import main
from closeloop.engine import build_report
from closeloop.export import to_excel, to_html
from closeloop.narrative import bps, money, pct
from closeloop.store import NotFound, Store


def test_store_basics(demo_lines):
    s = Store()
    ws = s.create_workspace("Co", {"currency": "EUR"})
    assert ws["settings"]["currency"] == "EUR"
    with pytest.raises(ValueError):
        s.create_workspace("  ")
    with pytest.raises(NotFound):
        s.get_workspace("missing")
    s.save_lines(ws["id"], demo_lines, "f.csv", ["w1"], {"amount": "Amount"})
    assert s.get_workspace(ws["id"])["n_periods"] == 13
    assert s.get_workspace(ws["id"])["column_map"] == {"amount": "Amount"}
    assert s.period_warnings(ws["id"], "2026-11") == ["w1"]
    assert s.period_warnings(ws["id"], "1999-01") == []
    lines = s.get_lines(ws["id"])
    assert len(lines) == len(demo_lines)
    assert abs(lines["amount"].sum() - demo_lines["amount"].sum()) < 0.01
    with pytest.raises(NotFound):
        s.delete_period(ws["id"], "1999-01")
    with pytest.raises(NotFound):
        s.delete_kpi(ws["id"], 42)
    s.delete_workspace(ws["id"])
    assert s.list_workspaces() == []
    s.close()


def test_formatters():
    assert money(1234567) == "$1.23M"
    assert money(-45200) == "-$45.2K"
    assert money(999) == "$999"
    assert money(5, "CHF") == "5 CHF"
    assert money(None) == "n/a"
    assert money(2_500_000_000, "EUR") == "€2.50B"
    assert pct(0.1234) == "+12.3%" and pct(None) == "n/a"
    assert bps(-0.0407) == "-407 bps" and bps(None) == "n/a"


def test_excel_and_html(demo_lines):
    r = build_report(demo_lines, custom_kpis=[{"id": 1, "name": "GM", "formula": "gross_margin", "format": "pct"}])
    import io

    wb = load_workbook(io.BytesIO(to_excel(r)))
    pl = wb["P&L"]
    labels = [c.value for c in pl["A"] if c.value]
    assert "Net income" in labels and "EBITDA" in labels
    flux = wb["Flux analysis"]
    assert flux.max_row >= 5 + r["flux"]["total"] - 1
    html = to_html(r)
    assert "Income statement" in html and r["workspace"]["currency"] in html


def test_cli(tmp_path, capsys):
    assert main(["demo", "--out", str(tmp_path)]) == 0
    names = sorted(p.name for p in tmp_path.iterdir())
    assert {"AR_open_items_2026-11.csv", "AP_open_items_2026-11.csv", "Management_Accounts_Oct-26.xlsx"} <= set(names)
    files = [str(tmp_path / "history_with_budget.csv"), str(tmp_path / "TB_2026-11.xlsx")]
    xlsx, html = tmp_path / "pack.xlsx", tmp_path / "pack.html"
    assert main(["report", *files, "--company", "Halcyon", "--materiality", "5000",
                 "--xlsx", str(xlsx), "--html", str(html)]) == 0
    out = capsys.readouterr().out
    assert "Close confidence" in out and "November 2026" in out
    assert xlsx.stat().st_size > 5000 and html.read_text().startswith("<!DOCTYPE html>")
    assert main(["report", str(tmp_path / "missing.csv")]) == 2
    assert main(["report", *files, "--period", "1999-01"]) == 2
