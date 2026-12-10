import math

import pandas as pd
import pytest

from closeloop.engine import (
    _pct_change,
    build_report,
    detect_sign_convention,
    fiscal_year_start,
    metrics_from,
    nice_round,
    prepare,
    shift_period,
)

from .conftest import tb


def test_helpers():
    assert shift_period("2026-01", -1) == "2025-12"
    assert shift_period("2025-12", 13) == "2027-01"
    assert fiscal_year_start("2026-03", 4) == "2025-04"
    assert fiscal_year_start("2026-05", 4) == "2026-04"
    assert nice_round(3161) == 3000
    assert nice_round(0) == 0
    assert _pct_change(-5, 10) is None  # n/m across zero
    assert _pct_change(12, 10) == pytest.approx(0.2)
    assert _pct_change(1, 0) is None


def test_demo_report_structure(demo_lines):
    r = build_report(demo_lines)
    assert r["period"] == "2026-11"
    assert r["comparatives"]["prior"] == "2026-10"
    assert r["comparatives"]["yoy"] == "2025-11"
    assert r["meta"]["sign_convention"] == "tb"
    m = r["metrics"]["current"]
    assert m["gross_profit"] == pytest.approx(m["revenue"] - m["cogs"])
    assert m["ebitda"] == pytest.approx(m["gross_profit"] - m["opex"])
    assert m["net_income"] == pytest.approx(m["ebit"] + m["other_income"] - m["interest"] - m["other_expense"] - m["tax"])
    # balance sheet ties out: TB balances, so assets - liabilities - equity == current-period net income
    assert m["total_assets"] - m["total_liabilities"] - m["equity"] == pytest.approx(m["net_income"], abs=1)
    assert [k["key"] for k in r["kpis"]][:3] == ["revenue", "gross_margin", "ebitda"]
    assert len(r["trend"]["periods"]) == 12


def test_demo_planted_issues_are_found(demo_lines):
    r = build_report(demo_lines)
    flux_codes = {a["code"] for a in r["flux"]["items"]}
    assert {"6400", "6110", "5000"} <= flux_codes
    anomalies = {a["code"]: a["anomaly"]["type"] for a in r["anomalies"]}
    assert anomalies["6400"] == "outlier"
    assert anomalies["6410"] == "dropped"
    assert any(c["key"] == "missing_accounts" and c["status"] == "warn" for c in r["checks"])
    tb_check = next(c for c in r["checks"] if c["key"] == "tb_balance")
    assert tb_check["status"] == "pass"


def test_bridge_reconciles(demo_lines):
    r = build_report(demo_lines)
    steps = r["bridge"]
    assert steps[0]["kind"] == "start" and steps[-1]["kind"] == "end"
    assert steps[0]["value"] + sum(s["value"] for s in steps[1:-1]) == pytest.approx(steps[-1]["value"], abs=0.01)


def test_ytd_sums_flows(demo_lines):
    r = build_report(demo_lines, "2026-03")
    assert r["comparatives"]["ytd_periods"] == ["2026-01", "2026-02", "2026-03"]
    per_month = [build_report(demo_lines, p)["metrics"]["current"]["revenue"] for p in ["2026-01", "2026-02", "2026-03"]]
    assert r["metrics"]["ytd"]["revenue"] == pytest.approx(sum(per_month))


def test_fiscal_year_setting(demo_lines):
    r = build_report(demo_lines, "2026-03", settings={"fiscal_year_start": 4})
    assert r["comparatives"]["ytd_periods"][0] == "2025-11"  # earliest available in FY starting Apr-2025


def test_report_is_json_safe(demo_lines):
    import json

    r = build_report(demo_lines)
    s = json.dumps(r, allow_nan=False)
    assert "NaN" not in s


def test_first_period_has_no_comparatives(demo_lines):
    r = build_report(demo_lines, "2025-11")
    assert r["comparatives"]["prior"] is None
    assert r["bridge"] == []
    assert r["kpis"][0]["delta"] is None
    assert r["forecast"]["lines"] == []


def test_unknown_period(demo_lines):
    with pytest.raises(ValueError, match="No data"):
        build_report(demo_lines, "1999-01")
    with pytest.raises(ValueError):
        prepare(pd.DataFrame())


