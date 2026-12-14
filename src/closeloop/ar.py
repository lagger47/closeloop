"""AR analytics engine: a daily global open-AR report in, management views out.

Management uploads the global AR report once a day (one row per open item, in the layout documented in
the project's HeadMap). Each customer is attributed to a *credit analyst* and *dispute analyst* through an
analyst mapping (Customer -> analyst), which the app stores and the user can edit or re-upload. From two
consecutive days the engine derives what was **collected** (the drop in open invoices) and what deductions
were **resolved** (the drop in open deductions), with no payments feed needed.

Everything is then sliced by any dimension the report carries -- credit analyst, dispute analyst, region,
plant, business unit, product group, country, customer, customer group, team or portfolio leader -- so a
CFO, a portfolio leader or a team lead each get the view they need. The module is pure: it takes parsed
snapshots + a column mapping + an analyst mapping and returns plain JSON-serialisable data.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd

from .builder import _dates, _key_text, _num, bucket_range, match_column
from .narrative import money

# ---------------------------------------------------------------- column roles (map the AR report)
ROLES = [
    {"key": "amount", "label": "Open amount", "hint": "Amount in USD / open balance per row", "req": True},
    {"key": "customer_no", "label": "Customer number", "hint": "Account / customer code — the join to the analyst mapping"},
    {"key": "customer", "label": "Customer name", "hint": "Name 1"},
    {"key": "document_no", "label": "Document number", "hint": "Open-item key, matched across days"},
    {"key": "doc_type", "label": "Document type", "hint": "DR, RV, DG, DA … used to classify the row"},
    {"key": "debit_credit", "label": "Debit/Credit indicator", "hint": "S debit / H credit"},
    {"key": "due_date", "label": "Net due date", "hint": "Used to split current vs past due"},
    {"key": "overdue_flag", "label": "Overdue / Current flag", "hint": "'Overdue / Current-Future' column, if present"},
    {"key": "aging_bucket", "label": "Aging bucket", "hint": "Current, 1-30, 31-60, …"},
    {"key": "days", "label": "Days delinquent", "hint": "Alternative to a due date"},
    {"key": "reason_code", "label": "Reason / deduction code", "hint": "Deduction category"},
    {"key": "analyst", "label": "AR owner (in the report)", "hint": "Responsible AR person, if the report carries one"},
    {"key": "region", "label": "Region"},
    {"key": "plant", "label": "Plant"},
    {"key": "bu", "label": "Business unit", "hint": "BU / BU split"},
    {"key": "product_group", "label": "Product group"},
    {"key": "country", "label": "Country"},
    {"key": "customer_group", "label": "Customer group"},
    {"key": "team", "label": "Team", "hint": "Teams responsible for action"},
    {"key": "leader", "label": "Portfolio leader", "hint": "Portfolio finance leader"},
    {"key": "as_of", "label": "As-of / snapshot date", "hint": "Defaults to the filename or upload date"},
]

# Dimensions the dashboard can group by, in display order. credit/dispute analyst come from the mapping.
DIMENSIONS = [
    {"key": "credit_analyst", "label": "Credit analyst", "source": "map"},
    {"key": "dispute_analyst", "label": "Dispute analyst", "source": "map"},
    {"key": "analyst", "label": "AR owner", "source": "role"},
    {"key": "team", "label": "Team", "source": "role"},
    {"key": "leader", "label": "Portfolio leader", "source": "role"},
    {"key": "region", "label": "Region", "source": "role"},
    {"key": "country", "label": "Country", "source": "role"},
    {"key": "plant", "label": "Plant", "source": "role"},
    {"key": "bu", "label": "Business unit", "source": "role"},
    {"key": "product_group", "label": "Product group", "source": "role"},
    {"key": "customer_group", "label": "Customer group", "source": "role"},
    {"key": "customer", "label": "Customer", "source": "role"},
]
DIM_LABEL = {d["key"]: d["label"] for d in DIMENSIONS}

# Measures the Explore view can chart for any dimension. ``money`` marks a currency value;
# ``pct`` a ratio; ``good_down`` means a fall is the healthy direction (open AR, past due, deductions).
MEASURES = [
    {"key": "open", "label": "Total AR", "money": True, "good_down": True},
    {"key": "past_due", "label": "Past due", "money": True, "good_down": True},
    {"key": "current", "label": "Current", "money": True},
    {"key": "collected", "label": "Collected (day)", "money": True},
    {"key": "deductions", "label": "Deductions open", "money": True, "good_down": True},
    {"key": "deductions_resolved", "label": "Deductions resolved", "money": True},
    {"key": "credits", "label": "Credit memos", "money": True},
    {"key": "attainment", "label": "Baseline attainment", "pct": True},
]
_MEASURE_KEYS = [m["key"] for m in MEASURES]

TYPES = [
    {"type": "invoice", "label": "Invoice / receivable"},
    {"type": "credit", "label": "Credit memo"},
    {"type": "deduction", "label": "Deduction / dispute"},
    {"type": "payment", "label": "Payment on account"},
    {"type": "other", "label": "Other"},
]
TYPE_LABEL = {t["type"]: t["label"] for t in TYPES}
OPS = [
    {"op": "in", "label": "is one of"}, {"op": "not in", "label": "is not one of"},
    {"op": "==", "label": "equals"}, {"op": "!=", "label": "does not equal"},
    {"op": "contains", "label": "contains"}, {"op": "startswith", "label": "starts with"},
    {"op": ">", "label": ">"}, {"op": "<", "label": "<"}, {"op": ">=", "label": "≥"}, {"op": "<=", "label": "≤"},
]
_DEFAULT_TYPE = "invoice"
_BLANK = "(unassigned)"

# Each analyst's daily collection target is a fraction of their portfolio (past-due book by default),
# so performance is judged against the size of the book they carry. Overridable per analyst.
DEFAULT_BASELINE = {"basis": "open", "pct": 0.10, "overrides": {}}


# ---------------------------------------------------------------- mapping suggestion
def suggest_mapping(profile: list[dict], info: dict | None = None) -> dict:
    """Best-guess role mapping for a global AR report, by the HeadMap column names."""
    phrases = {
        "amount": ["amount in usd", "amount in local curr", "amount in doc. curr", "open amount", "amount", "balance"],
        "customer_no": ["account", "customer number", "customer code", "customer", "bp number"],
        "customer": ["name 1", "customer name", "name"],
        "document_no": ["document number", "document", "billing document", "invoice"],
        "doc_type": ["document type"],
        "debit_credit": ["debit/credit ind", "debit/credit indicator"],
        "due_date": ["net due date", "adjusted net due date", "due date"],
        "overdue_flag": ["overdue / current-future", "overdue/current", "overdue / current"],
        "aging_bucket": ["aging bucket"],
        "days": ["days deliquent", "days delinquent", "days past due", "age"],
        "reason_code": ["category of deductions", "reason code description", "reason code", "rc category"],
        "analyst": ["responsible ar person", "area owner", "collections analyst", "ar analyst", "collector"],
        "region": ["region"],
        "plant": ["plant"],
        "bu": ["bu split", "bu", "business unit"],
        "product_group": ["product group"],
        "country": ["country"],
        "customer_group": ["customer group (global level)", "customer group"],
        "team": ["teams responsible for action", "team"],
        "leader": ["portfolio finance leader", "portfolio leader"],
        "as_of": ["key date", "as of", "snapshot date", "report date"],
    }
    m: dict = {}
    for role, ph_list in phrases.items():
        for ph in ph_list:
            hit = match_column(ph, profile)
            if hit and hit not in m.values():
                m[role] = hit
                break
    m["default_type"] = _DEFAULT_TYPE
    m["collectible"] = [_DEFAULT_TYPE]
    m.setdefault("rules", _seed_rules(profile, m))
    return m


def _seed_rules(profile: list[dict], m: dict) -> list[dict]:
    doc = m.get("doc_type") or match_column("document type", profile)
    if not doc:
        return []
    return [
        {"label": "Credit memo", "type": "credit", "match": "any",
         "when": [{"column": doc, "op": "in", "value": ["DG", "CR", "credit memo"]}]},
        {"label": "Deduction / dispute", "type": "deduction", "match": "any",
         "when": [{"column": doc, "op": "in", "value": ["DA", "deduction", "dispute", "chargeback"]}]},
        {"label": "Payment on account", "type": "payment", "match": "any",
         "when": [{"column": doc, "op": "in", "value": ["DZ", "payment", "on account"]}]},
    ]


# ---------------------------------------------------------------- classification rules
def _norm(x: object) -> str:
    return str(x).strip().casefold()


def _cond_mask(df: pd.DataFrame, cond: dict) -> pd.Series:
    col = cond.get("column")
    if not col or col not in df.columns:
        return pd.Series(False, index=df.index)
    op = str(cond.get("op", "==")).strip().lower()
    val = cond.get("value")
    if op in (">", "<", ">=", "<="):
        n = _num(df[col])
        try:
            v = float(val)
        except (TypeError, ValueError):
            return pd.Series(False, index=df.index)
        return {">": n > v, "<": n < v, ">=": n >= v, "<=": n <= v}[op].fillna(False).astype(bool)
    text = df[col].astype(str).str.strip().str.casefold()
    if op in ("in", "not in"):
        vals = {_norm(x) for x in (val if isinstance(val, (list, tuple)) else [val])}
        m = text.isin(vals)
        return (~m if op == "not in" else m).astype(bool)
    if op in ("==", "=", "eq", "is"):
        return (text == _norm(val)).astype(bool)
    if op in ("!=", "<>", "ne"):
        return (text != _norm(val)).astype(bool)
    if op == "contains":
        return text.str.contains(_norm(val), na=False, regex=False).astype(bool)
    if op in ("startswith", "starts_with", "starts with"):
        return text.str.startswith(_norm(val)).astype(bool)
    return pd.Series(False, index=df.index)


def _rule_mask(df: pd.DataFrame, rule: dict) -> pd.Series:
    conds = rule.get("when") or []
    if not conds:
        return pd.Series(False, index=df.index)
    match = str(rule.get("match", "all")).lower()
    combined = _cond_mask(df, conds[0])
    for c in conds[1:]:
        m = _cond_mask(df, c)
        combined = (combined | m) if match == "any" else (combined & m)
    return combined


def classify(df: pd.DataFrame, mapping: dict) -> pd.Series:
    default = mapping.get("default_type") or _DEFAULT_TYPE
    rules = mapping.get("rules") or []
    out = pd.Series([default] * len(df), index=df.index, dtype=object)
    if not rules:
        return out
    remaining = pd.Series(True, index=df.index)
    for rule in rules:
        take = remaining & _rule_mask(df, rule)
        out = out.mask(take, rule.get("type") or rule.get("label") or default)
        remaining = remaining & ~take
    return out


def collectible_set(mapping: dict) -> set[str] | None:
    c = mapping.get("collectible")
    if c:
        return {str(x) for x in c}
    if mapping.get("rules"):
        return {mapping.get("default_type") or _DEFAULT_TYPE}
    return None


# ---------------------------------------------------------------- analyst mapping
ANALYST_MAP_COLUMNS = ["customer_no", "customer", "credit_analyst", "dispute_analyst", "email"]


def parse_analyst_map(df: pd.DataFrame) -> dict[str, dict]:
    """A customer -> {credit_analyst, dispute_analyst, customer, email} lookup from an uploaded mapping file."""
    cols = {c.lower().strip(): c for c in df.columns}

    def pick(*names: str) -> str | None:
        for n in names:
            for lc, orig in cols.items():
                if n in lc:
                    return orig
        return None

    c_cust = pick("customer number", "customer no", "customer", "account")
    c_name = pick("name", "customer name")
    c_credit = pick("credit analyst", "credit")
    c_disp = pick("dispute analyst", "dispute", "deduction analyst")
    c_email = pick("email", "mail")
    out: dict[str, dict] = {}
    for _, row in df.iterrows():
        key = _clean_key(row.get(c_cust)) if c_cust else None
        if not key:
            continue
        credit = _clean(row.get(c_credit)) if c_credit else None
        out[key] = {
            "customer_no": key,
            "customer": _clean(row.get(c_name)) if c_name else None,
            "credit_analyst": credit,
            "dispute_analyst": (_clean(row.get(c_disp)) if c_disp else None) or credit,
            "email": _clean(row.get(c_email)) if c_email else None,
        }
    return out


def _clean(v: object) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() in ("nan", "none"):
        return None
    return s


def _clean_key(v: object) -> str | None:
    s = _clean(v)
    if s is None:
        return None
    if s.endswith(".0") and s[:-2].isdigit():  # pandas read a customer number as a float
        s = s[:-2]
    return s


# ---------------------------------------------------------------- snapshot parsing
def _as_of_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def _norm_name(s) -> str:
    """Fold a column header for tolerant matching: drop BOM/nbsp, collapse whitespace, casefold.
    Daily ERP exports drift on exactly these — 'Amount in USD ' vs 'Amount In USD'."""
    s = str(s).replace("﻿", "").replace("\xa0", " ")
    return " ".join(s.split()).casefold()


def _resolve_col_name(df: pd.DataFrame, name) -> str | None:
    """The real column in *this* file that the mapped ``name`` refers to, matching exactly first,
    then by folded header, so minor header drift between days doesn't lose the column."""
    if name is None:
        return None
    if name in df.columns:
        return name
    target = _norm_name(name)
    for c in df.columns:
        if _norm_name(c) == target:
            return c
    return None


