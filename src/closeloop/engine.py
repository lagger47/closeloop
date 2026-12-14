"""The report engine: ledger lines in, a complete month-end pack out.

Pipeline::

    lines --classify--> categorized --sign/basis--> reporting values
          --> metrics per period --> P&L, balance sheet, KPIs, flux,
              anomalies, EBITDA bridge, trend, forecast, checks,
              narrative, close-confidence score

Everything returned is plain JSON-serializable data so the API, the Excel
exporter and the HTML exporter all render from one source of truth.
"""

from __future__ import annotations

import math
from calendar import month_name
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from . import checks as checks_mod
from . import narrative as narrative_mod
from .formulas import Context, Contexts, FormulaError, evaluate
from .mapping import CATEGORIES, OPEX_SUBCATEGORIES, build_mapping

DEFAULT_SETTINGS: dict = {
    "company_name": "",
    "currency": "USD",
    "sign_convention": "auto",  # auto | tb (debit +, credit -) | natural (revenue & expenses both +)
    "pl_basis": "monthly",  # monthly activity | ytd cumulative balances
    "fiscal_year_start": 1,
    "materiality_abs": None,  # None -> automatic (0.5% of monthly revenue)
    "materiality_pct": 0.10,
    "anomaly_z": 3.5,
}

DEFAULT_CHECKLIST: list[tuple[str, str, bool]] = [
    ("bank_rec", "Reconcile bank & credit card accounts", False),
    ("ar_review", "Review AR aging & bad-debt reserve", False),
    ("ap_cutoff", "AP cut-off & expense accruals booked", False),
    ("payroll", "Payroll, bonus & benefits accrued", False),
    ("prepaids", "Prepaid & deferred revenue schedules rolled forward", False),
    ("fixed_assets", "Depreciation run & fixed-asset register tied out", False),
    ("revenue_rec", "Revenue recognition reviewed", False),
    ("tb_review", "Trial balance balanced & data checks clear", True),
    ("flux_review", "All material variances explained", True),
    ("mgmt_review", "Pack reviewed by Controller / CFO", False),
]

# metric key -> (label, format, polarity: +1 higher is better, -1 lower is better)
METRIC_INFO: dict[str, tuple[str, str, int]] = {
    "revenue": ("Revenue", "money", 1),
    "cogs": ("Cost of revenue", "money", -1),
    "gross_profit": ("Gross profit", "money", 1),
    "gross_margin": ("Gross margin", "pct", 1),
    "opex": ("Operating expenses", "money", -1),
    "ebitda": ("EBITDA", "money", 1),
    "ebitda_margin": ("EBITDA margin", "pct", 1),
    "depreciation": ("Depreciation & amortization", "money", -1),
    "ebit": ("Operating income (EBIT)", "money", 1),
    "other_income": ("Other income", "money", 1),
    "interest": ("Interest expense", "money", -1),
    "other_expense": ("Other expense", "money", -1),
    "pretax_income": ("Pre-tax income", "money", 1),
    "tax": ("Income tax", "money", -1),
    "net_income": ("Net income", "money", 1),
    "net_margin": ("Net margin", "pct", 1),
    "opex_ratio": ("OpEx as % of revenue", "pct", -1),
    "cash": ("Cash", "money", 1),
    "receivables": ("Accounts receivable", "money", 0),
    "payables": ("Accounts payable", "money", 0),
    "current_assets": ("Current assets", "money", 1),
    "current_liabilities": ("Current liabilities", "money", -1),
    "working_capital": ("Working capital", "money", 1),
    "current_ratio": ("Current ratio", "ratio", 1),
    "total_assets": ("Total assets", "money", 1),
    "total_liabilities": ("Total liabilities", "money", -1),
    "equity": ("Equity", "money", 1),
}
for _sub, _label in OPEX_SUBCATEGORIES.items():
    METRIC_INFO[f"opex_{_sub}"] = (_label, "money", -1)

SHORT_LABELS = {"payroll": "People", "marketing": "S&M", "software": "Software", "facilities": "Facilities",
                "professional": "Prof. fees", "travel": "T&E", "rnd": "R&D", "general": "G&A"}

HEADLINE_KPIS = ["revenue", "gross_margin", "ebitda", "net_income", "opex", "cash"]


# --------------------------------------------------------------------------- utils


def _f(x) -> float | None:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


def _div(a, b) -> float | None:
    a, b = _f(a), _f(b)
    if a is None or b is None or b == 0:
        return None
    return a / b


