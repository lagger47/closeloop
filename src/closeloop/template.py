"""Bring-your-own report: learn a team's existing report layout and refresh it.

Upload last month's management report exactly as the team builds it today
(Excel/CSV: their row labels, their column order, their sign and unit habits).
CloseLoop then:

1. finds the header row and works out what each column means
   ("Oct-26 Actual" -> current, "Var vs Bud" -> budget variance ...),
2. binds every row label to a metric, opex group or ledger account
   ("Net Sales" -> revenue, "Staff costs" -> payroll, "6400 Legal" -> account 6400),
3. *proves* the binding by recomputing the uploaded month and comparing to the
   team's own numbers - detecting units (thousands/millions) and sign habits
   (expenses shown negative) along the way,
4. re-renders the same layout for any month, and exports it back to Excel.
"""

from __future__ import annotations

import difflib
import io
import re
import statistics

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from .ingest import IngestError, parse_amount, parse_period
from .subledger import _read_raw

ROLE_LABELS = {
    "current": "Actual", "prior": "Prior month", "var": "Change vs prior", "var_pct": "Change % vs prior",
    "budget": "Budget", "bud_var": "Variance vs budget", "bud_var_pct": "Variance % vs budget",
    "ytd": "YTD actual", "ytd_budget": "YTD budget", "yoy": "Same month last year", "unknown": "Not used",
}

METRIC_SYNONYMS: dict[str, list[str]] = {
    "revenue": ["revenue", "total revenue", "net revenue", "revenues", "sales", "net sales", "total sales", "turnover", "top line"],
    "cogs": ["cost of sales", "cogs", "cost of goods sold", "cost of revenue", "direct costs", "cost of services"],
    "gross_profit": ["gross profit", "gross contribution", "contribution"],
    "gross_margin": ["gross margin", "gross margin %", "gm %", "gm", "gross profit %", "gross profit margin"],
    "opex": ["total operating expenses", "operating expenses", "opex", "total opex", "total overheads", "overheads",
             "total expenses", "operating costs", "sg&a", "total sg&a"],
    "ebitda": ["ebitda", "adjusted ebitda", "operating ebitda"],
    "ebitda_margin": ["ebitda margin", "ebitda %", "ebitda margin %"],
    "depreciation": ["depreciation", "depreciation and amortization", "depreciation & amortisation", "d&a",
                     "depreciation & amortization", "amortisation"],
    "ebit": ["ebit", "operating income", "operating profit", "operating result"],
    "other_income": ["other income", "non-operating income", "finance income"],
    "interest": ["interest", "interest expense", "finance costs", "finance cost"],
    "other_expense": ["other expense", "other expenses non-operating", "non-operating expense"],
    "pretax_income": ["profit before tax", "pbt", "pre-tax income", "income before taxes", "earnings before tax", "pretax profit"],
    "tax": ["tax", "income tax", "taxation", "tax expense", "corporation tax"],
    "net_income": ["net income", "net profit", "profit after tax", "pat", "net profit after tax", "net earnings",
                   "profit for the period", "bottom line", "net loss", "net income (loss)"],
    "net_margin": ["net margin", "net profit margin", "net margin %"],
    "opex_ratio": ["opex %", "opex as % of revenue", "opex ratio"],
    "cash": ["cash", "cash balance", "cash & equivalents", "cash and cash equivalents", "closing cash", "cash at bank"],
    "receivables": ["accounts receivable", "receivables", "trade debtors", "debtors", "ar"],
    "payables": ["accounts payable", "payables", "trade creditors", "creditors", "ap"],
    "working_capital": ["working capital", "net working capital", "nwc"],
    "current_ratio": ["current ratio"],
    "total_assets": ["total assets"],
    "total_liabilities": ["total liabilities"],
    "equity": ["equity", "total equity", "shareholders equity", "net assets"],
    "opex_payroll": ["salaries", "payroll", "people costs", "staff costs", "personnel", "personnel costs",
                     "salaries and wages", "employee costs", "headcount costs", "people & payroll", "wages"],
    "opex_marketing": ["marketing", "sales and marketing", "sales & marketing", "s&m", "advertising", "marketing costs"],
    "opex_software": ["software", "it", "technology", "software & it", "it costs", "tech stack", "software subscriptions"],
    "opex_facilities": ["rent", "facilities", "occupancy", "rent & facilities", "premises", "office costs"],
    "opex_professional": ["professional fees", "legal & professional", "legal and professional", "advisory fees",
                          "legal & professional fees"],
    "opex_travel": ["travel", "t&e", "travel & entertainment", "travel and entertainment", "travel & meals"],
    "opex_rnd": ["r&d", "research and development", "research & development"],
    "opex_general": ["g&a", "general and admin", "general & administrative", "admin", "administration", "other overheads",
                     "general and administrative", "other opex"],
}
_SYN = {s: k for k, lst in METRIC_SYNONYMS.items() for s in lst}
PCT_METRICS = {"gross_margin", "ebitda_margin", "net_margin", "opex_ratio", "current_ratio"}