def _col(df: pd.DataFrame, mapping: dict, role: str) -> pd.Series | None:
    name = _resolve_col_name(df, mapping.get(role))
    return df[name] if name is not None else None


def _refind_amount(df: pd.DataFrame, mapping: dict) -> str | None:
    """Last-resort amount column for a file whose header was renamed outright (not just reskinned):
    the mostly-numeric column whose header shares the most words with the mapped amount name."""
    want = mapping.get("amount")
    if not want:
        return None
    want_tokens = set(_norm_name(want).split())
    best, best_score = None, 0
    for c in df.columns:
        score = len(want_tokens & set(_norm_name(c).split()))
        if score > best_score and _num(df[c]).notna().mean() > 0.6:
            best, best_score = c, score
    return best


def _overdue_mask(df: pd.DataFrame, mapping: dict, as_of: str, notes: list[str]) -> pd.Series:
    flag = _col(df, mapping, "overdue_flag")
    if flag is not None:
        t = flag.astype(str).str.strip().str.casefold()
        return t.str.contains("overdue") | t.str.contains("past")
    days = _col(df, mapping, "days")
    if days is not None:
        return _num(days).fillna(0) > 0
    bucket = _col(df, mapping, "aging_bucket")
    if bucket is not None:
        return bucket.map(lambda b: bool((br := bucket_range(str(b))) and (br[0] or 0) >= 1))
    due = _col(df, mapping, "due_date")
    aod = _as_of_date(as_of)
    if due is not None and aod:
        d = _dates(due)
        return d.notna() & (d.dt.date < aod)
    if not notes:
        notes.append("No aging column mapped — the whole book is treated as current. Map the Overdue/Current "
                     "flag, aging bucket, days delinquent or net due date to split current vs past due.")
    return pd.Series(False, index=df.index)