def _sub(a, b) -> float | None:
    a, b = _f(a), _f(b)
    return None if a is None or b is None else a - b


def _pct_change(cur, base) -> float | None:
    cur, base = _f(cur), _f(base)
    if cur is None or base is None or base == 0:
        return None
    if cur != 0 and (cur > 0) != (base > 0):
        return None  # "n/m" - a % change across zero is not meaningful
    return (cur - base) / abs(base)


def period_label(p: str) -> str:
    parts = p.split("-")
    if len(parts) == 3:  # a daily snapshot date, YYYY-MM-DD
        try:
            return date.fromisoformat(p).strftime("%d %b %Y")
        except ValueError:
            return p
    y, m = parts
    return f"{month_name[int(m)]} {y}"


def shift_period(p: str, months: int) -> str:
    y, m = map(int, p.split("-"))
    idx = y * 12 + (m - 1) + months
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def fiscal_year_start(p: str, fy_start: int) -> str:
    y, m = map(int, p.split("-"))
    return f"{y if m >= fy_start else y - 1:04d}-{fy_start:02d}"


def nice_round(x: float) -> float:
    if x <= 0:
        return 0.0
    mag = 10 ** math.floor(math.log10(x))
    return round(x / mag * 2) / 2 * mag  # 2 significant-ish figures (1, 1.5, 2, 2.5 ...)


# --------------------------------------------------------------------------- preparation


@dataclass
class Prepared:
    df: pd.DataFrame  # lines + category/subcategory/statement/value/budget_value
    mapping: dict
    periods: list[str]
    sign_convention: str
    has_budget: bool
    has_bs: bool
    has_departments: bool
    settings: dict
    warnings: list[str] = field(default_factory=list)


def detect_sign_convention(df: pd.DataFrame) -> str:
    """'tb' when revenue carries credit (negative) balances, else 'natural'."""
    rev = df.loc[df["category"] == "revenue", "amount"].sum()
    if rev < 0:
        return "tb"
    if rev > 0:
        return "natural"
    exp = df.loc[df["category"].isin(["cogs", "opex"]), "amount"].sum()
    total = df["amount"].sum()
    return "tb" if abs(total) < 1 and exp > 0 else "natural"


def prepare(lines: pd.DataFrame, settings: dict | None = None, overrides: dict | None = None) -> Prepared:
    st = {**DEFAULT_SETTINGS, **(settings or {})}
    if lines is None or lines.empty:
        raise ValueError("No data uploaded yet.")
    df = lines.copy()
    df["account_code"] = df["account_code"].astype(str)
    df["department"] = df["department"].fillna("").astype(str)
    latest_names = (
        df.sort_values("period").groupby("account_code")["account_name"].last().to_dict()
    )
    mapping = build_mapping(list(latest_names.items()), overrides)
    df["account_name"] = df["account_code"].map(latest_names)
    df["category"] = df["account_code"].map(lambda c: mapping[c].category)
    df["subcategory"] = df["account_code"].map(lambda c: mapping[c].subcategory)
    df["statement"] = df["category"].map(lambda c: CATEGORIES[c]["statement"])

    conv = st["sign_convention"]
    if conv == "auto":
        conv = detect_sign_convention(df)
    sign = df["category"].map(lambda c: CATEGORIES[c]["sign"]) if conv == "tb" else 1
    df["value"] = df["amount"] * sign
    df["budget_value"] = df["budget"].astype("float64") * sign

    warnings: list[str] = []
    if st["pl_basis"] == "ytd":
        df = _ytd_to_monthly(df, int(st["fiscal_year_start"]))
        warnings.append("P&L balances were provided year-to-date and converted to monthly activity.")

    periods = sorted(df["period"].unique().tolist())
    return Prepared(
        df=df,
        mapping=mapping,
        periods=periods,
        sign_convention=conv,
        has_budget=bool(df["budget_value"].notna().any()),
        has_bs=bool((df["statement"] == "BS").any()),
        has_departments=bool((df["department"] != "").any()),
        settings=st,
        warnings=warnings,
    )