def test_natural_sign_pl_only():
    rows1 = [("4000", "Sales", 1000), ("5000", "COGS", 400), ("6000", "Salaries", 300)]
    rows2 = [("4000", "Sales", 1100), ("5000", "COGS", 420), ("6000", "Salaries", 310)]
    lines = pd.concat([tb("2026-01", rows1), tb("2026-02", rows2)])
    r = build_report(lines)
    assert r["meta"]["sign_convention"] == "natural"
    assert r["metrics"]["current"]["revenue"] == 1100
    assert r["metrics"]["current"]["ebitda"] == 370
    assert r["balance_sheet"] == []
    assert next(c for c in r["checks"] if c["key"] == "tb_balance")["status"] == "info"
    assert r["metrics"]["current"]["cash"] is None


def test_detect_sign_convention_zero_revenue():
    df = pd.DataFrame({"category": ["opex", "cash"], "amount": [100.0, -100.0]})
    assert detect_sign_convention(df) == "tb"


def test_ytd_basis_conversion():
    rows1 = [("4000", "Sales", -100), ("1000", "Cash", 100)]
    rows2 = [("4000", "Sales", -250), ("1000", "Cash", 250)]
    lines = pd.concat([tb("2026-01", rows1), tb("2026-02", rows2)])
    r = build_report(lines, settings={"pl_basis": "ytd"})
    assert r["metrics"]["current"]["revenue"] == 150
    assert r["metrics"]["current"]["cash"] == 250  # balance sheet untouched
    assert any("year-to-date" in w for w in r["warnings"])


def test_unbalanced_tb_and_unmapped_fail():
    rows = [("4000", "Sales", -100), ("1000", "Cash", 90), ("ZZZ", "Mystery", 5000)]
    r = build_report(tb("2026-01", rows), settings={"materiality_abs": 10})
    st = {c["key"]: c["status"] for c in r["checks"]}
    assert st["tb_balance"] == "fail"
    assert st["mapping"] == "fail"
    assert any("attention" in b["text"] for b in r["narrative"]["bullets"])


def test_custom_kpis(demo_lines):
    defs = [{"id": 1, "name": "Payroll %", "formula": "opex_payroll / revenue", "format": "pct"},
            {"id": 2, "name": "Bad", "formula": "nope + 1"},
            {"id": 3, "name": "Legal MoM", "formula": 'acct("6400") - prior(acct("6400"))', "format": "money"}]
    r = build_report(demo_lines, custom_kpis=defs)
    k = {x["id"]: x for x in r["custom_kpis"]}
    assert 0 < k[1]["value"] < 1 and k[1]["prior"] is not None
    assert k[2]["error"] and k[2]["value"] is None
    legal = [a for a in r["accounts"] if a["code"] == "6400"][0]
    assert k[3]["value"] == pytest.approx(legal["current"] - legal["prior"])


def test_notes_and_checklist_drive_score(demo_lines):
    base = build_report(demo_lines)
    notes = {a["code"]: {"text": "explained"} for a in base["accounts"]}
    state = {k: True for k in ["bank_rec", "ar_review", "ap_cutoff", "payroll", "prepaids", "fixed_assets",
                               "revenue_rec", "mgmt_review"]}
    full = build_report(demo_lines, notes=notes, checklist_state=state)
    assert full["flux"]["explained"] == full["flux"]["total"]
    assert full["score"]["value"] > base["score"]["value"]
    assert full["score"]["value"] >= 90
    assert full["score"]["grade"] == "Ready to publish"
    assert all(c["done"] for c in full["checklist"])


def test_materiality_override(demo_lines):
    r = build_report(demo_lines, settings={"materiality_abs": 1_000_000})
    assert r["flux"]["total"] == 0
    assert r["flux"]["auto_threshold"] is False


def test_departments_and_forecast(demo_lines):
    r = build_report(demo_lines)
    names = {d["department"] for d in r["departments"]}
    assert {"Engineering", "G&A"} <= names
    fc = r["forecast"]
    assert fc["period"] == "2026-12"
    assert {line["key"] for line in fc["lines"]} >= {"revenue", "opex"}
    assert fc["cash"]["runway_months"] and fc["cash"]["runway_months"] > 0


def test_metrics_empty_budget():
    df = pd.DataFrame({"category": ["revenue"], "subcategory": [None], "statement": ["PL"],
                       "value": [1.0], "budget_value": [math.nan]})
    assert metrics_from(df, "budget_value")["revenue"] is None