_ROLE_DIMS = ("analyst", "region", "plant", "bu", "product_group", "country", "customer_group", "team", "leader")


def parse_snapshot(df: pd.DataFrame, mapping: dict, analyst_map: dict | None, as_of: str) -> tuple[pd.DataFrame, list[str]]:
    """One AR report -> a tidy per-row frame: key, dims, open/cur/past, item type."""
    notes: list[str] = []
    n = len(df)
    amount = _col(df, mapping, "amount")
    if amount is None:
        raise ValueError("Map the open-amount column (e.g. 'Amount in USD') so the app can value the book.")
    open_amt = _num(amount).fillna(0.0)
    overdue = _overdue_mask(df, mapping, as_of, notes)
    past = open_amt.where(overdue, 0.0)
    cur = open_amt.where(~overdue, 0.0)

    cust_no = _key_text(_col(df, mapping, "customer_no")) if _col(df, mapping, "customer_no") is not None else pd.Series([""] * n, index=df.index)
    cust_name = _key_text(_col(df, mapping, "customer")) if _col(df, mapping, "customer") is not None else cust_no
    doc_no = _key_text(_col(df, mapping, "document_no")) if _col(df, mapping, "document_no") is not None else None

    data = {"customer_no": cust_no, "customer": cust_name, "open": open_amt, "cur": cur, "past": past,
            "type": classify(df, mapping)}
    for dim in _ROLE_DIMS:
        col = _col(df, mapping, dim)
        data[dim] = _key_text(col).replace("(blank)", _BLANK) if col is not None else pd.Series([_BLANK] * n, index=df.index)
    ab = _col(df, mapping, "aging_bucket")
    if ab is not None:
        data["aging_bucket"] = _key_text(ab).replace("(blank)", _BLANK)
    else:  # no bucket column mapped — fall back to a two-bucket split from the overdue test
        data["aging_bucket"] = overdue.map({True: "Past due", False: "Current"})
    # customer dimension = name (fall back to number)
    data["customer"] = data["customer"].replace("(blank)", _BLANK)

    frame = pd.DataFrame(data, index=df.index)
    # The row key for day-on-day matching: document number, else customer+running index.
    frame["key"] = doc_no if doc_no is not None else (cust_no + ":" + df.groupby(cust_no.values).cumcount().astype(str))
    frame = frame[frame["open"].abs() > 0.004].copy()

    # Analyst mapping join (authoritative credit/dispute analyst by customer number).
    amap = analyst_map or {}
    if amap:
        credit = frame["customer_no"].map(lambda c: (amap.get(c) or {}).get("credit_analyst"))
        disp = frame["customer_no"].map(lambda c: (amap.get(c) or {}).get("dispute_analyst"))
    else:
        credit = pd.Series([None] * len(frame), index=frame.index)
        disp = pd.Series([None] * len(frame), index=frame.index)
    report_owner = frame["analyst"] if "analyst" in frame else pd.Series([_BLANK] * len(frame), index=frame.index)
    frame["credit_analyst"] = credit.fillna(report_owner).replace("", _BLANK).fillna(_BLANK)
    frame["dispute_analyst"] = disp.fillna(frame["credit_analyst"]).replace("", _BLANK).fillna(_BLANK)
    frame["customer"] = frame["customer"].where(frame["customer"] != _BLANK, frame["customer_no"]).replace("", _BLANK)
    return frame, notes