def _ytd_to_monthly(df: pd.DataFrame, fy_start: int) -> pd.DataFrame:
    pl = df["statement"] == "PL"
    out = df.copy()
    key = ["account_code", "department"]
    periods = sorted(df["period"].unique())
    prev_of = {}
    for i, p in enumerate(periods):
        prev = periods[i - 1] if i else None
        same_fy = prev is not None and fiscal_year_start(prev, fy_start) == fiscal_year_start(p, fy_start)
        prev_of[p] = prev if same_fy else None
    pl_df = df[pl].set_index(key + ["period"])
    for col in ("value", "budget_value"):
        def monthly(row, col=col):
            prev = prev_of[row["period"]]
            if prev is None:
                return row[col]
            k = (row["account_code"], row["department"], prev)
            base = pl_df[col].get(k, 0.0)
            base = 0.0 if pd.isna(base) else base
            return row[col] - base
        out.loc[pl, col] = df[pl].apply(monthly, axis=1)
    return out


# --------------------------------------------------------------------------- metrics


def metrics_from(df: pd.DataFrame, col: str = "value", has_bs: bool = True) -> dict[str, float | None]:
    if df.empty or df[col].isna().all():
        return {k: None for k in METRIC_INFO}
    s = df.groupby("category")[col].sum(min_count=1)

    def g(c: str) -> float:
        v = s.get(c, 0.0)
        return 0.0 if v is None or pd.isna(v) else float(v)

    m: dict[str, float | None] = {}
    m["revenue"], m["cogs"] = g("revenue"), g("cogs")
    m["gross_profit"] = m["revenue"] - m["cogs"]
    m["opex"] = g("opex")
    m["ebitda"] = m["gross_profit"] - m["opex"]
    m["depreciation"] = g("depreciation")
    m["ebit"] = m["ebitda"] - m["depreciation"]
    m["other_income"], m["interest"], m["other_expense"] = g("other_income"), g("interest"), g("other_expense")
    m["pretax_income"] = m["ebit"] + m["other_income"] - m["interest"] - m["other_expense"]
    m["tax"] = g("tax")
    m["net_income"] = m["pretax_income"] - m["tax"]
    m["gross_margin"] = _div(m["gross_profit"], m["revenue"])
    m["ebitda_margin"] = _div(m["ebitda"], m["revenue"])
    m["net_margin"] = _div(m["net_income"], m["revenue"])
    m["opex_ratio"] = _div(m["opex"], m["revenue"])
    opex = df[df["category"] == "opex"].groupby("subcategory")[col].sum(min_count=1)
    for sub in OPEX_SUBCATEGORIES:
        v = opex.get(sub)
        m[f"opex_{sub}"] = 0.0 if v is None or pd.isna(v) else float(v)

    bs_present = has_bs and (df["statement"] == "BS").any() and df.loc[df["statement"] == "BS", col].notna().any()
    if bs_present:
        m["cash"], m["receivables"], m["payables"] = g("cash"), g("receivables"), g("payables")
        m["current_assets"] = m["cash"] + m["receivables"] + g("asset_current")
        m["current_liabilities"] = m["payables"] + g("liability_current")
        m["working_capital"] = m["current_assets"] - m["current_liabilities"]
        m["current_ratio"] = _div(m["current_assets"], m["current_liabilities"])
        m["total_assets"] = m["current_assets"] + g("asset_noncurrent")
        m["total_liabilities"] = m["current_liabilities"] + g("liability_noncurrent")
        m["equity"] = g("equity")
    else:
        for k in ("cash", "receivables", "payables", "current_assets", "current_liabilities",
                  "working_capital", "current_ratio", "total_assets", "total_liabilities", "equity"):
            m[k] = None
    return m


def _sum_metrics(ms: list[dict]) -> dict[str, float | None]:
    """YTD: flow metrics sum; ratios recomputed; balance-sheet = last period."""
    if not ms:
        return {k: None for k in METRIC_INFO}
    out: dict[str, float | None] = {}
    flow = [k for k, (_, fmt, _) in METRIC_INFO.items() if fmt == "money"]
    bs = {"cash", "receivables", "payables", "current_assets", "current_liabilities", "working_capital",
          "total_assets", "total_liabilities", "equity"}
    for k in flow:
        if k in bs:
            out[k] = ms[-1].get(k)
        else:
            vals = [m.get(k) for m in ms if m.get(k) is not None]
            out[k] = sum(vals) if vals else None
    out["gross_margin"] = _div(out["gross_profit"], out["revenue"])
    out["ebitda_margin"] = _div(out["ebitda"], out["revenue"])
    out["net_margin"] = _div(out["net_income"], out["revenue"])
    out["opex_ratio"] = _div(out["opex"], out["revenue"])
    out["current_ratio"] = ms[-1].get("current_ratio")
    return out