def _tokens(s: str) -> str:
    return " ".join(sorted(t for t in re.split(r"[\s&/]+", s) if t and t not in ("and", "the", "of")))


_SYN_TOK = {_tokens(s): k for s, k in _SYN.items()}


def _norm(s: str) -> str:
    s = str(s).lower().replace("&", " & ")
    s = re.sub(r"\(.*?\)", " ", s) if not re.search(r"\(loss\)", s) else s
    s = re.sub(r"[^a-z0-9&%/ ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def column_role(header: str) -> str:
    h = _norm(header)
    if not h:
        return "unknown"
    bud = re.search(r"\b(bud|budget|plan|target|fcst|forecast)\b", h)
    var = re.search(r"\b(var|variance|change|diff|delta|vs|v)\b", h)
    pct = "%" in h or re.search(r"\b(pct|percent)\b", h)
    if re.search(r"\bytd\b|year to date", h):
        return "ytd_budget" if bud else "ytd"
    if re.search(r"\b(ly|py|last year|prior year|previous year)\b", h):
        return "yoy"
    if var and pct:
        return "bud_var_pct" if bud else "var_pct"
    if var:
        return "bud_var" if bud else "var"
    if bud:
        return "budget"
    if re.search(r"\b(prior|previous|last month|pm|prev)\b", h):
        return "prior"
    if re.search(r"\b(actual|actuals|act|current|this month|cm|mtd)\b", h):
        return "current"
    if parse_period(h):
        return "month"
    return "unknown"


# --------------------------------------------------------------------------- learning


def _is_num(v) -> bool:
    if v is None:
        return False
    if isinstance(v, (int, float)):
        return v == v  # not NaN
    try:
        parse_amount(v)
    except ValueError:
        return False
    return bool(re.search(r"\d", str(v)))


def _bind(label: str, accounts: dict[str, str]) -> tuple[dict, float]:
    raw = str(label).strip()
    n = _norm(raw)
    if not n:
        return {"type": "none"}, 0.0
    stripped = re.sub(r"^(total|net)\s+", "", n)
    for cand in (n, stripped):
        if cand in _SYN:
            return {"type": "metric", "key": _SYN[cand]}, 1.0
        if _tokens(cand) in _SYN_TOK:
            return {"type": "metric", "key": _SYN_TOK[_tokens(cand)]}, 0.97
    for code in re.findall(r"(?<![\d.])(\d[\d.\-]{2,})(?![\d])", raw):
        if code in accounts:
            return {"type": "account", "key": code}, 0.98
    names = {_norm(v): k for k, v in accounts.items()}
    if n in names:
        return {"type": "account", "key": names[n]}, 0.95
    best = difflib.get_close_matches(n, list(_SYN), n=1, cutoff=0.84)
    if best:
        return {"type": "metric", "key": _SYN[best[0]]}, round(difflib.SequenceMatcher(None, n, best[0]).ratio(), 2)
    best = difflib.get_close_matches(n, list(names), n=1, cutoff=0.86)
    if best:
        return {"type": "account", "key": names[best[0]]}, round(difflib.SequenceMatcher(None, n, best[0]).ratio(), 2)
    return {"type": "none"}, 0.0


def learn(content: bytes, filename: str, accounts: dict[str, str]) -> dict:
    """Parse a team's report into a template spec. ``accounts`` maps code -> name."""
    grid = _read_raw(content, filename)
    grid = grid.reset_index(drop=True)
    cells = grid.values.tolist()
    # header row: the row with the most recognised column roles, near the top
    best_i, best_hits = None, 0
    for i, row in enumerate(cells[:25]):
        hits = sum(1 for c in row if isinstance(c, str) and column_role(c) != "unknown")
        if hits > best_hits:
            best_i, best_hits = i, hits
    if best_i is None:
        raise IngestError("Could not find a header row with columns like Actual, Budget, Prior or a month.")
    header = cells[best_i]
    # label column: first column with mostly text below the header
    body = cells[best_i + 1:]
    ncols = len(header)
    label_col = next((j for j in range(ncols)
                      if sum(1 for r in body if isinstance(r[j], str) and r[j].strip() and not _is_num(r[j])) >= max(2, len(body) // 3)), 0)
    num_cols = [j for j in range(ncols) if j != label_col and (sum(1 for r in body if _is_num(r[j])) >= 1)]
    if not num_cols:
        raise IngestError("The report has no numeric columns to learn from.")

    roles = []
    month_cols = []
    for j in num_cols:
        h = "" if header[j] is None else str(header[j]).strip()
        role = column_role(h)
        if role == "month":
            month_cols.append((parse_period(h), j))
        roles.append({"index": j, "header": h or f"Column {j + 1}", "role": role})
    # month-named columns: latest = current, next = prior (unless the header already says otherwise)
    month_cols.sort(reverse=True)
    offset = 1 if any(r["role"] == "current" for r in roles) else 0
    for rank, (_p, j) in enumerate(month_cols, start=offset):
        for r in roles:
            if r["index"] == j:
                r["role"] = "current" if rank == 0 else "prior" if rank == 1 else "unknown"
    if not any(r["role"] == "current" for r in roles):
        first = next((r for r in roles if r["role"] == "unknown"), roles[0])
        first["role"] = "current"

    # period of the report: title rows, header cells, then filename
    period = None
    for row in cells[: best_i + 1]:
        for c in row:
            if isinstance(c, str) and (p := parse_period(c)):
                period = period or p
    period = period or parse_period(filename)

    rows = []
    for r in body:
        label = r[label_col]
        label = "" if label is None or (isinstance(label, float) and label != label) else str(label).strip()
        vals = []
        for col in roles:
            v = r[col["index"]]
            try:
                vals.append(parse_amount(v) if _is_num(v) else None)
            except ValueError:
                vals.append(None)
        has_num = any(v is not None for v in vals)
        if not label and not has_num:
            rows.append({"label": "", "kind": "blank", "binding": {"type": "none"}, "confidence": 0, "theirs": vals, "sign": 1})
            continue
        if label and not has_num:
            rows.append({"label": label, "kind": "header", "binding": {"type": "none"}, "confidence": 0, "theirs": vals, "sign": 1})
            continue
        binding, conf = _bind(label, accounts)
        if binding.get("type") == "metric" and binding["key"] in PCT_METRICS:
            kind = "ratio"
        elif re.match(r"^\s*(total|gross profit|ebitda|ebit\b|operating (income|profit)|net (profit|income|loss)|profit)", label, re.I):
            kind = "total"
        else:
            kind = "line"
        rows.append({"label": label, "kind": kind, "binding": binding, "confidence": conf, "theirs": vals, "sign": 1})
    return {"source": filename, "period": period, "columns": roles, "rows": rows, "scale": 1, "validation": None}


# --------------------------------------------------------------------------- rendering


def _values_for(binding: dict, report: dict) -> dict:
    """Return role -> value for one binding, from a ledger report."""
    if binding["type"] == "metric":
        k = binding["key"]
        m = report["metrics"]
        c = (m["current"] or {}).get(k)
        p = (m["prior"] or {}).get(k)
        b = (m["budget"] or {}).get(k)
        ytd = (m["ytd"] or {}).get(k)
        ytdb = (m["ytd_budget"] or {}).get(k)
        y = (m["yoy"] or {}).get(k)
    elif binding["type"] == "formula":
        from .formulas import Context, Contexts, FormulaError, evaluate

        m = report["metrics"]

        def ctx(kind, acct_field):
            if not m.get(kind):
                return None
            return Context(m[kind], {a["code"]: a[acct_field] or 0.0 for a in report["accounts"]})

        cur_c, pri_c, bud_c = ctx("current", "current"), ctx("prior", "prior"), ctx("budget", "budget")
        try:
            c = evaluate(binding["key"], Contexts(current=cur_c, prior=pri_c, budget=bud_c))
            p = evaluate(binding["key"], Contexts(current=pri_c)) if pri_c else None
            b = evaluate(binding["key"], Contexts(current=bud_c)) if bud_c else None
        except FormulaError:
            return {}
        ytd = ytdb = y = None
    elif binding["type"] == "account":
        a = next((x for x in report["accounts"] if x["code"] == binding["key"]), None)
        if a is None:
            return {}
        c, p, b, y, ytd, ytdb = a["current"], a["prior"], a["budget"], a["yoy"], None, None
    else:
        return {}
    pct_metric = (binding["type"] == "metric" and binding["key"] in PCT_METRICS) or bool(binding.get("pct"))

    def sub(x, z):
        return None if x is None or z is None else x - z

    def pc(x, z):
        return None if x is None or not z or pct_metric else (x - z) / abs(z)

    return {"current": c, "prior": p, "budget": b, "ytd": ytd, "ytd_budget": ytdb, "yoy": y,
            "var": sub(c, p), "var_pct": pc(c, p), "bud_var": sub(c, b), "bud_var_pct": pc(c, b), "_pct": pct_metric}


def calibrate(spec: dict, report: dict) -> dict:
    """Compare the team's numbers with ours for the report's period: detect unit scale and
    per-row sign habits, and score how many lines reconcile."""
    cur_idx = next((i for i, c in enumerate(spec["columns"]) if c["role"] == "current"), None)
    if cur_idx is None:
        return spec
    pairs = []
    for row in spec["rows"]:
        if row["binding"]["type"] == "none":
            continue
        ours = _values_for(row["binding"], report).get("current")
        theirs = row["theirs"][cur_idx] if cur_idx < len(row["theirs"]) else None
        if ours and theirs and not _values_for(row["binding"], report).get("_pct"):
            pairs.append(abs(ours) / abs(theirs))
    scale = 1
    if pairs:
        med = statistics.median(pairs)
        for s in (1, 1000, 1_000_000):
            if abs(med / s - 1) < 0.02:
                scale = s
    spec["scale"] = scale
    matched = checked = 0
    details = []
    for row in spec["rows"]:
        if row["binding"]["type"] == "none" or row["kind"] in ("blank", "header"):
            continue
        vals = _values_for(row["binding"], report)
        ours = vals.get("current")
        theirs = row["theirs"][cur_idx] if cur_idx < len(row["theirs"]) else None
        if ours is None or theirs is None:
            continue
        s = 1 if vals.get("_pct") else scale
        if vals.get("_pct") and abs(theirs) > 1.5:  # team wrote 75.1 for 75.1%
            theirs = theirs / 100
        o = ours / s
        checked += 1
        tol = max(abs(theirs) * 0.005, 1.0 if not vals.get("_pct") else 0.001)
        if abs(o - theirs) <= tol:
            row["sign"], ok = 1, True
        elif abs(o + theirs) <= tol:
            row["sign"], ok = -1, True  # e.g. expenses shown as negatives
        else:
            ok = False
        matched += ok
        row["reconciled"] = ok
        if not ok:
            details.append({"label": row["label"], "theirs": theirs, "ours": o})
    spec["validation"] = {"period": report["period"], "checked": checked, "matched": matched,
                          "rate": matched / checked if checked else None, "mismatches": details[:20],
                          "scale_label": {1: "units", 1000: "thousands", 1_000_000: "millions"}[scale]}
    return spec


def render(spec: dict, report: dict) -> dict:
    scale = spec.get("scale", 1) or 1
    rows = []
    for row in spec["rows"]:
        out = {"label": row["label"], "kind": row["kind"], "binding": row["binding"],
               "confidence": row.get("confidence", 0), "reconciled": row.get("reconciled"), "values": []}
        if row["kind"] in ("blank", "header") or row["binding"]["type"] == "none":
            out["status"] = "layout" if row["kind"] in ("blank", "header") else "unmatched"
            out["values"] = [None] * len(spec["columns"])
            rows.append(out)
            continue
        vals = _values_for(row["binding"], report)
        is_pct = vals.get("_pct", False)
        sign = row.get("sign", 1)
        for col in spec["columns"]:
            v = vals.get(col["role"]) if col["role"] != "unknown" else None
            if v is not None and col["role"] not in ("var_pct", "bud_var_pct"):
                v = v if is_pct else v / scale
                v = v * sign
            out["values"].append(v)
        out["status"] = "ok"
        out["is_pct"] = is_pct
        rows.append(out)
    bound = sum(1 for r in rows if r["status"] == "ok")
    lines = sum(1 for r in rows if r["status"] in ("ok", "unmatched"))
    return {"name": spec.get("name") or spec["source"], "source": spec["source"], "period": report["period"],
            "period_label": report["period_label"], "learned_from": spec.get("period"),
            "prior_label": report["comparatives"].get("prior_label"),
            "columns": [{"header": c["header"], "role": c["role"], "role_label": ROLE_LABELS.get(c["role"], c["role"])}
                        for c in spec["columns"]],
            "rows": rows, "scale": scale, "validation": spec.get("validation"),
            "coverage": {"bound": bound, "lines": lines}}


def to_excel(rendered: dict, company: str) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Report"
    ws["A1"] = company
    ws["A1"].font = Font(bold=True, size=14)
    unit = {1: "", 1000: " · in thousands", 1_000_000: " · in millions"}[rendered["scale"]]
    ws["A2"] = f"{rendered['name']} · {rendered['period_label']}{unit}"
    ws["A2"].font = Font(color="666666")
    hdr_fill = PatternFill("solid", fgColor="F2F0EB")
    ws.cell(row=4, column=1, value="").fill = hdr_fill
    for j, c in enumerate(rendered["columns"], start=2):
        cell = ws.cell(row=4, column=j, value=_retitle(c["header"], c["role"], rendered))
        cell.font = Font(bold=True)
        cell.fill = hdr_fill
        cell.alignment = Alignment(horizontal="right")
    r = 4
    for row in rendered["rows"]:
        r += 1
        ws.cell(row=r, column=1, value=row["label"])
        bold = row["kind"] in ("total", "header")
        if bold:
            ws.cell(row=r, column=1).font = Font(bold=True)
        for j, (v, col) in enumerate(zip(row["values"], rendered["columns"], strict=True), start=2):
            cell = ws.cell(row=r, column=j, value=v)
            pct = col["role"] in ("var_pct", "bud_var_pct") or row.get("is_pct")
            cell.number_format = '0.0%;[Red]-0.0%;"–"' if pct else '#,##0;[Red](#,##0);"–"'
            if bold:
                cell.font = Font(bold=True)
            if row["kind"] == "total":
                cell.border = Border(top=Side(style="thin", color="999999"))
        if row["status"] == "unmatched":
            ws.cell(row=r, column=len(rendered["columns"]) + 2, value="⚠ not mapped").font = Font(color="C62828", italic=True)
    ws.column_dimensions["A"].width = 38
    for j in range(2, len(rendered["columns"]) + 3):
        ws.column_dimensions[chr(64 + j)].width = 16
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _retitle(header: str, role: str, rendered: dict) -> str:
    """Month-named headers roll forward: 'Oct-26' becomes the new month's label."""
    if not parse_period(header) or role not in ("current", "prior"):
        return header
    label = rendered["period_label"] if role == "current" else (rendered.get("prior_label") or header)
    return f"{label} Actual" if re.search(r"actual", header, re.I) else label