# ---------------------------------------------------------------- aging buckets
_DIM_KEYS = [d["key"] for d in DIMENSIONS] + ["customer_no"]


def _is_current_bucket(label: str) -> bool:
    s = str(label).strip().lower()
    if s.startswith("current") or "future" in s or s in ("", _BLANK.lower()):
        return True
    br = bucket_range(str(label))
    return bool(br and (br[0] is None or br[0] < 1))


def order_buckets(labels) -> list[str]:
    def key(label):
        if _is_current_bucket(label):
            return (-1, 0)
        br = bucket_range(str(label))
        return (0, br[0]) if br and br[0] is not None else (1, str(label))
    return sorted({str(x) for x in labels}, key=key)


# ---------------------------------------------------------------- daily flows (collected / resolved)
def _keyed_open(frame: pd.DataFrame, types: set[str] | None) -> pd.Series:
    """Per-key open balance for the selected item types (used as the 'today' side of a diff)."""
    sel = frame if types is None else frame[frame["type"].isin(types)]
    if not len(sel):
        return pd.Series(dtype=float, name="open")
    return sel.groupby("key")["open"].sum()


def _collected_detail(prior: pd.DataFrame, cur_open: pd.Series, coll_types: set[str] | None) -> pd.DataFrame:
    """Per-key collection (drop in the invoice book) carrying the prior day's bucket and every dimension,
    so collections can be rolled up by analyst, region, … and split by aging bucket."""
    pri_inv = prior if coll_types is None else prior[prior["type"].isin(coll_types)]
    if not len(pri_inv):
        return pd.DataFrame(columns=["collected", "bucket", *_DIM_KEYS])
    firsts = pri_inv.sort_values("open", ascending=False).groupby("key").first()
    g = pri_inv.groupby("key")["open"].sum().to_frame("was")
    g["now"] = cur_open.reindex(g.index).fillna(0.0) if len(cur_open) else 0.0
    g["collected"] = (g["was"] - g["now"]).clip(lower=0.0)
    g["bucket"] = firsts["aging_bucket"].reindex(g.index)
    for dim in _DIM_KEYS:
        g[dim] = firsts[dim].reindex(g.index) if dim in firsts.columns else _BLANK
    return g[g["collected"] > 0.004].reset_index(drop=True)


def _resolved_detail(prior: pd.DataFrame, cur_open: pd.Series) -> pd.DataFrame:
    """Per-key drop in the open-deduction book (deductions resolved), carrying every dimension."""
    ded = prior[prior["type"] == "deduction"]
    if not len(ded):
        return pd.DataFrame(columns=["resolved", *_DIM_KEYS])
    firsts = ded.groupby("key").first()
    g = ded.groupby("key")["open"].apply(lambda s: s.abs().sum()).to_frame("was")
    g["now"] = cur_open.reindex(g.index).abs().fillna(0.0) if len(cur_open) else 0.0
    g["resolved"] = (g["was"] - g["now"]).clip(lower=0.0)
    for dim in _DIM_KEYS:
        g[dim] = firsts[dim].reindex(g.index) if dim in firsts.columns else _BLANK
    return g[g["resolved"] > 0.004].reset_index(drop=True)


# ---------------------------------------------------------------- aggregation
def _apply_filters(frame: pd.DataFrame, filters: list[dict] | None) -> pd.DataFrame:
    if not filters:
        return frame
    for f in filters:
        col, op, val = f.get("column"), str(f.get("op", "in")), f.get("value")
        if col not in frame.columns:
            continue
        s = frame[col].astype(str)
        if op == "not in":
            vals = {str(x) for x in (val if isinstance(val, list) else [val])}
            frame = frame[~s.isin(vals)]
        elif op == "contains":
            frame = frame[s.str.contains(str(val), case=False, na=False)]
        else:  # default: in
            vals = {str(x) for x in (val if isinstance(val, list) else [val])}
            frame = frame[s.isin(vals)]
    return frame