# --------------------------------------------------------------------------- report


def build_report(
    lines: pd.DataFrame,
    period: str | None = None,
    *,
    settings: dict | None = None,
    overrides: dict | None = None,
    custom_kpis: list[dict] | None = None,
    notes: dict[str, dict] | None = None,
    checklist_state: dict[str, bool] | None = None,
    ingest_warnings: list[str] | None = None,
    workspace_name: str = "",
) -> dict:
    prep = prepare(lines, settings, overrides)
    st = prep.settings
    df = prep.df
    periods = prep.periods
    if period is None:
        period = periods[-1]
    if period not in periods:
        raise ValueError(f"No data for period {period}. Available: {', '.join(periods)}")
    idx = periods.index(period)
    prior_p = periods[idx - 1] if idx > 0 else None
    yoy_p = shift_period(period, -12) if shift_period(period, -12) in periods else None
    fy0 = fiscal_year_start(period, int(st["fiscal_year_start"]))
    ytd_ps = [p for p in periods if fy0 <= p <= period]
    trend_ps = periods[max(0, idx - 11): idx + 1]

    by_p = {p: df[df["period"] == p] for p in periods}
    metrics = {p: metrics_from(by_p[p], "value", prep.has_bs) for p in periods}
    cur = metrics[period]
    pri = metrics[prior_p] if prior_p else None
    yoy = metrics[yoy_p] if yoy_p else None
    cur_df = by_p[period]
    has_budget_now = bool(cur_df["budget_value"].notna().any())
    bud = metrics_from(cur_df, "budget_value", has_bs=False) if has_budget_now else None
    ytd = _sum_metrics([metrics[p] for p in ytd_ps])
    ytd_bud_list = [metrics_from(by_p[p], "budget_value", False) for p in ytd_ps
                    if by_p[p]["budget_value"].notna().any()]
    ytd_bud = _sum_metrics(ytd_bud_list) if ytd_bud_list and len(ytd_bud_list) == len(ytd_ps) else None

    # materiality
    mat_abs = _f(st.get("materiality_abs"))
    auto_mat = mat_abs is None
    if auto_mat:
        base = abs(cur.get("revenue") or 0) or abs(cur.get("opex") or 0)
        mat_abs = max(1000.0, nice_round(0.005 * base)) if base else 1000.0
    mat_pct = float(st.get("materiality_pct") or 0.10)
    notes = notes or {}

    accounts = _account_rows(df, period, prior_p, yoy_p, trend_ps, mat_abs, mat_pct, float(st["anomaly_z"]), notes)
    flux_items = [a for a in accounts if a["flux"]]
    flux_items.sort(key=lambda a: abs(a.get("var") or 0) + abs(a.get("bud_var") or 0) * 0.5, reverse=True)
    anomalies = [a for a in accounts if a["anomaly"]]
    anomalies.sort(key=lambda a: abs(a["anomaly"]["score"] or 99), reverse=True)

    report: dict = {
        "workspace": {"name": workspace_name, "company_name": st.get("company_name") or workspace_name,
                      "currency": st["currency"]},
        "period": period,
        "period_label": period_label(period),
        "periods": periods,
        "comparatives": {
            "prior": prior_p, "prior_label": period_label(prior_p) if prior_p else None,
            "yoy": yoy_p, "ytd_periods": ytd_ps, "ytd_label": f"YTD {period_label(period)}",
            "has_budget": has_budget_now,
        },
        "meta": {
            "sign_convention": prep.sign_convention, "pl_basis": st["pl_basis"],
            "has_balance_sheet": prep.has_bs, "has_departments": prep.has_departments,
            "account_count": len(prep.mapping), "row_count": int(len(cur_df)),
        },
        "metrics": {"current": cur, "prior": pri, "budget": bud, "yoy": yoy, "ytd": ytd, "ytd_budget": ytd_bud},
        "kpis": _kpis(cur, pri, bud, yoy, metrics, trend_ps),
        "pnl": _pnl_rows(cur, pri, bud, ytd, ytd_bud, yoy, df, period),
        "balance_sheet": _bs_rows(cur, pri) if prep.has_bs else [],
        "accounts": accounts,
        "flux": {
            "threshold_abs": mat_abs, "threshold_pct": mat_pct, "auto_threshold": auto_mat,
            "items": flux_items,
            "explained": sum(1 for a in flux_items if a["note"].get("text")),
            "total": len(flux_items),
        },
        "anomalies": anomalies,
        "bridge": _bridge(cur, pri) if pri else [],
        "trend": {
            "periods": trend_ps,
            "labels": [period_label(p)[:3] + " " + p[2:4] for p in trend_ps],
            "series": {k: [metrics[p].get(k) for p in trend_ps]
                       for k in ("revenue", "gross_profit", "opex", "ebitda", "net_income", "cash")},
        },
        "opex_breakdown": _opex_breakdown(cur, pri, bud),
        "departments": _departments(df, period, prior_p) if prep.has_departments else [],
        "forecast": _forecast(metrics, periods[: idx + 1], period),
        "custom_kpis": _custom_kpis(custom_kpis or [], cur, pri, bud, yoy, ytd, df, period, prior_p, yoy_p),
        "warnings": prep.warnings + list(ingest_warnings or []),
    }
    report["checks"] = checks_mod.run_checks(prep, period, prior_p, report, ingest_warnings or [])
    report["checklist"] = _checklist(report, checklist_state or {})
    report["score"] = _score(report)
    report["narrative"] = narrative_mod.generate(report)
    return _clean(report)