def aggregate(today: pd.DataFrame, detail: pd.DataFrame, resolved_detail: pd.DataFrame,
              dimension: str, coll_types: set[str] | None, filters: list[dict] | None = None,
              top_n: int | None = None, baseline: dict | None = None, want_buckets: bool = False) -> list[dict]:
    """Per-dimension AR metrics for one day. Stock from today; flows attributed by the prior day's dim/bucket."""
    today = _apply_filters(today, filters)
    detail = _apply_filters(detail, filters)
    resolved_detail = _apply_filters(resolved_detail, filters)
    inv = today if coll_types is None else today[today["type"].isin(coll_types)]
    ded = today[today["type"] == "deduction"]
    cre = today[today["type"] == "credit"]
    if dimension not in today.columns:
        dimension = "credit_analyst"

    g_open = inv.groupby(dimension).agg(open=("open", "sum"), cur=("cur", "sum"), past=("past", "sum"),
                                        accounts=("key", "nunique"), customers=("customer_no", "nunique"))
    g_ded = ded.assign(a=ded["open"].abs()).groupby(dimension)["a"].sum()
    g_cre = cre.assign(a=cre["open"].abs()).groupby(dimension)["a"].sum()

    if len(detail):
        d = detail.copy()
        d["_cur"] = d["bucket"].map(_is_current_bucket)
        f_coll = d.groupby(dimension)["collected"].sum()
        f_cur = d[d["_cur"]].groupby(dimension)["collected"].sum()
        bucket_by_dim = d.groupby([dimension, "bucket"])["collected"].sum() if want_buckets else None
    else:
        f_coll = f_cur = pd.Series(dtype=float)
        bucket_by_dim = None
    f_res = resolved_detail.groupby(dimension)["resolved"].sum() if len(resolved_detail) else pd.Series(dtype=float)

    names = sorted(set(g_open.index) | set(g_ded.index) | set(f_coll.index) | set(f_res.index))
    base = baseline or DEFAULT_BASELINE
    basis = base.get("basis", "past_due")
    basis = basis if basis in ("open", "past_due") else "past_due"
    pct = float(base.get("pct") or 0)
    overrides = base.get("overrides") or {}
    rows = []
    for name in names:
        openv = float(g_open["open"].get(name, 0.0)) if name in g_open.index else 0.0
        pastv = float(g_open["past"].get(name, 0.0)) if name in g_open.index else 0.0
        coll = float(f_coll.get(name, 0.0))
        coll_cur = float(f_cur.get(name, 0.0))
        row = {
            "name": name, "open": openv, "current": float(g_open["cur"].get(name, 0.0)) if name in g_open.index else 0.0,
            "past_due": pastv, "pastdue_pct": (pastv / openv if openv > 0 else None),
            "accounts": int(g_open["accounts"].get(name, 0)) if name in g_open.index else 0,
            "customers": int(g_open["customers"].get(name, 0)) if name in g_open.index else 0,
            "collected": coll, "collected_current": coll_cur, "collected_pastdue": coll - coll_cur,
            "deductions": float(g_ded.get(name, 0.0)), "credits": float(g_cre.get(name, 0.0)),
            "deductions_resolved": float(f_res.get(name, 0.0)) if len(f_res) else 0.0,
        }
        ov = overrides.get(name)
        target = float(ov) if ov not in (None, "") else (pastv if basis == "past_due" else openv) * pct
        row["target"] = target
        row["attainment"] = (coll / target) if target > 0 else None
        if want_buckets and bucket_by_dim is not None and name in bucket_by_dim.index.get_level_values(0):
            row["collected_by_bucket"] = {str(b): float(v) for b, v in bucket_by_dim[name].items() if v > 0.004}
        rows.append(row)
    rows.sort(key=lambda r: -r["open"])
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    return rows[:top_n] if top_n else rows


def _totals(rows: list[dict]) -> dict:
    openv = sum(r["open"] for r in rows)
    past = sum(r["past_due"] for r in rows)
    coll = sum(r["collected"] for r in rows)
    target = sum(r.get("target", 0) or 0 for r in rows)
    by_bucket: dict[str, float] = {}
    for r in rows:
        for b, v in (r.get("collected_by_bucket") or {}).items():
            by_bucket[b] = by_bucket.get(b, 0.0) + v
    return {
        "open": openv, "current": sum(r["current"] for r in rows), "past_due": past,
        "pastdue_pct": (past / openv if openv > 0 else None),
        "collected": coll, "collected_pastdue": sum(r["collected_pastdue"] for r in rows),
        "collected_current": sum(r["collected_current"] for r in rows),
        "deductions": sum(r["deductions"] for r in rows), "credits": sum(r["credits"] for r in rows),
        "deductions_resolved": sum(r["deductions_resolved"] for r in rows),
        "accounts": sum(r["accounts"] for r in rows), "customers": sum(r["customers"] for r in rows),
        "target": target, "attainment": (coll / target if target > 0 else None),
        "collected_by_bucket": by_bucket, "groups": len(rows),
    }


def _aging(today: pd.DataFrame, mapping: dict, coll_types: set[str] | None) -> list[dict]:
    inv = today if coll_types is None else today[today["type"].isin(coll_types)]
    if mapping.get("aging_bucket") and "aging_bucket" in inv.columns:
        g = inv.groupby("aging_bucket")["open"].sum()

        def order(label: str) -> tuple:
            br = bucket_range(str(label))
            return (0, br[0] if br and br[0] is not None else -1) if br else (1, str(label))

        return [{"label": str(k), "amount": float(v)} for k, v in sorted(g.items(), key=lambda kv: order(kv[0]))
                if abs(v) > 0.004]
    return [{"label": "Current", "amount": float(inv["cur"].sum())},
            {"label": "Past due", "amount": float(inv["past"].sum())}]


def _trend(by_day: dict[str, dict], dates: list[str], as_of: str) -> dict:
    end = _as_of_date(as_of)
    lo = end - timedelta(days=29) if end else None
    pts = []
    for d in dates:
        dd = _as_of_date(d)
        if lo and dd and not (lo <= dd <= end):
            continue
        t = by_day[d]
        pts.append({"date": d, "open": t["open"], "past_due": t["past_due"], "collected": t["collected"],
                    "target": t.get("target", 0.0), "attainment": t.get("attainment"),
                    "deductions_resolved": t.get("deductions_resolved", 0.0),
                    "by_bucket": t.get("collected_by_bucket", {})})
    return {"id": "trend", "title": "AR and collections by day", "points": pts}


def filter_options(frame: pd.DataFrame, limit: int = 40) -> list[dict]:
    """Distinct values per dimension for the filter bar."""
    out = []
    for d in DIMENSIONS:
        k = d["key"]
        if k not in frame.columns:
            continue
        vc = frame[k].value_counts()
        if len(vc) <= 1:
            continue
        out.append({"key": k, "label": d["label"],
                    "values": [{"value": str(v), "count": int(c)} for v, c in vc.head(limit).items()],
                    "total": int(len(vc))})
    return out


def preview(frame: pd.DataFrame, mapping: dict) -> dict:
    labels = dict(TYPE_LABEL)
    for r in (mapping.get("rules") or []):
        if r.get("type"):
            labels.setdefault(r["type"], r.get("label") or r["type"])
    coll = collectible_set(mapping)
    rows = []
    for t, grp in frame.groupby("type"):
        rows.append({"type": t, "label": labels.get(t, str(t)), "rows": int(len(grp)),
                     "amount": float(grp["open"].sum()), "collectible": coll is None or t in coll})
    rows.sort(key=lambda r: -abs(r["amount"]))
    return {"types": rows, "collectible": None if coll is None else sorted(coll), "total_rows": int(len(frame))}


def reconciliation(today: pd.DataFrame, mapping: dict) -> dict:
    """Tie Total AR back to the raw amount column, so a user who sums the column in Excel can see
    exactly where every dollar went. ``amount_total`` = the signed sum of every row (what a plain
    column SUM gives); ``book`` = the invoice/collectible rows only (= Total AR). The two differ by
    the non-book types (credit memos, deductions, payments), which keep their sign so they bridge."""
    labels = dict(TYPE_LABEL)
    for r in (mapping.get("rules") or []):
        if r.get("type"):
            labels.setdefault(r["type"], r.get("label") or r["type"])
    coll = collectible_set(mapping)
    g = today.groupby("type")["open"].agg(amount="sum", rows="count")
    types = []
    for t, row in g.iterrows():
        types.append({"type": str(t), "label": labels.get(t, str(t)), "amount": float(row["amount"]),
                      "rows": int(row["rows"]), "in_book": coll is None or t in coll})
    types.sort(key=lambda x: (not x["in_book"], -abs(x["amount"])))
    book = sum(x["amount"] for x in types if x["in_book"])
    return {"amount_total": float(today["open"].sum()), "book": float(book),
            "types": types, "total_rows": int(len(today))}


# ---------------------------------------------------------------- the report
_EMPTY_DETAIL = pd.DataFrame(columns=["collected", "bucket", *_DIM_KEYS])
_EMPTY_RES = pd.DataFrame(columns=["resolved", *_DIM_KEYS])


def _prepare(snapshots: list[tuple[str, pd.DataFrame]], mapping: dict, analyst_map: dict | None):
    """Parse every snapshot and derive the per-day collected/resolved detail frames."""
    snaps = sorted(snapshots, key=lambda x: x[0])
    if not snaps:
        raise ValueError("No snapshots to report on.")
    parsed: dict[str, pd.DataFrame] = {}
    notes: list[str] = []
    for d, df in snaps:
        try:
            frame, n = parse_snapshot(df, mapping, analyst_map, d)
        except ValueError:
            # This day's export can't be valued with the shared mapping (its amount header drifted).
            # Try to re-find the amount column just for this file; if that fails too, skip the day
            # with a note rather than blanking the whole dashboard.
            alt = _refind_amount(df, mapping)
            frame = None
            if alt:
                try:
                    frame, n = parse_snapshot(df, {**mapping, "amount": alt}, analyst_map, d)
                    n = [*n, f"{d}: read the amount from '{alt}' — its header differed from your other files."]
                except ValueError:
                    frame = None
            if frame is None:
                notes.append(f"{d}: skipped — couldn't find the open-item amount column in this file.")
                continue
        parsed[d] = frame
        for msg in n:
            if msg not in notes:
                notes.append(msg)
    if not parsed:
        raise ValueError("Map the open-amount column (e.g. 'Amount in USD') so the app can value the book.")
    dates = sorted(parsed)
    coll_types = collectible_set(mapping)
    inv_open = {d: _keyed_open(parsed[d], coll_types) for d in dates}
    ded_open = {d: _keyed_open(parsed[d][parsed[d]["type"] == "deduction"], None) for d in dates}
    detail_by_day: dict[str, pd.DataFrame] = {dates[0]: _EMPTY_DETAIL}
    resolved_by_day: dict[str, pd.DataFrame] = {dates[0]: _EMPTY_RES}
    for i in range(1, len(dates)):
        detail_by_day[dates[i]] = _collected_detail(parsed[dates[i - 1]], inv_open[dates[i]], coll_types)
        resolved_by_day[dates[i]] = _resolved_detail(parsed[dates[i - 1]], ded_open[dates[i]])
    buckets = order_buckets(pd.concat([parsed[d]["aging_bucket"] for d in dates], ignore_index=True)) \
        if any("aging_bucket" in parsed[d].columns for d in dates) else []
    return dates, parsed, coll_types, detail_by_day, resolved_by_day, buckets, notes


def run(snapshots: list[tuple[str, pd.DataFrame]], mapping: dict, analyst_map: dict | None = None,
        as_of: str | None = None, dimension: str = "credit_analyst", filters: list[dict] | None = None,
        top_n: int | None = None, baseline: dict | None = None, prepared: tuple | None = None) -> dict:
    """Build the AR dashboard payload for one day, grouped by ``dimension``.

    ``prepared`` is the cached output of :func:`_prepare`; pass it to skip re-parsing every
    snapshot on each report build (dimension switch, filter, day-step, …)."""
    dates, parsed, coll_types, detail_by_day, resolved_by_day, buckets, notes = prepared or _prepare(snapshots, mapping, analyst_map)
    as_of = as_of or dates[-1]
    if as_of not in dates:
        raise ValueError(f"No snapshot for {as_of}.")
    idx = dates.index(as_of)
    baseline = baseline or DEFAULT_BASELINE
    if dimension not in {d["key"] for d in DIMENSIONS}:
        dimension = "credit_analyst"

    today = parsed[as_of]
    detail = detail_by_day[as_of]
    resolved = resolved_by_day[as_of]
    rows = aggregate(today, detail, resolved, dimension, coll_types, filters, top_n, baseline, want_buckets=True)
    team = _totals(aggregate(today, detail, resolved, dimension, coll_types, filters, None, baseline, want_buckets=True))

    # Per-day team totals for the trend (respecting filters).
    by_day: dict[str, dict] = {}
    for d in dates:
        by_day[d] = _totals(aggregate(parsed[d], detail_by_day[d], resolved_by_day[d], dimension,
                                      coll_types, filters, None, baseline, want_buckets=True))

    today_f = _apply_filters(today, filters)
    customers = aggregate(today, detail, resolved, "customer", coll_types, filters, None, baseline)
    return {
        "kind": "ar", "as_of": as_of, "dimension": dimension, "dimensions": DIMENSIONS,
        "dim_label": DIM_LABEL.get(dimension, dimension), "buckets": buckets, "baseline": baseline,
        "rows": rows, "team": team, "customers": customers[:50],
        "aging": _aging(today_f, mapping, coll_types), "trend": _trend(by_day, dates, as_of),
        "reconciliation": reconciliation(today_f, mapping),
        "collected_by_bucket": _bucket_series(team), "prior": dates[idx - 1] if idx > 0 else None,
        "filter_options": filter_options(today_f), "active_filters": filters or [],
        "periods": dates, "has_prior": idx > 0, "notes": notes,
        "mapping_applied": bool(analyst_map),
    }