def _clean(obj):
    """Make the report strictly JSON-safe: NaN/inf -> None, numpy scalars -> Python."""
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, bool) or obj is None or isinstance(obj, str):
        return obj
    if isinstance(obj, (int, float)) or hasattr(obj, "item"):
        try:
            v = obj.item() if hasattr(obj, "item") else obj
        except (ValueError, AttributeError):
            return obj
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            return None
        return v
    try:
        if pd.isna(obj):
            return None
    except (TypeError, ValueError):
        pass
    return obj


# --------------------------------------------------------------------------- sections


def _kpis(cur, pri, bud, yoy, metrics, trend_ps) -> list[dict]:
    out = []
    for k in HEADLINE_KPIS:
        if cur.get(k) is None:
            continue
        label, fmt, pol = METRIC_INFO[k]
        c, p = cur.get(k), (pri or {}).get(k)
        b, y = (bud or {}).get(k), (yoy or {}).get(k)
        delta = _sub(c, p)
        out.append({
            "key": k, "label": label, "format": fmt, "polarity": pol,
            "value": c, "prior": p, "budget": b, "yoy": y,
            "delta": delta,
            "delta_pct": None if fmt == "pct" else _pct_change(c, p),
            "vs_budget": _sub(c, b),
            "vs_budget_pct": None if fmt == "pct" else _pct_change(c, b),
            "yoy_pct": None if fmt == "pct" else _pct_change(c, y),
            "spark": [metrics[p_].get(k) for p_ in trend_ps],
        })
    return out


_PNL_LAYOUT: list[tuple[str, str]] = [
    ("revenue", "line"), ("cogs", "line"), ("gross_profit", "total"), ("gross_margin", "ratio"),
    ("opex_header", "header"), ("__opex_subs__", "sub"), ("opex", "subtotal"),
    ("ebitda", "total"), ("ebitda_margin", "ratio"), ("depreciation", "line"), ("ebit", "total"),
    ("other_income", "line"), ("interest", "line"), ("other_expense", "line"), ("pretax_income", "total"),
    ("tax", "line"), ("net_income", "grand"), ("net_margin", "ratio"),
]


def _row(key, kind, cur, pri, bud, ytd, ytd_bud, yoy, label=None, level=0) -> dict:
    lbl, fmt, pol = METRIC_INFO[key]
    c = cur.get(key)
    p = (pri or {}).get(key)
    b = (bud or {}).get(key)
    row = {
        "key": key, "label": label or lbl, "kind": kind, "format": fmt, "polarity": pol, "level": level,
        "current": c, "prior": p, "var": _sub(c, p), "var_pct": None if fmt == "pct" else _pct_change(c, p),
        "budget": b, "bud_var": _sub(c, b), "bud_var_pct": None if fmt == "pct" else _pct_change(c, b),
        "ytd": (ytd or {}).get(key), "ytd_budget": (ytd_bud or {}).get(key), "yoy": (yoy or {}).get(key),
    }
    row["ytd_var"] = _sub(row["ytd"], row["ytd_budget"])
    return row