def _bucket_series(team: dict) -> list[dict]:
    by = team.get("collected_by_bucket") or {}
    return [{"label": b, "amount": by[b]} for b in order_buckets(by.keys())]


def _present_dims(frame: pd.DataFrame) -> list[dict]:
    """Dimensions that actually vary in this book (more than one distinct value) — worth a chart."""
    out = []
    for d in DIMENSIONS:
        k = d["key"]
        if k in frame.columns and frame[k].nunique(dropna=True) > 1:
            out.append(d)
    return out


def explore(snapshots: list[tuple[str, pd.DataFrame]], mapping: dict, analyst_map: dict | None = None,
            as_of: str | None = None, compare: str | None = None, filters: list[dict] | None = None,
            baseline: dict | None = None, top: int = 10, prepared: tuple | None = None) -> dict:
    """Every-aspect view: for each dimension present in the book, the full measure set per group,
    plus (optionally) each group's values on a ``compare`` day so the UI can chart day-over-day
    movement. One prepared pass covers every dimension — this is the comparison a static BI extract
    of the same daily snapshots cannot do, because collected/resolved need the keyed day-on-day diff."""
    dates, parsed, coll_types, detail_by_day, resolved_by_day, buckets, notes = prepared or _prepare(snapshots, mapping, analyst_map)
    as_of = as_of or dates[-1]
    if as_of not in dates:
        raise ValueError(f"No snapshot for {as_of}.")
    idx = dates.index(as_of)
    if compare is not None and compare not in dates:
        compare = None
    if compare is None and idx > 0:
        compare = dates[idx - 1]
    baseline = baseline or DEFAULT_BASELINE

    today = _apply_filters(parsed[as_of], filters)
    dims_present = _present_dims(today)

    def rows_for(day: str, dim: str) -> list[dict]:
        return aggregate(parsed[day], detail_by_day[day], resolved_by_day[day], dim,
                         coll_types, filters, None, baseline, want_buckets=False)

    dim_blocks = []
    for d in dims_present:
        k = d["key"]
        rows = rows_for(as_of, k)
        if compare:
            prev = {r["name"]: r for r in rows_for(compare, k)}
            for r in rows:
                p = prev.get(r["name"])
                r["prev"] = {m: (float(p[m]) if p and p.get(m) is not None else 0.0) for m in _MEASURE_KEYS if m != "attainment"}
        dim_blocks.append({
            "key": k, "label": d["label"], "groups": len(rows),
            "rows": rows[:top], "all_rows": rows if len(rows) <= top else rows[:top],
            "total": _totals(aggregate(parsed[as_of], detail_by_day[as_of], resolved_by_day[as_of],
                                       k, coll_types, filters, None, baseline, want_buckets=True)),
        })

    team = _totals(aggregate(today, detail_by_day[as_of], resolved_by_day[as_of], "credit_analyst",
                             coll_types, filters, None, baseline, want_buckets=True))
    by_day: dict[str, dict] = {}
    for dd in dates:
        by_day[dd] = _totals(aggregate(parsed[dd], detail_by_day[dd], resolved_by_day[dd], "credit_analyst",
                                       coll_types, filters, None, baseline, want_buckets=True))
    return {
        "kind": "explore", "as_of": as_of, "compare": compare, "periods": dates,
        "measures": MEASURES, "dimensions": dim_blocks, "team": team,
        "aging": _aging(today, mapping, coll_types), "trend": _trend(by_day, dates, as_of),
        "collected_by_bucket": _bucket_series(team), "buckets": buckets,
        "filter_options": filter_options(today), "active_filters": filters or [],
        "has_prior": idx > 0, "notes": notes,
    }


def analyst_report(snapshots: list[tuple[str, pd.DataFrame]], mapping: dict, analyst_map: dict | None,
                   dimension: str, name: str, as_of: str | None = None, baseline: dict | None = None,
                   prepared: tuple | None = None) -> dict:
    """Deep-dive one member of a dimension (e.g. one analyst): daily collections by aging bucket,
    attainment vs target over time, their aging today and their customers."""
    dates, parsed, coll_types, detail_by_day, resolved_by_day, buckets, _ = prepared or _prepare(snapshots, mapping, analyst_map)
    as_of = as_of or dates[-1]
    if as_of not in dates:
        raise ValueError(f"No snapshot for {as_of}.")
    if dimension not in {d["key"] for d in DIMENSIONS}:
        dimension = "credit_analyst"
    baseline = baseline or DEFAULT_BASELINE
    flt = [{"column": dimension, "op": "in", "value": [name]}]

    # Daily collection split by aging bucket + attainment vs that day's target.
    daily = []
    for d in dates:
        rows = aggregate(parsed[d], detail_by_day[d], resolved_by_day[d], dimension, coll_types, flt,
                         None, baseline, want_buckets=True)
        row = next((r for r in rows if r["name"] == name), None)
        pt = {"date": d, "collected": 0.0, "target": 0.0, "attainment": None, "by_bucket": {}}
        if row:
            pt.update({"collected": row["collected"], "target": row.get("target", 0.0),
                       "attainment": row.get("attainment"), "by_bucket": row.get("collected_by_bucket", {}),
                       "open": row["open"], "past_due": row["past_due"]})
        daily.append(pt)

    today = parsed[as_of]
    rows_today = aggregate(today, detail_by_day[as_of], resolved_by_day[as_of], dimension, coll_types,
                           flt, None, baseline, want_buckets=True)
    summary = next((r for r in rows_today if r["name"] == name), None) or {"name": name}
    today_f = today[today[dimension] == name] if dimension in today.columns else today.iloc[0:0]
    customers = aggregate(today, detail_by_day[as_of], resolved_by_day[as_of], "customer", coll_types,
                          flt, None, baseline)
    return {
        "name": name, "dimension": dimension, "dim_label": DIM_LABEL.get(dimension, dimension),
        "as_of": as_of, "buckets": buckets, "summary": summary, "daily": daily,
        "aging": _aging(today_f, mapping, coll_types), "customers": customers[:50],
        "periods": dates, "baseline": baseline,
    }