def _pnl_rows(cur, pri, bud, ytd, ytd_bud, yoy, df, period) -> list[dict]:
    rows = []
    used_cats = set(df.loc[df["statement"] == "PL", "category"].unique())
    for key, kind in _PNL_LAYOUT:
        if key == "opex_header":
            rows.append({"key": "opex_header", "label": "Operating expenses", "kind": "header", "level": 0})
            continue
        if key == "__opex_subs__":
            subs = df.loc[df["category"] == "opex", "subcategory"].dropna().unique().tolist()
            for sub in OPEX_SUBCATEGORIES:
                if sub in subs:
                    rows.append(_row(f"opex_{sub}", "line", cur, pri, bud, ytd, ytd_bud, yoy, level=1))
            continue
        if kind == "line" and key not in used_cats and key not in ("revenue", "cogs"):
            continue  # hide empty optional lines (e.g. no interest)
        label = "Total operating expenses" if key == "opex" else None
        rows.append(_row(key, kind, cur, pri, bud, ytd, ytd_bud, yoy, label=label))
    return rows


def _bs_rows(cur, pri) -> list[dict]:
    keys = [("cash", "line"), ("receivables", "line"), ("current_assets", "subtotal"), ("total_assets", "total"),
            ("payables", "line"), ("current_liabilities", "subtotal"), ("total_liabilities", "total"),
            ("equity", "total"), ("working_capital", "grand"), ("current_ratio", "ratio")]
    return [_row(k, kind, cur, pri, None, None, None, None) for k, kind in keys]


def _account_rows(df, period, prior_p, yoy_p, trend_ps, mat_abs, mat_pct, z_thresh, notes) -> list[dict]:
    g = df.groupby(["account_code", "period"]).agg(value=("value", "sum"), budget=("budget_value", lambda s: s.sum(min_count=1)))
    piv = g["value"].unstack("period")
    bpiv = g["budget"].unstack("period")
    meta = df.drop_duplicates("account_code").set_index("account_code")
    hist_ps = [p for p in sorted(piv.columns) if p < period][-12:]
    rows = []
    for code in piv.index:
        cur = _f(piv.at[code, period]) if period in piv.columns else None
        if cur is None:
            cur_present = False
            cur = 0.0
        else:
            cur_present = True
        pri = _f(piv.at[code, prior_p]) if prior_p and prior_p in piv.columns else None
        yoy = _f(piv.at[code, yoy_p]) if yoy_p and yoy_p in piv.columns else None
        bud = _f(bpiv.at[code, period]) if period in bpiv.columns else None
        if not cur_present and (pri is None or abs(pri) < 0.005):
            continue  # account not relevant to this period
        m = meta.loc[code]
        stmt = m["statement"]
        var = _sub(cur, pri if pri is not None else 0.0) if prior_p else None
        var_pct = _pct_change(cur, pri)
        bud_var = _sub(cur, bud)
        bud_var_pct = _pct_change(cur, bud)
        reasons = []
        if var is not None and abs(var) >= mat_abs and (var_pct is None or abs(var_pct) >= mat_pct):
            reasons.append("vs prior month")
        if bud_var is not None and abs(bud_var) >= mat_abs and (bud_var_pct is None or abs(bud_var_pct) >= mat_pct):
            reasons.append("vs budget")
        history = [_f(piv.at[code, p]) if p in piv.columns else None for p in hist_ps]
        anomaly = _anomaly(cur, history, pri, mat_abs, z_thresh, cur_present) if stmt == "PL" else None
        cat = m["category"]
        rows.append({
            "code": code, "name": m["account_name"], "category": cat,
            "category_label": CATEGORIES[cat]["label"], "subcategory": m["subcategory"],
            "subcategory_label": OPEX_SUBCATEGORIES.get(m["subcategory"] or "", None),
            "statement": stmt,
            "polarity": 1 if CATEGORIES[cat]["sign"] == -1 and stmt == "PL" else (-1 if stmt == "PL" else 0),
            "current": cur, "prior": pri, "var": var, "var_pct": var_pct,
            "budget": bud, "bud_var": bud_var, "bud_var_pct": bud_var_pct, "yoy": yoy,
            "spark": [_f(piv.at[code, p]) if p in piv.columns else None for p in trend_ps],
            "flux": bool(reasons), "flux_reasons": reasons,
            "anomaly": anomaly,
            "note": notes.get(code, {}),
        })
    order = {c: CATEGORIES[c]["order"] for c in CATEGORIES}
    rows.sort(key=lambda r: (order[r["category"]], r["code"]))
    return rows


def _anomaly(cur, history, pri, mat_abs, z_thresh, present) -> dict | None:
    vals = [h for h in history if h is not None]
    if not present and pri is not None and abs(pri) >= mat_abs:
        return {"type": "dropped", "score": None,
                "message": "Account had activity last month but none this month - missing accrual?"}
    if not vals and abs(cur) >= mat_abs:
        return {"type": "new", "score": None, "message": "New account with material activity this month."}
    if len(vals) >= 4:
        s = pd.Series(vals)
        med = float(s.median())
        mad = float((s - med).abs().median())
        if mad > 0:
            z = 0.6745 * (cur - med) / mad
        else:
            sd = float(s.std(ddof=0))
            z = (cur - med) / sd if sd > 0 else (0.0 if abs(cur - med) < 0.5 else math.copysign(99.0, cur - med))
        if abs(z) >= z_thresh and abs(cur - med) >= mat_abs:
            direction = "above" if cur > med else "below"
            return {"type": "outlier", "score": round(z, 1), "median": med,
                    "message": f"{abs(cur - med):,.0f} {direction} its {len(vals)}-month typical level."}
    if pri is not None and pri != 0 and cur != 0 and (pri > 0) != (cur > 0) and abs(cur) >= mat_abs:
        return {"type": "sign_flip", "score": None,
                "message": "Balance flipped sign versus last month - check for a reversal or misposting."}
    return None


def _bridge(cur, pri) -> list[dict]:
    steps = [{"label": "Prior EBITDA", "short": "Prior", "value": pri["ebitda"], "kind": "start"}]
    deltas = [("Revenue", "Revenue", (cur["revenue"] or 0) - (pri["revenue"] or 0)),
              ("Cost of revenue", "COGS", -((cur["cogs"] or 0) - (pri["cogs"] or 0)))]
    for sub, label in OPEX_SUBCATEGORIES.items():
        k = f"opex_{sub}"
        deltas.append((label, SHORT_LABELS[sub], -((cur.get(k) or 0) - (pri.get(k) or 0))))
    total_move = sum(abs(d) for *_, d in deltas) or 1
    other = 0.0
    for label, short, d in deltas:
        if abs(d) < 0.5:
            continue
        if abs(d) / total_move < 0.03 and label not in ("Revenue", "Cost of revenue"):
            other += d
            continue
        steps.append({"label": label, "short": short, "value": d, "kind": "delta"})
    if abs(other) >= 0.5:
        steps.append({"label": "Other operating expenses", "short": "Other", "value": other, "kind": "delta"})
    steps.append({"label": "Current EBITDA", "short": "Current", "value": cur["ebitda"], "kind": "end"})
    return steps


def _opex_breakdown(cur, pri, bud) -> list[dict]:
    out = []
    for sub, label in OPEX_SUBCATEGORIES.items():
        k = f"opex_{sub}"
        c = cur.get(k) or 0
        p = (pri or {}).get(k)
        b = (bud or {}).get(k)
        if c == 0 and not p and not b:
            continue
        out.append({"key": sub, "label": label, "current": c, "prior": p, "budget": b,
                    "share": _div(c, cur.get("opex"))})
    out.sort(key=lambda r: r["current"], reverse=True)
    return out


def _departments(df, period, prior_p) -> list[dict]:
    pl = df[(df["statement"] == "PL") & (df["category"].isin(["opex", "cogs"]))]
    cur = pl[pl["period"] == period].groupby("department")["value"].sum()
    pri = pl[pl["period"] == prior_p].groupby("department")["value"].sum() if prior_p else pd.Series(dtype=float)
    bud = pl[pl["period"] == period].groupby("department")["budget_value"].sum(min_count=1)
    out = []
    for d in sorted(set(cur.index) | set(pri.index)):
        c = float(cur.get(d, 0.0))
        p = _f(pri.get(d)) if prior_p else None
        b = _f(bud.get(d))
        out.append({"department": d or "Unassigned", "current": c, "prior": p, "var": _sub(c, p),
                    "budget": b, "bud_var": _sub(c, b)})
    out.sort(key=lambda r: r["current"], reverse=True)
    return out


def _linfit(ys: list[float]) -> tuple[float, float]:
    n = len(ys)
    xs = list(range(n))
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / den if den else 0.0
    return slope, my - slope * mx