# ---------------------------------------------------------------- exports
_METRIC_COLS = [
    ("name", "name"), ("open", "Total AR"), ("current", "Current"), ("past_due", "Past due"),
    ("pastdue_pct", "Past due %"), ("collected", "Collected"), ("collected_pastdue", "Collected (past due)"),
    ("deductions", "Deductions open"), ("deductions_resolved", "Deductions resolved"),
    ("credits", "Credit memos"), ("accounts", "Open items"), ("customers", "Customers"),
]


def to_excel(report: dict, company: str = "") -> bytes:
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    head_fill = PatternFill("solid", fgColor="1F3A5F")
    head_font = Font(color="FFFFFF", bold=True)
    bold = Font(bold=True)
    dim_label = report.get("dim_label", report.get("dimension", "Group"))

    def sheet(ws, title, rows):
        ws.title = title
        ws.append([title])
        ws["A1"].font = Font(bold=True, size=13)
        hdr = [lbl if key != "name" else dim_label for key, lbl in _METRIC_COLS]
        ws.append(hdr)
        for cell in ws[2]:
            cell.fill, cell.font, cell.alignment = head_fill, head_font, Alignment(horizontal="center")
        for r in rows:
            ws.append([
                r.get("name"), r.get("open", 0), r.get("current", 0), r.get("past_due", 0),
                (round(r["pastdue_pct"], 4) if r.get("pastdue_pct") is not None else None),
                r.get("collected", 0), r.get("collected_pastdue", 0), r.get("deductions", 0),
                r.get("deductions_resolved", 0), r.get("credits", 0), r.get("accounts", 0), r.get("customers", 0),
            ])
        for i, (key, _lbl) in enumerate(_METRIC_COLS, 1):
            col = get_column_letter(i)
            ws.column_dimensions[col].width = 22 if key == "name" else 15
            if key == "pastdue_pct":
                for cell in ws[col][2:]:
                    cell.number_format = "0.0%"
            elif key not in ("name", "accounts", "customers"):
                for cell in ws[col][2:]:
                    cell.number_format = "#,##0"

    sheet(wb.active, f"AR by {dim_label.lower()}", report.get("rows", []))
    team = report.get("team", {})
    last = wb.active.max_row + 2
    wb.active.cell(last, 1, "Team total").font = bold
    wb.active.cell(last, 2, team.get("open", 0)).number_format = "#,##0"
    if report.get("customers"):
        sheet(wb.create_sheet(), "Top customers", report["customers"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def to_html(report: dict, company: str = "") -> str:
    cur = (report.get("workspace") or {}).get("currency", "USD")
    dim_label = report.get("dim_label", "Group")

    def m(v):
        return money(v, cur) if isinstance(v, (int, float)) else ""

    def pct(v):
        return f"{v * 100:.1f}%" if isinstance(v, (int, float)) else "—"

    head = "".join(f"<th>{lbl if key != 'name' else dim_label}</th>" for key, lbl in _METRIC_COLS)
    body = []
    for r in report.get("rows", []):
        body.append(
            "<tr><td class=l>{name}</td><td>{open}</td><td>{cur}</td><td>{past}</td><td>{pp}</td>"
            "<td>{coll}</td><td>{cpd}</td><td>{ded}</td><td>{dr}</td><td>{cr}</td><td>{ac}</td><td>{cu}</td></tr>".format(
                name=r.get("name", ""), open=m(r.get("open")), cur=m(r.get("current")), past=m(r.get("past_due")),
                pp=pct(r.get("pastdue_pct")), coll=m(r.get("collected")), cpd=m(r.get("collected_pastdue")),
                ded=m(r.get("deductions")), dr=m(r.get("deductions_resolved")), cr=m(r.get("credits")),
                ac=r.get("accounts", 0), cu=r.get("customers", 0)))
    title = company or (report.get("workspace") or {}).get("company_name", "CloseLoop AR")
    team = report.get("team") or {}
    css = (
        "body{font:14px system-ui,sans-serif;margin:32px;color:#1a2433}"
        "h1{font-size:20px}table{border-collapse:collapse;width:100%;margin-top:12px}"
        "th,td{padding:7px 10px;border-bottom:1px solid #e3e8ef;text-align:right;white-space:nowrap}"
        "th{background:#1f3a5f;color:#fff;position:sticky;top:0}td.l,th:first-child{text-align:left}"
        "caption{text-align:left;color:#5b6b82;margin-bottom:6px}")
    return (
        f"<!doctype html><meta charset=utf-8><title>{title}</title><style>{css}</style>"
        f"<h1>{title}</h1><div>AR by {dim_label.lower()} · as of {report.get('as_of', '')}</div>"
        f"<table><caption>Total AR {m(team.get('open'))} · past due {m(team.get('past_due'))}</caption>"
        f"<thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>")