def _forecast(metrics, hist_periods, period) -> dict:
    window = hist_periods[-6:]
    nxt = shift_period(period, 1)
    out: dict = {"period": nxt, "period_label": period_label(nxt), "basis_months": len(window), "lines": []}
    if len(window) < 3:
        out["note"] = "Forecast needs at least 3 months of history."
        return out
    for k in ("revenue", "cogs", "opex", "ebitda", "net_income"):
        ys = [metrics[p].get(k) or 0.0 for p in window]
        slope, icpt = _linfit(ys)
        trend = icpt + slope * len(ys)
        run_rate = sum(ys[-3:]) / 3
        out["lines"].append({"key": k, "label": METRIC_INFO[k][0], "trend": trend, "run_rate": run_rate,
                             "monthly_slope": slope})
    cash = [metrics[p].get("cash") for p in window]
    if all(c is not None for c in cash) and len(cash) >= 3:
        burns = [cash[i] - cash[i - 1] for i in range(len(cash) - 2, len(cash))]
        avg = sum(burns) / len(burns)
        out["cash"] = {"current": cash[-1], "avg_monthly_change": avg,
                       "runway_months": (cash[-1] / -avg) if avg < 0 and cash[-1] > 0 else None}
    return out


def _custom_kpis(defs, cur, pri, bud, yoy, ytd, df, period, prior_p, yoy_p) -> list[dict]:
    def accts(p):
        if p is None:
            return {}
        return df[df["period"] == p].groupby("account_code")["value"].sum().to_dict()

    def bud_accts():
        return df[df["period"] == period].groupby("account_code")["budget_value"].sum().to_dict()

    ctx_cur = Context(cur, accts(period))
    ctxs = Contexts(
        current=ctx_cur,
        prior=Context(pri, accts(prior_p)) if pri else None,
        budget=Context(bud, bud_accts()) if bud else None,
        yoy=Context(yoy, accts(yoy_p)) if yoy else None,
        ytd=Context(ytd, {}),
    )
    prior_ctxs = Contexts(current=ctxs.prior) if ctxs.prior else None
    out = []
    for d in defs:
        item = {"id": d.get("id"), "name": d["name"], "formula": d["formula"], "format": d.get("format", "number"),
                "polarity": d.get("polarity", 1), "value": None, "prior": None, "error": None}
        try:
            item["value"] = evaluate(d["formula"], ctxs)
            if prior_ctxs:
                item["prior"] = evaluate(d["formula"], prior_ctxs)
        except FormulaError as exc:
            item["error"] = str(exc)
        item["delta"] = _sub(item["value"], item["prior"])
        out.append(item)
    return out


def _checklist(report, state) -> list[dict]:
    checks_ok = all(c["status"] != "fail" for c in report["checks"])
    flux = report["flux"]
    auto = {"tb_review": checks_ok, "flux_review": flux["total"] == 0 or flux["explained"] >= flux["total"]}
    items = []
    for key, label, is_auto in DEFAULT_CHECKLIST:
        done = auto[key] if is_auto else bool(state.get(key, False))
        items.append({"key": key, "label": label, "auto": is_auto, "done": done})
    return items


def _score(report) -> dict:
    checks = report["checks"]
    pts = {"pass": 1.0, "info": 1.0, "warn": 0.5, "fail": 0.0}
    data_q = sum(pts[c["status"]] for c in checks) / len(checks) if checks else 1.0
    flux = report["flux"]
    flux_s = 1.0 if flux["total"] == 0 else flux["explained"] / flux["total"]
    anomalies = report["anomalies"]
    anom_s = 1.0 if not anomalies else sum(1 for a in anomalies if a["note"].get("text")) / len(anomalies)
    cl = report["checklist"]
    cl_s = sum(1 for c in cl if c["done"]) / len(cl)
    comps = [
        {"key": "data", "label": "Data quality checks", "weight": 35, "score": data_q},
        {"key": "flux", "label": "Variances explained", "weight": 30, "score": flux_s},
        {"key": "anomalies", "label": "Anomalies reviewed", "weight": 15, "score": anom_s},
        {"key": "checklist", "label": "Close checklist", "weight": 20, "score": cl_s},
    ]
    value = round(sum(c["weight"] * c["score"] for c in comps))
    grade = ("Ready to publish" if value >= 90 else "Nearly there" if value >= 75
             else "In progress" if value >= 50 else "Getting started")
    return {"value": value, "grade": grade, "components": comps}
