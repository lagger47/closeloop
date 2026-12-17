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

import html as _html
import io
import re
import threading
from collections import OrderedDict
from collections.abc import Mapping
from datetime import date, datetime, timedelta

import pandas as pd

from . import insights as _insights
from .builder import _dates, _key_text, _num, bucket_range, map_unique, match_column
from .engine import period_label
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
    {"key": "status", "label": "Status / promise-to-pay note",
     "hint": "Free-text collector status like 'Set to pay', 'PTP', 'Promise to pay'"},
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
    {"key": "ptp", "label": "Promised to pay", "money": True},
    {"key": "attainment", "label": "Baseline attainment", "pct": True},
]
_MEASURE_KEYS = [m["key"] for m in MEASURES]

# A "promise to pay" (PTP) is a collector commitment recorded in a free-text status/notes column.
# These are the phrases that mark one; matched case-insensitively as substrings. Overridable per
# workspace via the mapping's "ptp_phrases" (so a team can add their own wording).
DEFAULT_PTP_PHRASES = [
    "set to pay", "promise to pay", "promised to pay", "promise-to-pay", "ptp", "p2p",
    "payment promised", "committed to pay", "will pay", "agreed to pay", "payment arranged",
    "payment plan", "pay on",
]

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
# A deduction with no reason code in the report (not every deduction carries one).
NO_REASON = "No reason given"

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
        "status": ["collection status", "collector status", "ptp status", "ar status", "dunning status",
                   "collector note", "collector comments", "collection notes", "action taken", "status",
                   "comments", "remarks", "notes"],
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
    text = map_unique(df[col], lambda u: u.astype(str).str.strip().str.casefold())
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


_CUR_FUT_RE = re.compile(r"current|future|not\s*(yet\s*)?due|not\s*overdue|within\s*term|undue|to\s*fall|non[-\s]*overdue", re.I)
_PASTDUE_RE = re.compile(r"over\s*due|overdue|past\s*due|past-due|arrear|delinquent|late|dpd|\bpdue\b", re.I)


def _is_pastdue_text(val: object) -> bool:
    """Positively identify a past-due row. Current, future, not-yet-due, blank and any value we
    cannot confidently read as overdue all return False, so they are EXCLUDED from past due —
    management's rule is that current and future never carry a past-due amount."""
    s = _norm_name(val)
    if s in ("", "nan", "none", "(blank)", "0", "0.0"):
        return False
    if _CUR_FUT_RE.search(s):
        return False
    if _PASTDUE_RE.search(s):
        return True
    br = bucket_range(str(val))
    if br and br[0] is not None:
        return br[0] >= 1
    try:
        return float(s.replace(",", "")) > 0
    except ValueError:
        return False


def _looks_like_aging(series: pd.Series) -> bool:
    vals = series.dropna().astype(str).head(300)
    if not len(vals):
        return False
    hits = vals.map(lambda s: bool(_CUR_FUT_RE.search(s)) or bool(_PASTDUE_RE.search(s)) or bool(bucket_range(s)))
    return bool(hits.mean() > 0.6)


def _auto_aging(df: pd.DataFrame) -> tuple[str, str] | None:
    """Find an aging signal the mapping didn't name, so past due is never silently zero."""
    for c in df.columns:
        if _looks_like_aging(df[c]):
            return (c, "flag")
    for c in df.columns:
        if re.search(r"\bday", _norm_name(c)) and _num(df[c]).notna().mean() > 0.6:
            return (c, "days")
    for c in df.columns:
        if re.search(r"due\s*date|due$", _norm_name(c)):
            return (c, "due")
    return None


def _ptp_phrases(mapping: dict) -> list[str]:
    raw = mapping.get("ptp_phrases")
    phrases = [str(p).strip().casefold() for p in raw if str(p).strip()] if isinstance(raw, (list, tuple)) else []
    return phrases or DEFAULT_PTP_PHRASES


def _ptp_mask(df: pd.DataFrame, mapping: dict, status: pd.Series | None) -> pd.Series:
    """Rows whose status/notes text marks a promise to pay (contains any configured PTP phrase)."""
    if status is None:
        return pd.Series(False, index=df.index)
    phrases = [p for p in _ptp_phrases(mapping) if p]
    if not phrases:
        return pd.Series(False, index=df.index)
    pat = "|".join(re.escape(p) for p in phrases)
    # one combined pattern, evaluated once per distinct status text
    return map_unique(status, lambda u: u.astype(str).str.casefold().str.contains(pat, regex=True, na=False)
                      ).astype(bool).reindex(df.index, fill_value=False)


def _overdue_mask(df: pd.DataFrame, mapping: dict, as_of: str, notes: list[str]) -> pd.Series:
    aod = _as_of_date(as_of)
    # An overdue flag or aging bucket: past due is positively identified; current and future are excluded.
    for role in ("overdue_flag", "aging_bucket"):
        col = _col(df, mapping, role)
        if col is not None:
            return map_unique(col, lambda u: u.map(_is_pastdue_text)).astype(bool)
    days = _col(df, mapping, "days")
    if days is not None:
        return _num(days).fillna(0) > 0
    due = _col(df, mapping, "due_date")
    if due is not None and aod:
        d = _dates(due)
        return d.notna() & (d.dt.date < aod)
    # Nothing mapped — discover an aging-like column rather than report every item as current.
    auto = _auto_aging(df)
    if auto is not None:
        col, kind = auto
        if kind == "flag":
            return map_unique(df[col], lambda u: u.map(_is_pastdue_text)).astype(bool)
        if kind == "days":
            return _num(df[col]).fillna(0) > 0
        if kind == "due" and aod:
            d = _dates(df[col])
            return d.notna() & (d.dt.date < aod)
    if not notes:
        notes.append("No aging column found — the whole book is treated as current, so past due shows as zero. "
                     "Map the Overdue/Current flag, Aging bucket, Days past due or Net due date under Columns & rules.")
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

    status_col = _col(df, mapping, "status")
    status = _key_text(status_col) if status_col is not None else None
    ptp = _ptp_mask(df, mapping, status)

    data = {"customer_no": cust_no, "customer": cust_name, "open": open_amt, "cur": cur, "past": past,
            "type": classify(df, mapping),
            "status": status if status is not None else pd.Series([""] * n, index=df.index),
            # promised-to-pay amount = the open balance on rows a collector flagged as a promise
            "ptp": open_amt.where(ptp, 0.0)}
    for dim in _ROLE_DIMS:
        col = _col(df, mapping, dim)
        data[dim] = _key_text(col).replace("(blank)", _BLANK) if col is not None else pd.Series([_BLANK] * n, index=df.index)
    # Deduction reason / category (optional column): blanks stay visible as "No reason given".
    rc = _col(df, mapping, "reason_code")
    reason = _key_text(rc).fillna("") if rc is not None else pd.Series([""] * n, index=df.index)
    data["deduction_reason"] = reason.astype(str).str.strip().replace(
        {"": NO_REASON, "nan": NO_REASON, "None": NO_REASON, "(blank)": NO_REASON, _BLANK: NO_REASON})
    ab = _col(df, mapping, "aging_bucket")
    if ab is not None:
        data["aging_bucket"] = _key_text(ab).replace("(blank)", _BLANK)
    else:  # no bucket column mapped — fall back to a two-bucket split from the overdue test
        data["aging_bucket"] = overdue.map({True: "Past due", False: "Current"})
    # customer dimension = name (fall back to number)
    data["customer"] = data["customer"].replace("(blank)", _BLANK)
    # Due date per item, so a collection can be timed against it (paid early / on time / late).
    due_col, days_col, aod = _col(df, mapping, "due_date"), _col(df, mapping, "days"), _as_of_date(as_of)
    if due_col is not None:
        data["due"] = _dates(due_col)
    elif days_col is not None and aod is not None:
        data["due"] = pd.Timestamp(aod) - pd.to_timedelta(_num(days_col).fillna(0), unit="D")

    frame = pd.DataFrame(data, index=df.index)
    # The row key for day-on-day matching: document number, else customer+running index.
    frame["key"] = doc_no if doc_no is not None else (cust_no + ":" + df.groupby(cust_no.values).cumcount().astype(str))
    frame = frame[frame["open"].abs() > 0.004].copy()

    # Analyst mapping join (authoritative credit/dispute analyst by customer number).
    amap = analyst_map or {}
    if amap:
        credit = map_unique(frame["customer_no"],
                            lambda u: u.map(lambda c: (amap.get(c) or {}).get("credit_analyst")).astype(object))
        disp = map_unique(frame["customer_no"],
                          lambda u: u.map(lambda c: (amap.get(c) or {}).get("dispute_analyst")).astype(object))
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


# How a collection relates to its due date. The bucket alone can't say this when uploads are days
# apart: an invoice "not yet due" on the last upload may have fallen due, and been paid on time, since.
TIMING = [
    ("late", "Paid from past due", "was already past due on the previous upload"),
    ("on_time", "Paid on time (fell due)", "not yet due on the previous upload, due by this one — paid on or around its due date"),
    ("early", "Paid early", "still not due on the day it dropped off the report"),
    ("not_due", "Not yet due (no due date)", "map the Net due date (or Days past due) column to split this into on time vs early"),
]
TIMING_LABEL = {k: lbl for k, lbl, _n in TIMING}


def _collected_detail(prior: pd.DataFrame, cur_open: pd.Series, coll_types: set[str] | None,
                      cur_date: str | None = None) -> pd.DataFrame:
    """Per-key collection (drop in the invoice book) carrying the prior day's bucket and every dimension,
    so collections can be rolled up by analyst, region, … and split by aging bucket."""
    pri_inv = prior if coll_types is None else prior[prior["type"].isin(coll_types)]
    if not len(pri_inv):
        return pd.DataFrame(columns=["collected", "bucket", "timing", "on_promise", *_DIM_KEYS])
    firsts = pri_inv.sort_values("open", ascending=False).groupby("key").first()
    g = pri_inv.groupby("key")["open"].sum().to_frame("was")
    g["now"] = cur_open.reindex(g.index).fillna(0.0) if len(cur_open) else 0.0
    g["collected"] = (g["was"] - g["now"]).clip(lower=0.0)
    g["bucket"] = firsts["aging_bucket"].reindex(g.index)
    # cash that arrived on an item the customer had promised to pay (PTP on the previous upload)
    g["on_promise"] = ((pri_inv.groupby("key")["ptp"].sum().reindex(g.index).fillna(0.0) > 0)
                       if "ptp" in pri_inv.columns else False)
    for dim in _DIM_KEYS:
        g[dim] = firsts[dim].reindex(g.index) if dim in firsts.columns else _BLANK
    g = g[g["collected"] > 0.004]
    late = map_unique(g["bucket"].astype(str), lambda u: ~u.map(_is_current_bucket).astype(bool)).astype(bool)
    timing = pd.Series("not_due", index=g.index, dtype=object)
    cd = _as_of_date(cur_date) if cur_date else None
    if "due" in firsts.columns and cd is not None:
        due = pd.to_datetime(firsts["due"].reindex(g.index), errors="coerce")
        known = due.notna()
        fell_due = known & (due <= pd.Timestamp(cd))
        timing[known & fell_due] = "on_time"
        timing[known & ~fell_due] = "early"
    timing[late] = "late"
    g["timing"] = timing
    return g.reset_index(drop=True)


def _resolved_detail(prior: pd.DataFrame, cur_open: pd.Series) -> pd.DataFrame:
    """Per-key drop in the open-deduction book (deductions resolved), carrying every dimension."""
    ded = prior[prior["type"] == "deduction"]
    if not len(ded):
        return pd.DataFrame(columns=["resolved", "deduction_reason", *_DIM_KEYS])
    firsts = ded.groupby("key").first()
    g = ded["open"].abs().groupby(ded["key"]).sum().to_frame("was")
    g["now"] = cur_open.reindex(g.index).abs().fillna(0.0) if len(cur_open) else 0.0
    g["resolved"] = (g["was"] - g["now"]).clip(lower=0.0)
    for dim in _DIM_KEYS:
        g[dim] = firsts[dim].reindex(g.index) if dim in firsts.columns else _BLANK
    g["deduction_reason"] = (firsts["deduction_reason"].reindex(g.index)
                             if "deduction_reason" in firsts.columns else NO_REASON)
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


def _is_unassigned_name(name: object) -> bool:
    """A catch-all bucket (no analyst/plant/group mapped) — ranked last, never first."""
    s = _norm_name(name)
    return s in ("", _norm_name(_BLANK), "unassigned", "(unassigned)", "unmapped", "(unmapped)",
                 "(blank)", "blank", "none", "(none)", "nan", "null", "n/a", "na", "-", "—", "unknown", "other")


def aggregate(today: pd.DataFrame, detail: pd.DataFrame, resolved_detail: pd.DataFrame,
              dimension: str, coll_types: set[str] | None, filters: list[dict] | None = None,
              top_n: int | None = None, baseline: dict | None = None, want_buckets: bool = False) -> list[dict]:
    """Per-dimension AR metrics for one day. Stock from today; flows attributed by the prior day's dim/bucket."""
    today = _apply_filters(today, filters)
    detail = _apply_filters(detail, filters)
    resolved_detail = _apply_filters(resolved_detail, filters)
    # Total AR is the whole amount column — every open item, netting credits and deductions —
    # so the headline ties to what SUM(amount) gives in Excel. Collected/deductions/credits below
    # are bifurcations of that same column, reported alongside, never subtracted from the headline.
    ded = today[today["type"] == "deduction"]
    cre = today[today["type"] == "credit"]
    if dimension not in today.columns:
        dimension = "credit_analyst"

    agg = {"open": ("open", "sum"), "cur": ("cur", "sum"), "past": ("past", "sum"),
           "accounts": ("key", "nunique"), "customers": ("customer_no", "nunique")}
    if "ptp" in today.columns:
        agg["ptp"] = ("ptp", "sum")
    g_open = today.groupby(dimension).agg(**agg)
    g_ded = ded.assign(a=ded["open"].abs()).groupby(dimension)["a"].sum()
    g_cre = cre.assign(a=cre["open"].abs()).groupby(dimension)["a"].sum()
    # accounts (open items) carrying a promise to pay, per group
    ptp_rows = today[today["ptp"] > 0] if "ptp" in today.columns else today.iloc[0:0]
    g_ptp_acc = ptp_rows.groupby(dimension)["key"].nunique() if len(ptp_rows) else pd.Series(dtype=int)

    if len(detail):
        d = detail.copy()
        d["_cur"] = map_unique(d["bucket"], lambda u: u.map(_is_current_bucket)).astype(bool)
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
            "ptp": float(g_open["ptp"].get(name, 0.0)) if "ptp" in g_open.columns and name in g_open.index else 0.0,
            "ptp_accounts": int(g_ptp_acc.get(name, 0)) if len(g_ptp_acc) else 0,
        }
        ov = overrides.get(name)
        target = float(ov) if ov not in (None, "") else (pastv if basis == "past_due" else openv) * pct
        row["target"] = target
        row["attainment"] = (coll / target) if target > 0 else None
        if want_buckets and bucket_by_dim is not None and name in bucket_by_dim.index.get_level_values(0):
            row["collected_by_bucket"] = {str(b): float(v) for b, v in bucket_by_dim[name].items() if v > 0.004}
        rows.append(row)
    # Largest Total AR first for a clear ranking, but any catch-all (unassigned/unmapped) sinks to
    # the bottom — "(unassigned)" at #1 is noise, not a ranking.
    rows.sort(key=lambda r: (_is_unassigned_name(r["name"]), -r["open"]))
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
        "ptp": sum(r.get("ptp", 0) or 0 for r in rows), "ptp_accounts": sum(r.get("ptp_accounts", 0) or 0 for r in rows),
        "target": target, "attainment": (coll / target if target > 0 else None),
        "collected_by_bucket": by_bucket, "groups": len(rows),
    }


# ---------------------------------------------------------------- month-to-date flows
_ZERO_MTD = {"collected_mtd": 0.0, "collected_pastdue_mtd": 0.0, "deductions_resolved_mtd": 0.0}


def _month_dates(dates: list[str], as_of: str) -> list[str]:
    """The days in the same calendar month as ``as_of``, up to and including it."""
    ym = as_of[:7]
    return [d for d in dates if d[:7] == ym and d <= as_of]


def _flow_rollup(detail_frames: list, resolved_frames: list, dimension: str,
                 filters: list[dict] | None) -> dict[str, dict]:
    """Sum collected / collected-from-past-due / deductions-resolved across several days' detail
    frames, grouped by ``dimension`` — the month-to-date figures (same definitions as the day figures)."""
    dets = [f for f in detail_frames if len(f)]
    ress = [f for f in resolved_frames if len(f)]
    det = _apply_filters(pd.concat(dets, ignore_index=True) if dets else _EMPTY_DETAIL, filters)
    res = _apply_filters(pd.concat(ress, ignore_index=True) if ress else _EMPTY_RES, filters)
    out: dict[str, dict] = {}
    if len(det) and dimension in det.columns:
        d = det.copy()
        d["_cur"] = map_unique(d["bucket"], lambda u: u.map(_is_current_bucket)).astype(bool)
        coll = d.groupby(dimension)["collected"].sum()
        cur = d[d["_cur"]].groupby(dimension)["collected"].sum()
        for name, c in coll.items():
            cc = float(cur.get(name, 0.0))
            out[str(name)] = {"collected_mtd": float(c), "collected_pastdue_mtd": float(c) - cc,
                              "deductions_resolved_mtd": 0.0}
    if len(res) and dimension in res.columns:
        r = res.groupby(dimension)["resolved"].sum()
        for name, v in r.items():
            out.setdefault(str(name), dict(_ZERO_MTD))["deductions_resolved_mtd"] = float(v)
    return out


def _opening_day(dates: list[str], mdates: list[str]) -> str:
    """The book an analyst starts the month with: the last upload before the 1st when there is one
    (the true opening book), otherwise the month's first upload."""
    first = mdates[0]
    i = dates.index(first)
    return dates[i - 1] if i > 0 else first


def _add_rates(rows: list[dict], opening: dict[str, dict]) -> None:
    """Month-to-date contest rates, each between 0 and 100%:
    - credit analysts: past due collected this month ÷ the portfolio (Total AR) they opened the month
      with — the same amount collected from a smaller book ranks higher;
    - dispute analysts: deductions resolved this month ÷ (resolved this month + still open today) —
      the share of their deduction book they have cleared, new deductions included."""
    for r in rows:
        o = opening.get(str(r["name"])) or {}
        r["opening_open"] = float(o.get("open") or 0.0)
        r["opening_past_due"] = float(o.get("past_due") or 0.0)
        _rates(r)


def _rates(r: dict) -> None:
    oo = r.get("opening_open") or 0.0
    r["pastdue_collected_pct_mtd"] = (r.get("collected_pastdue_mtd", 0.0) / oo) if oo > 0 else None
    worked = (r.get("deductions_resolved_mtd") or 0.0) + (r.get("deductions") or 0.0)
    r["deductions_resolved_pct_mtd"] = ((r.get("deductions_resolved_mtd") or 0.0) / worked) if worked > 0 else None


def _team_rates(team: dict, opening_rows: list[dict]) -> None:
    team["opening_open"] = sum(float(r.get("open") or 0.0) for r in opening_rows)
    team["opening_past_due"] = sum(float(r.get("past_due") or 0.0) for r in opening_rows)
    _rates(team)


def _mtd_team(mtd: dict[str, dict]) -> dict:
    return {k: sum(v.get(k, 0.0) for v in mtd.values()) for k in _ZERO_MTD}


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
        if (lo and dd and not (lo <= dd <= end)) or d not in by_day:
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
_EMPTY_DETAIL = pd.DataFrame(columns=["collected", "bucket", "timing", "on_promise", *_DIM_KEYS])
_EMPTY_RES = pd.DataFrame(columns=["resolved", "deduction_reason", *_DIM_KEYS])


class LRUCache(OrderedDict):
    """A dict that keeps at most ``maxsize`` entries, dropping the least recently used. Used for the
    per-day parsed frames and day-on-day diffs, so memory stays flat however many months are stored."""

    def __init__(self, maxsize: int = 128):
        super().__init__()
        self.maxsize = maxsize
        self._mu = threading.RLock()        # warm-up thread and request threads share these caches

    def get(self, key, default=None):
        with self._mu:
            if key in self:
                self.move_to_end(key)
                return super().__getitem__(key)
            return default

    def __setitem__(self, key, value):
        with self._mu:
            super().__setitem__(key, value)
            self.move_to_end(key)
            while len(self) > self.maxsize:
                self.popitem(last=False)


_EMPTY_PARSED_COLS = ["key", "customer_no", "customer", "open", "cur", "past", "type", "status", "ptp",
                      *_ROLE_DIMS, "deduction_reason", "aging_bucket", "credit_analyst", "dispute_analyst"]


class _LazyDict(dict):
    """dict that computes a missing key with ``fn(key)`` and keeps it."""

    def __init__(self, fn):
        super().__init__()
        self._fn = fn

    def __missing__(self, key):
        v = self[key] = self._fn(key)
        return v


class _DayMap(Mapping):
    """Read-only {day: frame} whose frames are built on first use. With a shared cache the frames live
    there (bounded, least-recently-used out); without one they are memoised here. Only the days a view
    touches are ever read, so months of history cost nothing until someone looks at them."""

    def __init__(self, days: list[str], build, cache: dict | None = None, key=None):
        self._days, self._set, self._build = list(days), set(days), build
        self._cache, self._key = cache, key
        self._memo: dict = {}

    def __getitem__(self, d):
        if d not in self._set:
            raise KeyError(d)
        if self._cache is not None and self._key is not None:
            k = self._key(d)
            if k is not None:
                hit = self._cache.get(k)
                if hit is None:
                    hit = self._build(d)
                    self._cache[k] = hit
                return hit
        if d not in self._memo:
            self._memo[d] = self._build(d)
        return self._memo[d]

    def __contains__(self, d):
        return d in self._set

    def __iter__(self):
        return iter(self._days)

    def __len__(self):
        return len(self._days)


def recent_days(dates: list[str], as_of: str, days: int = 31) -> list[str]:
    """The uploads a view needs around ``as_of``: the calendar month so far plus the last ``days`` days
    (for the trend lines). Everything older stays on disk untouched."""
    end = _as_of_date(as_of)
    if end is None:
        return [d for d in dates if d <= as_of]
    lo = min(end.replace(day=1), end - timedelta(days=days - 1)).isoformat()
    return [d for d in dates if lo <= d <= as_of]


def _prepare(snapshots: list[tuple[str, object]], mapping: dict, analyst_map: dict | None,
             day_cache: dict | None = None, day_keys: dict | None = None, cache_tag=None):
    """The engine's view of the uploaded days: {day: tidy frame} and the day-on-day collected /
    resolved diffs, built lazily — a day is read and parsed only when a view needs it.

    ``snapshots`` is a list of (day, frame) or (day, zero-argument loader returning the frame). With
    ``day_cache`` (ideally an :class:`LRUCache`), ``day_keys`` ({day: a key that changes when that
    day's file is replaced}) and ``cache_tag`` (changes with the mapping / analyst map), parsed frames
    and diffs are shared across calls and bounded in memory."""
    snaps = sorted(snapshots, key=lambda x: x[0])
    if not snaps:
        raise ValueError("No snapshots to report on.")
    dates = [d for d, _ in snaps]
    source = dict(snaps)
    notes: list[str] = []
    use_cache = day_cache is not None and day_keys is not None

    def raw(d: str) -> pd.DataFrame:
        x = source[d]
        return x() if callable(x) else x

    def parse_day(d: str):
        df = raw(d)
        try:
            return parse_snapshot(df, mapping, analyst_map, d)
        except ValueError:
            # This day's export can't be valued with the shared mapping (its amount header drifted).
            # Try to re-find the amount column just for this file; if that fails too, the day is
            # skipped with a note rather than blanking the whole dashboard.
            alt = _refind_amount(df, mapping)
            if alt:
                try:
                    frame, n = parse_snapshot(df, {**mapping, "amount": alt}, analyst_map, d)
                    return frame, [*n, f"{d}: read the amount from '{alt}' — its header differed from your other files."]
                except ValueError:
                    pass
            return None, [f"{d}: skipped — couldn't find the open-item amount column in this file."]

    def pkey(d):
        return ("parse", day_keys.get(d), cache_tag) if use_cache and day_keys.get(d) is not None else None

    parsed_full = _DayMap(dates, parse_day, day_cache if use_cache else None, pkey)
    empty = pd.DataFrame(columns=_EMPTY_PARSED_COLS)

    def frame_of(d):
        frame, n = parsed_full[d]
        for msg in n:
            if msg not in notes:
                notes.append(msg)
        return frame

    # A file that can't be valued is skipped: trailing ones drop out of the date list (the report falls
    # back to the last readable day); one in the middle reads as empty and the diff steps over it.
    while dates and frame_of(dates[-1]) is None:
        dates.pop()
    if not dates:
        raise ValueError("Map the open-amount column (e.g. 'Amount in USD') so the app can value the book.")

    class _Parsed(_DayMap):
        def __getitem__(self, d):
            if d not in self._set:
                raise KeyError(d)
            f = frame_of(d)
            return empty if f is None else f

    parsed = _Parsed(dates, None)
    coll_types = collectible_set(mapping)
    index = {d: i for i, d in enumerate(dates)}

    def prev_good(d):
        i = index[d] - 1
        while i >= 0 and frame_of(dates[i]) is None:
            i -= 1
        return dates[i] if i >= 0 else None

    def diff_day(d: str):
        prev = prev_good(d)
        if prev is None or frame_of(d) is None:
            return _EMPTY_DETAIL, _EMPTY_RES
        p, cur = parsed[prev], parsed[d]
        return (_collected_detail(p, _keyed_open(cur, coll_types), coll_types, d),
                _resolved_detail(p, _keyed_open(cur[cur["type"] == "deduction"], None)))

    def dkey(d):
        if not use_cache or index[d] == 0:
            return None
        prev = prev_good(d)
        if prev is None or day_keys.get(prev) is None or day_keys.get(d) is None:
            return None
        return ("diff", day_keys.get(prev), day_keys.get(d), cache_tag)

    diffs = _DayMap(dates, diff_day, day_cache if use_cache else None, dkey)

    class _Pick(_DayMap):
        def __init__(self, which):
            super().__init__(dates, None)
            self._which = which

        def __getitem__(self, d):
            if d not in self._set:
                raise KeyError(d)
            return diffs[d][self._which]

    detail_by_day, resolved_by_day = _Pick(0), _Pick(1)
    window = [d for d in recent_days(dates, dates[-1]) if "aging_bucket" in parsed[d].columns]
    buckets = order_buckets(pd.concat([parsed[d]["aging_bucket"] for d in window], ignore_index=True)) \
        if window else []
    return dates, parsed, coll_types, detail_by_day, resolved_by_day, buckets, notes


def run(snapshots: list[tuple[str, pd.DataFrame]], mapping: dict, analyst_map: dict | None = None,
        as_of: str | None = None, dimension: str = "credit_analyst", filters: list[dict] | None = None,
        top_n: int | None = None, baseline: dict | None = None, prepared: tuple | None = None,
        currency: str = "USD") -> dict:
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
    for d in recent_days(dates, as_of):  # the trend shows 30 days; older history isn't read
        by_day[d] = _totals(aggregate(parsed[d], detail_by_day[d], resolved_by_day[d], dimension,
                                      coll_types, filters, None, baseline, want_buckets=True))

    today_f = _apply_filters(today, filters)
    customers = aggregate(today, detail, resolved, "customer", coll_types, filters, None, baseline)

    # Month-to-date flows (calendar month of as_of, through as_of): summed from the day-on-day
    # collections of each day in the month, by the same dimension, by customer, and for the team.
    mdates = _month_dates(dates, as_of)
    det_m = [detail_by_day[d] for d in mdates]
    res_m = [resolved_by_day[d] for d in mdates]
    mtd_dim = _flow_rollup(det_m, res_m, dimension, filters)
    mtd_cust = _flow_rollup(det_m, res_m, "customer", filters)
    for r in rows:
        r.update(mtd_dim.get(r["name"], _ZERO_MTD))
    for r in customers:
        r.update(mtd_cust.get(r["name"], _ZERO_MTD))
    team.update(_mtd_team(mtd_dim))
    team["month"] = as_of[:7]
    team["mtd_days"] = len(mdates)
    od = _opening_day(dates, mdates)
    opening_rows = aggregate(parsed[od], detail_by_day[od], resolved_by_day[od], dimension, coll_types,
                             filters, None, baseline)
    _add_rates(rows, {str(r["name"]): r for r in opening_rows})
    _team_rates(team, opening_rows)
    team["opening_day"] = od

    ptp = _ptp_pack(today_f)
    team["ptp_current"], team["ptp_pastdue"] = ptp["current"], ptp["past_due"]
    prior = dates[idx - 1] if idx > 0 else None
    ins = _insights_block(parsed, detail_by_day, resolved_by_day, coll_types, baseline, as_of, prior,
                          team, by_day.get(prior) if prior else None, period_label(as_of), currency,
                          customers_all=customers, filters=filters)
    return {
        "kind": "ar", "as_of": as_of, "dimension": dimension, "dimensions": DIMENSIONS,
        "dim_label": DIM_LABEL.get(dimension, dimension), "buckets": buckets, "baseline": baseline,
        "insights": ins,
        "rows": rows, "team": team, "customers": customers[:50],
        "ptp_items": _ptp_items(today_f, top=1000), "has_ptp": bool(mapping.get("status")), "ptp": ptp,
        "aging": _aging(today_f, mapping, coll_types), "trend": _trend(by_day, dates, as_of),
        "reconciliation": reconciliation(today_f, mapping),
        "collected_by_bucket": _bucket_series(team), "prior": dates[idx - 1] if idx > 0 else None,
        "filter_options": filter_options(today_f), "active_filters": filters or [],
        "periods": dates, "has_prior": idx > 0, "notes": notes,
        "mapping_applied": bool(analyst_map),
    }


def _ptp_items(today: pd.DataFrame, top: int = 100) -> list[dict]:
    """The open items a collector flagged as a promise to pay — account-level, biggest first."""
    if "ptp" not in today.columns:
        return []
    f = today[today["ptp"] > 0]
    if not len(f):
        return []
    f = f.sort_values("ptp", ascending=False).head(top)
    out = []
    for _, r in f.iterrows():
        out.append({
            "customer_no": str(r.get("customer_no", "")), "customer": str(r.get("customer", "")),
            "credit_analyst": str(r.get("credit_analyst", "")), "dispute_analyst": str(r.get("dispute_analyst", "")),
            "amount": float(r.get("ptp", 0.0)), "past_due": float(r.get("past", 0.0)),
            "aging_bucket": str(r.get("aging_bucket", "")), "status": str(r.get("status", "")),
        })
    return out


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
    for d in recent_days(dates, as_of):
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
# The seven headline metrics for KPI tiles and the trend lines.
#   key, label, kind ("money"|"pct"), good_direction_is_down
_LEAD_METRICS = [
    ("open", "Total AR", "money", None),
    ("past_due", "Past due", "money", True),
    ("pastdue_pct", "Past due %", "pct", True),
    ("collected", "Collected", "money", False),
    ("collected_pastdue", "Collected from PD", "money", False),
    ("deductions", "Disputed (open)", "money", True),
    ("deductions_resolved", "Deductions cleared", "money", False),
]

# Column layouts match the management ReportLayout exactly.
_COLS_CREDIT = [
    ("rank", "#", "rank"),
    ("name", "Credit analyst", "text"), ("open", "Total AR", "money"), ("current", "Current", "money"),
    ("past_due", "Past due", "money"), ("pastdue_pct", "Past due %", "pct"),
    ("collected", "Collected (day)", "money"), ("collected_pastdue", "Collected past due (day)", "money"),
    ("collected_mtd", "Collected (MTD)", "money"), ("collected_pastdue_mtd", "Collected past due (MTD)", "money"),
    ("collected_pastdue_pct", "% Collected from Past Due", "pct"), ("ptp", "Set to pay", "money"),
    ("credits", "Credit memos", "money"), ("accounts", "Open items", "int"), ("customers", "Customers", "int"),
]
# The leader view: every breakdown (region, country, analyst, plant, customer) with the day figures,
# the change versus the last day and versus the first day of the month, and the month-to-date totals.
_COLS_LEADER = [
    ("rank", "#", "rank"), ("name", "Name", "text"),
    ("open", "Total AR", "money"), ("open_vs_prior", "Total AR vs last day", "money"),
    ("open_vs_start", "Total AR vs month start", "money"),
    ("past_due", "Past due", "money"), ("pastdue_pct", "Past due %", "pct"),
    ("collected", "Collected (day)", "money"), ("collected_vs_prior", "Collected vs last day", "money"),
    ("collected_vs_start", "Collected vs month start", "money"),
    ("collected_pastdue", "Collected past due (day)", "money"),
    ("collected_mtd", "Collected (MTD)", "money"), ("collected_pastdue_mtd", "Collected past due (MTD)", "money"),
    ("opening_open", "Portfolio at month start", "money"),
    ("pastdue_collected_pct_mtd", "% of portfolio collected from past due (MTD)", "pct"),
    ("deductions_resolved", "Deductions resolved (day)", "money"),
    ("deductions_resolved_mtd", "Deductions resolved (MTD)", "money"),
    ("ptp", "Set to pay", "money"), ("accounts", "Open items", "int"), ("customers", "Customers", "int"),
]
# Dispute analysts are judged on the deductions they clear, not on cash collected.
_COLS_DISPUTE_LEADER = [
    ("rank", "#", "rank"), ("name", "Dispute analyst", "text"),
    ("deductions_resolved_pct_mtd", "% of deductions resolved (MTD)", "pct"),
    ("deductions_resolved_mtd", "Deductions resolved (MTD)", "money"),
    ("deductions_resolved", "Deductions resolved (day)", "money"),
    ("deductions", "Deductions still open", "money"), ("deductions_vs_prior", "Open deductions vs last day", "money"),
    ("deductions_vs_start", "Open deductions vs month start", "money"), ("customers", "Customers", "int"),
]
# The month-trend page: one row per uploaded day of the month.
_COLS_MONTH = [
    ("date", "Date", "text"),
    ("open", "Total AR", "money"), ("open_vs_prior", "Total AR vs last day", "money"),
    ("open_vs_start", "Total AR vs month start", "money"),
    ("past_due", "Past due", "money"), ("pastdue_pct", "Past due %", "pct"),
    ("collected", "Collected (day)", "money"), ("collected_vs_prior", "Collected vs last day", "money"),
    ("collected_vs_start", "Collected vs month start", "money"),
    ("collected_pastdue", "Collected past due (day)", "money"),
    ("collected_mtd", "Collected (MTD)", "money"), ("collected_pastdue_mtd", "Collected past due (MTD)", "money"),
    ("deductions_resolved", "Deductions resolved (day)", "money"),
    ("deductions_resolved_mtd", "Deductions resolved (MTD)", "money"),
]
# Deductions resolved by reason (the reason code on the global AR report) — overall, and per dispute analyst.
_COLS_REASON = [
    ("deduction_reason", "Deduction reason", "text"),
    ("resolved", "Resolved (day)", "money"), ("resolved_mtd", "Resolved (MTD)", "money"),
]
_COLS_DISP_REASON = [
    ("dispute_analyst", "Dispute analyst", "text"), ("deduction_reason", "Deduction reason", "text"),
    ("resolved", "Resolved (day)", "money"), ("resolved_mtd", "Resolved (MTD)", "money"),
]
_COLS_TREND = [
    ("date", "Date", "text"), ("open", "Total AR", "money"), ("past_due", "Past due", "money"),
    ("pastdue_pct", "Past due %", "pct"), ("collected", "Collected", "money"),
    ("collected_pastdue", "Collected (past due)", "money"),
    ("collected_pastdue_pct", "% Collected from Past Due", "pct"), ("credits", "Credit memos", "money"),
    ("deductions", "Disputed Amount", "money"),
]
# Promise-to-pay items the collector flagged ("Set to pay", "PTP", ...) — account level, biggest first.
_COLS_PTP = [
    ("rank", "#", "rank"),
    ("customer", "Customer", "text"), ("credit_analyst", "Credit analyst", "text"),
    ("amount", "Promised to pay", "money"), ("past_due", "Past due", "money"),
    ("aging_bucket", "Aging", "text"), ("status", "Status note", "text"),
]


# Leader pack layouts: collections (where the month's cash came from), disputes, promise to pay by bucket.
_COLS_COLLECT = [
    ("rank", "#", "rank"), ("name", "Name", "text"),
    ("collected_mtd", "Collected (MTD)", "money"), ("share_mtd", "Share of month", "pct"),
    ("collected_pastdue_mtd", "From past due (MTD)", "money"), ("collected", "Collected (day)", "money"),
    ("collected_vs_prior", "Collected vs last day", "money"), ("open", "Total AR now", "money"),
    ("past_due", "Past due now", "money"),
    ("pastdue_collected_pct_mtd", "% of portfolio collected from past due (MTD)", "pct"),
    ("ptp", "Promised to pay", "money"),
]
_COLS_DISP_GROUP = [
    ("rank", "#", "rank"), ("name", "Name", "text"),
    ("deductions_resolved_mtd", "Resolved (MTD)", "money"), ("deductions_resolved", "Resolved (day)", "money"),
    ("deductions", "Still open", "money"), ("deductions_vs_prior", "Open vs last day", "money"),
    ("deductions_vs_start", "Open vs month start", "money"),
    ("deductions_resolved_pct_mtd", "% resolved (MTD)", "pct"), ("customers", "Customers", "int"),
]
_COLS_REASON_FULL = [
    ("name", "Deduction reason", "text"),
    ("deductions_resolved_mtd", "Resolved (MTD)", "money"), ("deductions_resolved", "Resolved (day)", "money"),
    ("deductions", "Still open", "money"), ("items", "Open items", "int"),
    ("deductions_resolved_pct_mtd", "% resolved (MTD)", "pct"),
]
_COLS_BUCKET = [("bucket", "Aging bucket", "text"), ("amount", "Amount", "money"), ("share", "Share", "pct")]
_COLS_TIMING = [("name", "How it was paid", "text"), ("amount", "Collected (MTD)", "money"), ("share", "Share", "pct"),
                ("note", "Meaning", "text")]
_COLS_PTP_BUCKET = [
    ("bucket", "Aging bucket", "text"), ("amount", "Promised to pay", "money"), ("share", "Share", "pct"),
    ("accounts", "Items", "int"), ("customers", "Customers", "int"), ("when", "When it should be collected", "text"),
]


def ptp_analyst_layout(ptp: dict) -> tuple[list[tuple], list[dict]]:
    """Promise to pay per credit analyst with one column per aging bucket (rows flattened for export)."""
    buckets = ptp.get("buckets") or []
    cols = [("name", "Credit analyst", "text"), ("amount", "Promised to pay", "money"),
            ("current", "Not yet due", "money"), ("past_due", "Past due", "money"), ("accounts", "Items", "int")]
    cols += [(f"b::{b}", str(b), "money") for b in buckets]
    rows = [{**{k: v for k, v in a.items() if k != "by_bucket"},
             **{f"b::{b}": a.get("by_bucket", {}).get(b, 0.0) for b in buckets}} for a in ptp.get("by_analyst") or []]
    return cols, rows


def contest_ranked(rows: list[dict], dimension: str) -> list[dict]:
    """Rows re-ranked the way the analyst contest ranks them: month to date and relative to the
    portfolio. Dispute analysts by the share of deductions resolved; everyone else by past due
    collected as a share of their Total AR at the start of the month. Groups with no rate go last."""
    rate, amt = (("deductions_resolved_pct_mtd", "deductions_resolved_mtd") if dimension == "dispute_analyst"
                 else ("pastdue_collected_pct_mtd", "collected_pastdue_mtd"))
    out = sorted((dict(r) for r in rows),
                 key=lambda r: (r.get(rate) is None, -(r.get(rate) or 0.0), -(r.get(amt) or 0.0)))
    for i, r in enumerate(out, 1):
        r["rank"] = i
    return out


def _cols_named(label: str, base=None) -> list[tuple]:
    """A copy of a column layout with the grouping (``name``) column relabelled, so the plant /
    customer / customer-group tables don't all read 'Credit analyst' in the exports."""
    base = base if base is not None else _COLS_CREDIT
    return [(k, label if k == "name" else lbl, ki) for k, lbl, ki in base]


def _derive(d: dict) -> dict:
    """Add the ratio columns the layout needs: PD%, % collected from past due, deduction-resolved %."""
    out = dict(d)
    ov, pv, dv = (d.get("open") or 0), (d.get("past_due") or 0), (d.get("deductions") or 0)
    if out.get("pastdue_pct") is None:
        out["pastdue_pct"] = (pv / ov) if ov > 0 else None
    out["collected_pastdue_pct"] = ((d.get("collected_pastdue") or 0) / pv) if pv > 0 else None
    out["deductions_resolved_pct"] = ((d.get("deductions_resolved") or 0) / dv) if dv > 0 else None
    return out


def _movers(parsed, detail_by_day, resolved_by_day, dim, as_of, prior, coll_types, baseline,
            filters=None) -> list[dict]:
    """Per-group current rows carrying day-on-day deltas (open / past due), for the risk panel."""
    cur = {r["name"]: r for r in aggregate(parsed[as_of], detail_by_day[as_of], resolved_by_day[as_of],
                                           dim, coll_types, filters, None, baseline)}
    pri = {}
    if prior:
        pri = {r["name"]: r for r in aggregate(parsed[prior], detail_by_day[prior], resolved_by_day[prior],
                                               dim, coll_types, filters, None, baseline)}
    out = []
    for name, r in cur.items():
        p = pri.get(name)
        out.append({
            "name": name, "_unassigned": _is_unassigned_name(name),
            "open": r["open"], "past_due": r["past_due"], "collected": r["collected"],
            "target": r.get("target", 0.0), "attainment": r.get("attainment"),
            "d_open": (r["open"] - p["open"]) if p else None,
            "d_past": (r["past_due"] - p["past_due"]) if p else None,
        })
    return out


def _insights_block(parsed, detail_by_day, resolved_by_day, coll_types, baseline, as_of, prior,
                    overall, overall_prior, label, currency, customers_all=None, filters=None) -> dict:
    """Assemble the executive-insights payload (narrative + movement + ratios + risk)."""
    movers = _movers(parsed, detail_by_day, resolved_by_day, "credit_analyst", as_of, prior,
                     coll_types, baseline, filters)
    if customers_all is None:
        customers_all = aggregate(parsed[as_of], detail_by_day[as_of], resolved_by_day[as_of],
                                  "customer", coll_types, filters, None, baseline)
    custs = [{**c, "_unassigned": _is_unassigned_name(c["name"])} for c in customers_all]
    return _insights.build(label, overall, overall_prior, movers, custs, currency)


_MONTH_COMPARE_KEYS = ("open", "past_due", "pastdue_pct", "collected", "collected_pastdue",
                       "collected_mtd", "collected_pastdue_mtd")
_MONTH_LABELS = [("open", "Total AR"), ("past_due", "Past due"), ("pastdue_pct", "Past due %"),
                 ("collected", "Collected (day)"), ("collected_pastdue", "Collected past due (day)"),
                 ("collected_mtd", "Collected (MTD)"), ("collected_pastdue_mtd", "Collected past due (MTD)")]


def _change(now, then):
    """now − then, or None when either side is missing (e.g. a % on a day with no AR)."""
    return (now - then) if isinstance(now, (int, float)) and isinstance(then, (int, float)) else None


_DELTA_KEYS = ("open", "past_due", "collected", "collected_pastdue", "deductions", "deductions_resolved")


def _ref_rows(parsed, detail_by_day, resolved_by_day, coll_types, baseline, d, dim, filters) -> dict[str, dict]:
    """A breakdown computed on a reference day (last day, month start, a compare day, opening book)."""
    if d is None:
        return {}
    return {str(r["name"]): r for r in aggregate(parsed[d], detail_by_day[d], resolved_by_day[d],
                                                 dim, coll_types, filters, None, baseline)}


def _breakdown_rows(parsed, detail_by_day, resolved_by_day, coll_types, baseline, dates, as_of, dim,
                    filters, compare: str | None = None) -> list[dict]:
    """Every group of ``dim`` on ``as_of`` with the day figures, month-to-date flows, the contest
    rates, and each figure's change versus the last uploaded day, versus the first uploaded day of
    the month and (optionally) versus any chosen ``compare`` day. A change is None when there is no
    such day; a group missing on the reference day counts as zero there."""
    idx = dates.index(as_of)
    mdates = _month_dates(dates, as_of)
    prior = dates[idx - 1] if idx > 0 else None
    start = mdates[0] if mdates[0] != as_of else None
    compare = compare if compare in dates and compare != as_of else None
    mtd = _flow_rollup([detail_by_day[d] for d in mdates], [resolved_by_day[d] for d in mdates], dim, filters)
    refs = {"prior": _ref_rows(parsed, detail_by_day, resolved_by_day, coll_types, baseline, prior, dim, filters),
            "start": _ref_rows(parsed, detail_by_day, resolved_by_day, coll_types, baseline, start, dim, filters),
            "cmp": _ref_rows(parsed, detail_by_day, resolved_by_day, coll_types, baseline, compare, dim, filters)}
    have = {"prior": prior is not None, "start": start is not None, "cmp": compare is not None}
    rows = []
    for r in aggregate(parsed[as_of], detail_by_day[as_of], resolved_by_day[as_of], dim, coll_types,
                       filters, None, baseline, want_buckets=True):
        name = str(r["name"])
        row = {**_derive(r), **mtd.get(name, _ZERO_MTD)}
        for tag, suffix in (("prior", "vs_prior"), ("start", "vs_start"), ("cmp", "vs_compare")):
            ref = refs[tag].get(name)
            for k in _DELTA_KEYS:
                row[f"{k}_{suffix}"] = (row[k] - (ref[k] if ref else 0.0)) if have[tag] else None
        rows.append(row)
    _add_rates(rows, _ref_rows(parsed, detail_by_day, resolved_by_day, coll_types, baseline,
                               _opening_day(dates, mdates), dim, filters))
    return rows


def breakdown(snapshots: list[tuple[str, pd.DataFrame]], mapping: dict, analyst_map: dict | None = None,
              dimension: str = "credit_analyst", as_of: str | None = None, compare: str | None = None,
              filters: list[dict] | None = None, baseline: dict | None = None,
              prepared: tuple | None = None) -> dict:
    """The Breakdown page: any dimension, with changes vs last day / month start / a chosen day."""
    dates, parsed, coll_types, detail_by_day, resolved_by_day, _b, notes = prepared or _prepare(snapshots, mapping, analyst_map)
    as_of = as_of or dates[-1]
    if as_of not in dates:
        raise ValueError(f"No snapshot for {as_of}.")
    if dimension not in {d["key"] for d in DIMENSIONS}:
        dimension = "credit_analyst"
    idx = dates.index(as_of)
    mdates = _month_dates(dates, as_of)
    rows = _breakdown_rows(parsed, detail_by_day, resolved_by_day, coll_types, baseline or DEFAULT_BASELINE,
                           dates, as_of, dimension, filters, compare)
    return {"as_of": as_of, "dimension": dimension, "dim_label": DIM_LABEL.get(dimension, dimension),
            "prior": dates[idx - 1] if idx > 0 else None,
            "month_start": mdates[0] if mdates[0] != as_of else None,
            "compare": compare if compare in dates and compare != as_of else None,
            "periods": dates, "rows": rows, "dimensions": _present_dims(parsed[as_of]) or DIMENSIONS,
            "notes": notes}


def _month_block(tot_by_day: dict[str, dict], mdates: list[str], as_of: str) -> dict:
    """The month-trend page: every uploaded day of the month up to ``as_of``, with month-to-date
    running totals, and the selected day's change versus the last uploaded day and versus the first
    uploaded day of the month (so the trend reads both day-on-day and since month start)."""
    days: list[dict] = []
    cum = {"collected": 0.0, "collected_pastdue": 0.0, "deductions_resolved": 0.0}
    for d in mdates:
        t = tot_by_day[d]
        for k in cum:
            cum[k] += float(t.get(k) or 0.0)
        days.append({"date": d, **_derive(t), "collected_mtd": cum["collected"],
                     "collected_pastdue_mtd": cum["collected_pastdue"],
                     "deductions_resolved_mtd": cum["deductions_resolved"]})
    for i, row in enumerate(days):          # every day against the day before and against the first day
        for k in _MONTH_COMPARE_KEYS:
            row[f"{k}_vs_prior"] = _change(row[k], days[i - 1][k]) if i > 0 else None
            row[f"{k}_vs_start"] = _change(row[k], days[0][k]) if i > 0 else None
    cur = days[-1]
    prev = days[-2] if len(days) > 1 else None
    first = days[0] if len(days) > 1 else None
    compare = {k: {"value": cur[k],
                   "vs_prior": _change(cur[k], prev[k]) if prev else None,
                   "vs_start": _change(cur[k], first[k]) if first else None}
               for k in _MONTH_COMPARE_KEYS}
    return {"month": as_of[:7], "as_of": as_of, "days_uploaded": len(days),
            "first_day": days[0]["date"], "days": days, "compare": compare}


def _reason_table(day_frame: pd.DataFrame, mtd_frames: list[pd.DataFrame], keys: list[str]) -> list[dict]:
    """Deductions resolved grouped by reason (optionally within each dispute analyst): the selected day
    and the month to date. Rows without a reason come out as ``NO_REASON``. A day with nothing
    resolved still lists the month's reasons, with zero for the day."""
    cols = [*keys, "resolved"]
    mtd_parts = [f[cols] for f in mtd_frames if len(f) and all(c in f.columns for c in cols)]
    if not mtd_parts:
        return []
    mtd = (pd.concat(mtd_parts, ignore_index=True).groupby(keys, as_index=False)["resolved"].sum()
           .rename(columns={"resolved": "resolved_mtd"}))
    if len(day_frame) and all(c in day_frame.columns for c in cols):
        day = day_frame[cols].groupby(keys, as_index=False)["resolved"].sum()
        table = mtd.merge(day, on=keys, how="left")
    else:
        table = mtd.assign(resolved=0.0)
    table["resolved"] = table["resolved"].fillna(0.0)
    table = table.sort_values("resolved_mtd", ascending=False)
    return [{**{k: str(r[k]) for k in keys}, "resolved": float(r["resolved"]),
             "resolved_mtd": float(r["resolved_mtd"])} for r in table.to_dict("records")]


# ---------------------------------------------------------------- leader packs: promise to pay, collections, disputes
def ptp_when(bucket: object) -> str:
    """When a promise sitting in this aging bucket should turn into cash — the read a leader wants."""
    if _is_current_bucket(str(bucket)):
        return "Not yet due — should land by its due date"
    br = bucket_range(str(bucket))
    lo = br[0] if br and br[0] is not None else None
    if lo is None:
        return "Past due — collect on the promised date"
    if lo <= 30:
        return "Just past due — expect it this month"
    if lo <= 60:
        return "1–2 months late — follow up on the promise"
    if lo <= 90:
        return "2–3 months late — confirm the date, escalate if it slips"
    return "Over 90 days late — at risk, escalate"


def _ptp_pack(today: pd.DataFrame) -> dict:
    """Promise-to-pay totals split by aging bucket (so a leader can see when it should be collected)
    and by credit analyst × bucket. Every flagged item counts — no top-N cut."""
    f = today[today["ptp"] > 0] if "ptp" in today.columns else today.iloc[0:0]
    empty = {"total": 0.0, "accounts": 0, "customers": 0, "current": 0.0, "past_due": 0.0,
             "buckets": [], "by_bucket": [], "by_analyst": []}
    if not len(f):
        return empty
    total = float(f["ptp"].sum())
    is_cur = map_unique(f["aging_bucket"].astype(str), lambda u: u.map(_is_current_bucket)).astype(bool)
    current = float(f.loc[is_cur, "ptp"].sum())
    f = f.assign(aging_bucket=f["aging_bucket"].astype(str))
    g = f.groupby("aging_bucket").agg(amount=("ptp", "sum"), accounts=("key", "nunique"),
                                      customers=("customer_no", "nunique"))
    order = order_buckets(g.index)
    by_bucket = []
    for b in order:
        row = g.loc[b]
        by_bucket.append({"bucket": b, "amount": float(row["amount"]), "accounts": int(row["accounts"]),
                          "customers": int(row["customers"]), "share": float(row["amount"]) / total if total else None,
                          "is_current": _is_current_bucket(b), "when": ptp_when(b)})
    piv = f.pivot_table(index="credit_analyst", columns="aging_bucket", values="ptp", aggfunc="sum", fill_value=0.0)
    acc = f.groupby("credit_analyst")["key"].nunique()
    cur_by = f[is_cur].groupby("credit_analyst")["ptp"].sum()
    by_analyst = []
    for name, r in piv.iterrows():
        amt = float(r.sum())
        cv = float(cur_by.get(name, 0.0))
        by_analyst.append({"name": str(name), "amount": amt, "accounts": int(acc.get(name, 0)),
                           "current": cv, "past_due": amt - cv,
                           "by_bucket": {str(b): float(v) for b, v in r.items() if abs(v) > 0.004}})
    by_analyst.sort(key=lambda r: -r["amount"])
    return {"total": total, "accounts": int(f["key"].nunique()), "customers": int(f["customer_no"].nunique()),
            "current": current, "past_due": total - current, "buckets": order,
            "by_bucket": by_bucket, "by_analyst": by_analyst}


def _bucket_rollup(frames: list[pd.DataFrame], value: str) -> list[dict]:
    """Sum ``value`` by aging bucket across frames, in bucket order, with each bucket's share."""
    parts = [f[["bucket", value]] for f in frames if len(f) and "bucket" in f.columns]
    if not parts:
        return []
    s = pd.concat(parts, ignore_index=True).astype({"bucket": str}).groupby("bucket")[value].sum()
    total = float(s.sum())
    return [{"bucket": b, "amount": float(s[b]), "share": float(s[b]) / total if total else None,
             "is_current": _is_current_bucket(b)}
            for b in order_buckets(s.index) if abs(float(s[b])) > 0.004]


def _timing_rollup(frames: list[pd.DataFrame]) -> list[dict]:
    parts = [f[["timing", "collected"]] for f in frames if len(f) and "timing" in f.columns]
    if not parts:
        return []
    s = pd.concat(parts, ignore_index=True).groupby("timing")["collected"].sum()
    total = float(s.sum())
    return [{"key": k, "name": lbl, "note": note, "amount": float(s.get(k, 0.0)),
             "share": float(s.get(k, 0.0)) / total if total else None}
            for k, lbl, note in TIMING if float(s.get(k, 0.0)) > 0.004]


def _upload_days(dates: list[str], mdates: list[str], month_days: list[dict]) -> list[dict]:
    """The month's uploads with how many calendar days each one's collections cover. Collections are the
    drop since the previous upload, so after a gap one upload carries several days of cash."""
    out = []
    by = {d["date"]: d for d in month_days}
    for d in mdates:
        i = dates.index(d)
        prev = dates[i - 1] if i > 0 else None
        a, b = _as_of_date(prev) if prev else None, _as_of_date(d)
        gap = (b - a).days if (a and b) else None
        row = {k: by.get(d, {}).get(k) for k in ("collected", "collected_pastdue", "collected_mtd",
                                                  "collected_pastdue_mtd")}
        row.update({"date": d, "since": prev, "gap_days": gap, "baseline": prev is None})
        if prev is None:
            row["collected"] = row["collected_pastdue"] = None   # first file ever: nothing to compare with
        out.append(row)
    return out


def _opening_pastdue_cleared(opening: pd.DataFrame, today: pd.DataFrame, coll_types: set[str] | None) -> dict:
    """Of the items that were past due at the start of the month, how much has been cleared since —
    bounded 0–100%, unlike past-due collections over the whole book."""
    o = opening if coll_types is None else opening[opening["type"].isin(coll_types)]
    o = o[o["past"] > 0]
    start = float(o["past"].sum())
    if start <= 0:
        return {"opening_past_due": 0.0, "cleared": 0.0, "pct": None}
    was = o.groupby("key")["past"].sum()
    now = _keyed_open(today, coll_types).reindex(was.index).fillna(0.0)
    cleared = float((was - now.clip(lower=0.0)).clip(lower=0.0).sum())
    return {"opening_past_due": start, "cleared": cleared, "pct": cleared / start}


def _collections_pack(overall: dict, det_m: list[pd.DataFrame], det_day: pd.DataFrame,
                      by_dim: dict[str, list[dict]], customers: list[dict], month: dict,
                      dates: list[str] | None = None, mdates: list[str] | None = None,
                      opening_pd: dict | None = None) -> dict:
    """Where this month's cash came from: which aging buckets, regions, plants, analysts and customers.
    Every table is sorted by collected month to date and carries each group's share of the total."""
    mtd = float(overall.get("collected_mtd") or 0.0)
    pd_mtd = float(overall.get("collected_pastdue_mtd") or 0.0)
    oo = float(overall.get("opening_open") or 0.0)

    def ranked(rows: list[dict], limit: int | None = None) -> list[dict]:
        out = sorted((dict(r) for r in rows), key=lambda r: -(r.get("collected_mtd") or 0.0))
        out = [r for r in out if (r.get("collected_mtd") or 0) > 0.004 or (r.get("open") or 0) > 0.004]
        for i, r in enumerate(out, 1):
            r["rank"] = i
            r["share_mtd"] = (r.get("collected_mtd") or 0.0) / mtd if mtd else None
        return out[:limit] if limit else out

    paying = [c for c in customers if (c.get("collected_mtd") or 0) > 0.004]
    return {
        "kpis": {
            "collected_mtd": mtd, "collected_pastdue_mtd": pd_mtd,
            "pastdue_share_mtd": pd_mtd / mtd if mtd else None,
            "collected": float(overall.get("collected") or 0.0),
            "collected_pastdue": float(overall.get("collected_pastdue") or 0.0),
            "opening_open": oo, "collected_pct_of_opening": mtd / oo if oo else None,
            "pastdue_collected_pct_mtd": overall.get("pastdue_collected_pct_mtd"),
            "past_due": float(overall.get("past_due") or 0.0), "open": float(overall.get("open") or 0.0),
            "paying_customers": len(paying), "days": int(overall.get("mtd_days") or 0),
            "ptp": float(overall.get("ptp") or 0.0),
            "opening_pastdue_cleared_pct": (opening_pd or {}).get("pct"),
        },
        "days": _upload_days(dates or [], mdates or [], month.get("days") or []) if dates else
        [{k: d.get(k) for k in ("date", "collected", "collected_pastdue", "collected_mtd",
                                "collected_pastdue_mtd")} for d in (month.get("days") or [])],
        "timing": _timing_rollup(det_m), "timing_day": _timing_rollup([det_day]),
        "opening_pastdue": opening_pd or {},
        "by_bucket": _bucket_rollup(det_m, "collected"),
        "by_bucket_day": _bucket_rollup([det_day], "collected"),
        "dims": [{"key": k, "label": DIM_LABEL.get(k, k), "rows": ranked(v)} for k, v in by_dim.items() if v],
        "customers": ranked(customers, 15),
    }


def _disputes_pack(overall: dict, today: pd.DataFrame, opening: pd.DataFrame, res_m: list[pd.DataFrame],
                   res_day: pd.DataFrame, tot_by_day: dict[str, dict], mdates: list[str],
                   by_dim: dict[str, list[dict]], customers: list[dict], has_reason: bool) -> dict:
    """Deductions only: what is open, what the team cleared (day and month), on which reasons,
    customers and plants, and how old the open deductions are."""
    ded = today[today["type"] == "deduction"].assign(a=lambda x: x["open"].abs())
    open_now = float(ded["a"].sum())
    opening_open = float(opening.loc[opening["type"] == "deduction", "open"].abs().sum())
    resolved_mtd = float(overall.get("deductions_resolved_mtd") or 0.0)
    # opening + new − resolved = open now  →  new raised this month
    new_mtd = max(0.0, open_now - opening_open + resolved_mtd)

    # by reason: open now + resolved day + resolved month to date
    open_by_reason = ded.groupby("deduction_reason").agg(open=("a", "sum"), items=("key", "nunique"))
    resolved = {r["deduction_reason"]: r for r in _reason_table(res_day, res_m, ["deduction_reason"])}
    reasons = []
    for name in sorted(set(open_by_reason.index.astype(str)) | set(resolved)):
        o = open_by_reason.loc[name] if name in open_by_reason.index else None
        rv = resolved.get(name, {})
        rm = float(rv.get("resolved_mtd") or 0.0)
        op = float(o["open"]) if o is not None else 0.0
        reasons.append({"name": name, "deductions": op, "items": int(o["items"]) if o is not None else 0,
                        "deductions_resolved": float(rv.get("resolved") or 0.0), "deductions_resolved_mtd": rm,
                        "deductions_resolved_pct_mtd": rm / (rm + op) if (rm + op) > 0 else None})
    reasons.sort(key=lambda r: -(r["deductions_resolved_mtd"] + r["deductions"]))

    open_by_bucket = []
    if len(ded):
        s = ded.astype({"aging_bucket": str}).groupby("aging_bucket")["a"].sum()
        open_by_bucket = [{"bucket": b, "amount": float(s[b]), "share": float(s[b]) / open_now if open_now else None}
                          for b in order_buckets(s.index) if float(s[b]) > 0.004]

    def ranked(rows: list[dict], limit: int | None = None) -> list[dict]:
        out = [dict(r) for r in rows if (r.get("deductions") or 0) > 0.004 or (r.get("deductions_resolved_mtd") or 0) > 0.004]
        out.sort(key=lambda r: (-(r.get("deductions_resolved_mtd") or 0.0), -(r.get("deductions") or 0.0)))
        for i, r in enumerate(out, 1):
            r["rank"] = i
        return out[:limit] if limit else out

    cum = 0.0
    days = []
    for d in mdates:
        t = tot_by_day[d]
        cum += float(t.get("deductions_resolved") or 0.0)
        days.append({"date": d, "deductions": float(t.get("deductions") or 0.0),
                     "deductions_resolved": float(t.get("deductions_resolved") or 0.0), "deductions_resolved_mtd": cum})
    analysts = by_dim.get("dispute_analyst") or []
    return {
        "kpis": {"deductions": open_now, "items": int(ded["key"].nunique()) if len(ded) else 0,
                 "opening": opening_open, "new_mtd": new_mtd, "resolved_mtd": resolved_mtd,
                 "resolved": float(overall.get("deductions_resolved") or 0.0),
                 "resolved_pct_mtd": overall.get("deductions_resolved_pct_mtd"),
                 "customers": int(ded["customer_no"].nunique()) if len(ded) else 0, "days": len(mdates)},
        "days": days, "has_reason": has_reason, "reasons": reasons, "open_by_bucket": open_by_bucket,
        "analysts": contest_ranked(analysts, "dispute_analyst") if analysts else [],
        "dims": [{"key": k, "label": DIM_LABEL.get(k, k), "rows": ranked(v)} for k, v in by_dim.items()
                 if v and k != "dispute_analyst"],
        "customers": ranked(customers, 15),
    }


# ---------------------------------------------------------------- Summary view (the CFO questions)
# One business dimension (plant by default) broken down customer by customer, for every figure a CFO
# asks about: AR, past due, disputes (deductions) and promises to pay — with the month's flows, how the
# biggest customers trend over the last 30 days, and whether promises actually turned into cash.
CFO_MEASURES = [
    {"key": "open", "label": "Total AR"}, {"key": "past_due", "label": "Past due"},
    {"key": "deductions", "label": "Disputes open"}, {"key": "deductions_resolved_mtd", "label": "Disputes resolved (MTD)"},
    {"key": "ptp", "label": "Promised to pay"}, {"key": "collected_mtd", "label": "Collected (MTD)"},
]
_CFO_KEYS = ["open", "past_due", "deductions", "deductions_items", "ptp", "ptp_current", "ptp_past_due", "ptp_items",
             "collected_mtd", "collected_pastdue_mtd", "deductions_resolved_mtd", "collected_on_promise_mtd", "items"]


def _stock_frame(today: pd.DataFrame) -> pd.DataFrame:
    """Per open item: the stock measures the Summary view sums (AR, past due, disputes, promises)."""
    f = today
    ded = f["type"] == "deduction"
    ptp = f["ptp"] if "ptp" in f.columns else pd.Series(0.0, index=f.index)
    cur = map_unique(f["aging_bucket"].astype(str), lambda u: u.map(_is_current_bucket)).astype(bool) \
        if "aging_bucket" in f.columns else pd.Series(True, index=f.index)
    return pd.DataFrame({
        "open": f["open"], "past_due": f["past"], "deductions": f["open"].abs().where(ded, 0.0),
        "deductions_items": ded.astype(int), "ptp": ptp, "ptp_current": ptp.where(cur, 0.0),
        "ptp_past_due": ptp.where(~cur, 0.0), "ptp_items": (ptp > 0).astype(int), "items": 1,
    }, index=f.index)


def _sum_by(frame: pd.DataFrame, cols: list[str], by: list[str]) -> pd.DataFrame:
    if not len(frame):
        return pd.DataFrame(columns=cols)
    keys = [frame[b].astype(str) for b in by]
    return frame[cols].groupby(keys).sum()


def cfo(snapshots: list[tuple[str, pd.DataFrame]], mapping: dict, analyst_map: dict | None = None,
        as_of: str | None = None, group: str = "plant", filters: list[dict] | None = None,
        prepared: tuple | None = None, per_group: int = 40, trend_top: int = 12, all_customers: bool = False) -> dict:
    dates, parsed, coll_types, detail_by_day, resolved_by_day, _b, notes = prepared or _prepare(snapshots, mapping, analyst_map)
    as_of = as_of or dates[-1]
    if as_of not in dates:
        raise ValueError(f"No snapshot for {as_of}.")
    today_all = parsed[as_of]
    present = _present_dims(today_all)
    keys = {d["key"] for d in present}
    if group not in keys or group == "customer":
        group = next((k for k in ("plant", "region", "bu", "country", "credit_analyst") if k in keys), "credit_analyst")
    mdates = _month_dates(dates, as_of)
    open_day = _opening_day(dates, mdates)
    window = recent_days(dates, as_of)

    today = _apply_filters(today_all, filters)
    stock = _stock_frame(today)
    stock[group], stock["customer"] = today[group].astype(str), today["customer"].astype(str)

    # month-to-date flows, attributed to the group / customer the item sat in when it cleared
    det = pd.concat([_apply_filters(detail_by_day[d], filters) for d in mdates], ignore_index=True) if mdates else _EMPTY_DETAIL
    res = pd.concat([_apply_filters(resolved_by_day[d], filters) for d in mdates], ignore_index=True) if mdates else _EMPTY_RES
    if len(det):
        det = det.assign(
            collected_mtd=det["collected"].astype(float),
            collected_pastdue_mtd=det["collected"].astype(float).where(
                ~map_unique(det["bucket"].astype(str), lambda u: u.map(_is_current_bucket)).astype(bool), 0.0),
            collected_on_promise_mtd=det["collected"].astype(float).where(det["on_promise"].fillna(False).astype(bool), 0.0))
    if len(res):
        res = res.assign(deductions_resolved_mtd=res["resolved"].astype(float))

    flow_det = ["collected_mtd", "collected_pastdue_mtd", "collected_on_promise_mtd"]
    by2 = [group, "customer"]
    stock_cols = ["open", "past_due", "deductions", "deductions_items", "ptp", "ptp_current", "ptp_past_due", "ptp_items", "items"]
    parts = [_sum_by(stock, stock_cols, by2)]
    if len(det):
        parts.append(_sum_by(det, flow_det, by2))
    if len(res):
        parts.append(_sum_by(res, ["deductions_resolved_mtd"], by2))
    gc = pd.concat(parts, axis=1).fillna(0.0) if parts else pd.DataFrame()
    for k in _CFO_KEYS:
        if k not in gc.columns:
            gc[k] = 0.0

    # promises on the month's opening book: how much of what was promised has been paid since
    open_f = _apply_filters(parsed[open_day], filters)
    promised = open_f[open_f["ptp"] > 0] if "ptp" in open_f.columns else open_f.iloc[0:0]
    kept_by = pd.DataFrame(columns=["promised_open", "kept"])
    if len(promised) and open_day != as_of:
        was = promised.groupby("key")["ptp"].sum()
        now = _keyed_open(today_all, None).reindex(was.index).fillna(0.0).clip(lower=0.0)
        first = promised.groupby("key").first()
        pk = pd.DataFrame({"promised_open": was, "kept": (was - now).clip(lower=0.0).clip(upper=was),
                           group: first[group].astype(str), "customer": first["customer"].astype(str)})
        kept_by = pk.groupby(by2)[["promised_open", "kept"]].sum()

    def row(name: str, v: dict, kept: tuple[float, float] | None = None) -> dict:
        r = {"name": name, **{k: float(v.get(k, 0.0)) for k in _CFO_KEYS}}
        for k in ("items", "deductions_items", "ptp_items"):
            r[k] = int(r[k])
        r["pastdue_pct"] = r["past_due"] / r["open"] if r["open"] > 0 else None
        r["deductions_resolved_pct_mtd"] = (r["deductions_resolved_mtd"] / (r["deductions_resolved_mtd"] + r["deductions"])
                                            if (r["deductions_resolved_mtd"] + r["deductions"]) > 0 else None)
        if kept is not None:
            r["promised_open"], r["promised_kept"] = kept
            r["promise_kept_pct"] = kept[1] / kept[0] if kept[0] > 0 else None
        return r

    groups = []
    g_tot = gc.groupby(level=0).sum() if len(gc) else gc
    kept_g = kept_by.groupby(level=0).sum() if len(kept_by) else kept_by
    reasons = _sum_by(today[today["type"] == "deduction"].assign(a=lambda x: x["open"].abs()), ["a"], [group, "deduction_reason"]) \
        if "deduction_reason" in today.columns else pd.DataFrame()
    res_reason = _sum_by(res, ["deductions_resolved_mtd"], [group, "deduction_reason"]) \
        if len(res) and "deduction_reason" in res.columns else pd.DataFrame()
    ptp_f = today[today["ptp"] > 0] if "ptp" in today.columns else today.iloc[0:0]
    ptp_b = _sum_by(ptp_f, ["ptp"], [group, "aging_bucket"]) if len(ptp_f) else pd.DataFrame()
    for gname, v in g_tot.iterrows():
        kg = (float(kept_g.loc[gname, "promised_open"]), float(kept_g.loc[gname, "kept"])) if len(kept_g) and gname in kept_g.index else (0.0, 0.0)
        r = row(str(gname), v.to_dict(), kg)
        sub = gc.loc[gname]
        pick: set = set()
        for k in ("open", "past_due", "deductions", "ptp", "deductions_resolved_mtd", "collected_mtd"):
            top = sub[sub[k] > 0.004].nlargest(per_group, k).index
            pick.update(top)
        cust = []
        for cname in pick:
            kc = (float(kept_by.loc[(gname, cname), "promised_open"]), float(kept_by.loc[(gname, cname), "kept"])) \
                if len(kept_by) and (gname, cname) in kept_by.index else (0.0, 0.0)
            cust.append(row(str(cname), sub.loc[cname].to_dict(), kc))
        r["customers"] = sorted(cust, key=lambda x: -x["open"])
        r["customer_count"] = int((sub["items"] > 0).sum())
        if len(reasons) and gname in reasons.index.get_level_values(0):
            rr = reasons.loc[gname]["a"]
            rs = res_reason.loc[gname]["deductions_resolved_mtd"] if len(res_reason) and gname in res_reason.index.get_level_values(0) else pd.Series(dtype=float)
            names = sorted(set(rr.index) | set(rs.index))
            r["reasons"] = sorted([{"name": str(n), "deductions": float(rr.get(n, 0.0)), "deductions_resolved_mtd": float(rs.get(n, 0.0))}
                                   for n in names], key=lambda x: -(x["deductions"] + x["deductions_resolved_mtd"]))
        else:
            r["reasons"] = []
        r["ptp_by_bucket"] = ({str(b): float(a) for b, a in ptp_b.loc[gname]["ptp"].items() if a > 0.004}
                              if len(ptp_b) and gname in ptp_b.index.get_level_values(0) else {})
        groups.append(r)
    groups.sort(key=lambda x: (_is_unassigned_name(x["name"]), -x["open"]))

    # the whole book, customer by customer (across groups), with change since month start
    c_all = gc.groupby(level=1).sum() if len(gc) else gc
    kept_c = kept_by.groupby(level=1).sum() if len(kept_by) else kept_by
    open_stock = _stock_frame(open_f).assign(customer=open_f["customer"].astype(str))
    c_open = open_stock.groupby("customer")[["open", "past_due", "deductions", "ptp"]].sum()
    customers = []
    pick = set()
    for k in ("open", "past_due", "deductions", "ptp", "deductions_resolved_mtd", "collected_mtd"):
        if len(c_all):
            pick.update(c_all[c_all[k] > 0.004].nlargest(60, k).index)
    for cname in pick:
        kc = (float(kept_c.loc[cname, "promised_open"]), float(kept_c.loc[cname, "kept"])) if len(kept_c) and cname in kept_c.index else (0.0, 0.0)
        r = row(str(cname), c_all.loc[cname].to_dict(), kc)
        for k in ("open", "past_due", "deductions", "ptp"):
            r[f"{k}_vs_start"] = (r[k] - float(c_open[k].get(cname, 0.0))) if open_day != as_of else None
        r["groups"] = int((gc.xs(cname, level=1)["items"] > 0).sum()) if cname in gc.index.get_level_values(1) else 0
        customers.append(r)
    customers.sort(key=lambda x: -x["open"])
    if len(today) and "aging_bucket" in today.columns:
        late = today[today["past"].abs() > 0.004]
        by_b = late.groupby([late["customer"].astype(str), late["aging_bucket"].astype(str)])["past"].sum() if len(late) else pd.Series(dtype=float)
        for c in customers:
            c["past_due_by_bucket"] = ({str(b): float(v) for b, v in by_b.loc[c["name"]].items() if abs(v) > 0.004}
                                       if len(by_b) and c["name"] in by_b.index.get_level_values(0) else {})

    def movers(key: str, rising: bool) -> list[dict]:
        rows = [c for c in customers if c.get(f"{key}_vs_start") not in (None, 0)]
        rows = [c for c in rows if (c[f"{key}_vs_start"] > 0.004 if rising else c[f"{key}_vs_start"] < -0.004)]
        return sorted(rows, key=lambda c: -abs(c[f"{key}_vs_start"]))[:10]

    # 30-day trend for the biggest customers, plus the book's disputes and promises by day
    top_names = [c["name"] for c in customers[:trend_top]]
    series = {n: {"open": [], "past_due": [], "deductions": [], "ptp": []} for n in top_names}
    book = []
    for d in window:
        f = _apply_filters(parsed[d], filters)
        st = _stock_frame(f).assign(customer=f["customer"].astype(str))
        tot = st[["open", "past_due", "deductions", "ptp"]].sum()
        book.append({"date": d, **{k: float(tot[k]) for k in ("open", "past_due", "deductions", "ptp")}})
        by_c = st[st["customer"].isin(top_names)].groupby("customer")[["open", "past_due", "deductions", "ptp"]].sum()
        for n in top_names:
            for k in ("open", "past_due", "deductions", "ptp"):
                series[n][k].append(float(by_c[k].get(n, 0.0)) if n in by_c.index else 0.0)

    full_list = _customers_by_past_due(today) if all_customers else None

    tot = row("Total", gc.sum().to_dict() if len(gc) else {},
              (float(kept_by["promised_open"].sum()), float(kept_by["kept"].sum())) if len(kept_by) else (0.0, 0.0))
    return {
        "as_of": as_of, "month": as_of[:7], "month_start": open_day if open_day != as_of else None,
        "group": group, "group_label": DIM_LABEL.get(group, group),
        "groups_available": [d for d in present if d["key"] != "customer"],
        "measures": CFO_MEASURES, "has_ptp": "ptp" in today_all.columns and bool((today_all["ptp"] > 0).any()),
        "has_reason": "deduction_reason" in today_all.columns and today_all["deduction_reason"].astype(str).nunique() > 1,
        "total": tot, "groups": groups, "customers": customers,
        "customer_count": int(today["customer"].astype(str).nunique()) if len(today) else 0,
        "movers": {"past_due_up": movers("past_due", True), "past_due_down": movers("past_due", False),
                   "deductions_up": movers("deductions", True), "ptp_up": movers("ptp", True)},
        "trend": {"dates": window, "customers": [{"name": n, **series[n]} for n in top_names], "book": book},
        "notes": notes,
        **({"customers_by_past_due": full_list} if full_list is not None else {}),
    }


def _customers_by_past_due(today: pd.DataFrame) -> list[dict]:
    """Every customer with anything past due, largest first, split by aging bucket (for the Excel sheet
    where readers choose how many to show)."""
    if not len(today):
        return []
    f = today.assign(_c=today["customer"].astype(str))
    agg = f.groupby("_c").agg(open=("open", "sum"), past_due=("past", "sum"))
    ded = f["open"].abs().where(f["type"] == "deduction", 0.0).groupby(f["_c"]).sum()
    ptp = f["ptp"].groupby(f["_c"]).sum() if "ptp" in f.columns else pd.Series(dtype=float)
    first = f.groupby("_c").first()
    late = f[f["past"].abs() > 0.004]
    buckets = (late.pivot_table(index="_c", columns=late["aging_bucket"].astype(str), values="past", aggfunc="sum", fill_value=0.0)
               if len(late) and "aging_bucket" in late.columns else pd.DataFrame())
    order = [b for b in order_buckets(list(buckets.columns)) if not _is_current_bucket(b)] if len(buckets.columns) else []
    out = []
    for name, r in agg[agg["past_due"] > 0.004].sort_values("past_due", ascending=False).iterrows():
        row = {"name": name, "customer_no": str(first.at[name, "customer_no"]) if "customer_no" in first.columns else "",
               "credit_analyst": str(first.at[name, "credit_analyst"]) if "credit_analyst" in first.columns else "",
               "past_due": float(r["past_due"]), "open": float(r["open"]),
               "pastdue_pct": float(r["past_due"] / r["open"]) if r["open"] > 0 else None,
               "deductions": float(ded.get(name, 0.0)), "ptp": float(ptp.get(name, 0.0)),
               "buckets": {b: float(buckets.at[name, b]) for b in order if name in buckets.index}}
        out.append(row)
    return out


def leadership(snapshots: list[tuple[str, pd.DataFrame]], mapping: dict, analyst_map: dict | None = None,
               as_of: str | None = None, baseline: dict | None = None, top: int = 10,
               prepared: tuple | None = None, currency: str = "USD") -> dict:
    """The leadership pack, in the management ReportLayout: an overall daily trend, plus credit-analyst,
    dispute-analyst, plant and top-customer breakdowns — each with the headline metrics. Total AR is the
    full amount column (net of credits/deductions), so it ties to SUM(amount) in Excel."""
    dates, parsed, coll_types, detail_by_day, resolved_by_day, buckets, notes = prepared or _prepare(snapshots, mapping, analyst_map)
    as_of = as_of or dates[-1]
    if as_of not in dates:
        raise ValueError(f"No snapshot for {as_of}.")
    idx = dates.index(as_of)
    baseline = baseline or DEFAULT_BASELINE

    mdates = _month_dates(dates, as_of)
    det_m = [detail_by_day[d] for d in mdates]
    res_m = [resolved_by_day[d] for d in mdates]

    prior = dates[idx - 1] if idx > 0 else None
    open_day = _opening_day(dates, mdates)

    def ref_rows(d: str | None, dim: str) -> dict[str, dict]:
        return _ref_rows(parsed, detail_by_day, resolved_by_day, coll_types, baseline, d, dim, None)

    def by(dim: str, limit: int | None = None) -> list[dict]:
        rows = _breakdown_rows(parsed, detail_by_day, resolved_by_day, coll_types, baseline, dates,
                               as_of, dim, None)
        return rows[:limit] if limit else rows

    def day_totals(d: str) -> dict:
        return _totals(aggregate(parsed[d], detail_by_day[d], resolved_by_day[d], "credit_analyst",
                                 coll_types, None, None, baseline, want_buckets=True))

    def present(dim: str) -> bool:
        return dim in parsed[as_of].columns and parsed[as_of][dim].nunique(dropna=True) > 1

    shown = recent_days(dates, as_of)
    tot_by_day = _LazyDict(day_totals)   # only the days a figure actually uses are totalled
    overall = {**_derive(tot_by_day[as_of]),
               **_mtd_team(_flow_rollup(det_m, res_m, "credit_analyst", None)),
               "month": as_of[:7], "mtd_days": len(mdates), "opening_day": open_day}
    _team_rates(overall, list(ref_rows(open_day, "credit_analyst").values()))
    ptp = _ptp_pack(parsed[as_of])
    overall["ptp_current"], overall["ptp_pastdue"] = ptp["current"], ptp["past_due"]
    overall_prior = _derive(tot_by_day[prior]) if prior else None
    customers_all = by("customer")
    # every breakdown once, in full; the page sections below take slices of these
    full = {dim: by(dim) for dim in ("credit_analyst", "dispute_analyst", "region", "country", "plant",
                                     "bu", "customer_group") if dim == "credit_analyst" or present(dim)}
    month = _month_block(tot_by_day, mdates, as_of)
    has_reason = bool(mapping.get("reason_code"))
    ins = _insights_block(parsed, detail_by_day, resolved_by_day, coll_types, baseline, as_of, prior,
                          overall, overall_prior, period_label(as_of), currency, customers_all=customers_all)
    return {
        "as_of": as_of, "prior": prior, "periods": dates, "notes": notes, "buckets": buckets,
        "overall": overall, "overall_prior": overall_prior,
        "month": month,
        "has_reason": has_reason,
        "ptp": ptp,
        "collections": _collections_pack(
            overall, det_m, detail_by_day[as_of],
            {k: full[k] for k in ("region", "country", "plant", "bu", "customer_group", "credit_analyst") if k in full},
            customers_all, month, dates, mdates,
            _opening_pastdue_cleared(parsed[open_day], parsed[as_of], coll_types) if open_day != as_of else None),
        "disputes": _disputes_pack(
            overall, parsed[as_of], parsed[open_day], res_m, resolved_by_day[as_of], tot_by_day, mdates,
            {k: full[k] for k in ("dispute_analyst", "region", "country", "plant", "customer_group") if k in full},
            customers_all, has_reason),
        "reasons": _reason_table(resolved_by_day[as_of], res_m, ["deduction_reason"]),
        "dispute_reasons": _reason_table(resolved_by_day[as_of], res_m, ["dispute_analyst", "deduction_reason"]),
        "credit_analysts": full["credit_analyst"],
        "dispute_analysts": full.get("dispute_analyst", []),
        "has_dispute": present("dispute_analyst"),
        "regions": full.get("region", [])[:30],
        "has_region": present("region"),
        "countries": full.get("country", [])[:30],
        "has_country": present("country"),
        "plants": full.get("plant", [])[:15],
        "has_plant": present("plant"),
        "customers": customers_all[:top],
        "top_customers": customers_all[:5],
        "customers_ranked": customers_all[:100],
        "customer_groups": full.get("customer_group", [])[:top],
        "has_customer_group": present("customer_group"),
        "ptp_items": _ptp_items(parsed[as_of], top=1000), "has_ptp": bool(mapping.get("status")),
        "trend": [{"date": d, **_derive(tot_by_day[d])} for d in shown],
        "aging": _aging(parsed[as_of], mapping, coll_types),
        "insights": ins,
    }


# ---------------------------------------------------------------- inline SVG charts (offline, no libraries)
_C_AR, _C_PD, _C_COLL, _C_DED = "#2f6df6", "#c0372c", "#1f9d57", "#b5852a"
_C_GRID, _C_AXIS, _C_INK = "#e7eaf0", "#8a93a3", "#1a2433"


def _esc(s) -> str:
    return _html.escape(str(s))


def _nice_money(v, cur) -> str:
    return money(v, cur) if isinstance(v, (int, float)) else "—"


def _svg_trend(trend: list[dict], keys: list[tuple[str, str, str]], cur: str, w: int = 760, h: int = 230) -> str:
    """Multi-line chart over the trend days. ``keys`` = [(field, colour, label)]."""
    pts = [t for t in trend]
    if len(pts) < 2:
        return "<p class='muted'>Needs at least two days of uploads to trend.</p>"
    pl, pr, pt_, pb = 62, 16, 16, 28
    n = len(pts)
    vals = [t.get(k) or 0 for k, _, _ in keys for t in pts]
    vmax = max([*vals, 1.0])
    vmin = min([*vals, 0.0])
    span = (vmax - vmin) or 1.0

    def xf(i): return pl + (w - pl - pr) * (i / (n - 1))
    def yf(v): return h - pb - (h - pt_ - pb) * ((v - vmin) / span)

    parts = [f'<svg viewBox="0 0 {w} {h}" width="100%" preserveAspectRatio="xMidYMid meet" role="img">']
    for gi in range(5):
        gv = vmin + span * gi / 4
        gy = yf(gv)
        parts.append(f'<line x1="{pl}" y1="{gy:.1f}" x2="{w - pr}" y2="{gy:.1f}" stroke="{_C_GRID}" stroke-width="1"/>')
        parts.append(f'<text x="{pl - 8}" y="{gy + 4:.1f}" text-anchor="end" font-size="11" fill="{_C_AXIS}">{_esc(money(gv, cur))}</text>')
    for field, color, _label in keys:
        xy = " ".join(f"{xf(i):.1f},{yf(t.get(field) or 0):.1f}" for i, t in enumerate(pts))
        parts.append(f'<polyline points="{xy}" fill="none" stroke="{color}" stroke-width="2.5" stroke-linejoin="round"/>')
        lx, ly = xf(n - 1), yf(pts[-1].get(field) or 0)
        parts.append(f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="3.6" fill="{color}"/>')
    parts.append(f'<text x="{xf(0):.1f}" y="{h - 7}" font-size="11" fill="{_C_AXIS}">{_esc(pts[0]["date"])}</text>')
    parts.append(f'<text x="{xf(n - 1):.1f}" y="{h - 7}" text-anchor="end" font-size="11" fill="{_C_AXIS}">{_esc(pts[-1]["date"])}</text>')
    parts.append("</svg>")
    legend = " ".join(f'<span class="sw" style="background:{c}"></span>{_esc(lb)}' for _, c, lb in keys)
    return "".join(parts) + f'<div class="legend">{legend}</div>'


def _svg_hbars(rows: list[dict], cur: str, value: str = "open", second: str | None = None,
               w: int = 760, rowh: int = 28, limit: int = 12) -> str:
    items = [r for r in rows if (r.get(value) or 0) > 0][:limit]
    if not items:
        return "<p class='muted'>No values to chart.</p>"
    h = rowh * len(items) + 6
    vmax = max((r.get(value) or 0) for r in items) or 1.0
    pl, pr = 158, 96
    barw = w - pl - pr
    parts = [f'<svg viewBox="0 0 {w} {h}" width="100%" preserveAspectRatio="xMidYMid meet" role="img">']
    for i, r in enumerate(items):
        y = i * rowh + 3
        v = r.get(value) or 0
        bw = max(0.0, barw * v / vmax)
        parts.append(f'<text x="{pl - 8}" y="{y + rowh * 0.6:.0f}" text-anchor="end" font-size="12" fill="{_C_INK}">{_esc(str(r.get("name", ""))[:24])}</text>')
        parts.append(f'<rect x="{pl}" y="{y}" width="{bw:.1f}" height="{rowh - 11}" rx="3" fill="{_C_AR}"/>')
        if second:
            sw = max(0.0, barw * (r.get(second) or 0) / vmax)
            parts.append(f'<rect x="{pl}" y="{y}" width="{sw:.1f}" height="{rowh - 11}" rx="3" fill="{_C_PD}"/>')
        parts.append(f'<text x="{pl + bw + 6:.1f}" y="{y + rowh * 0.6:.0f}" font-size="11" fill="{_C_AXIS}">{_esc(money(v, cur))}</text>')
    parts.append("</svg>")
    leg = f'<div class="legend"><span class="sw" style="background:{_C_AR}"></span>AR'
    if second:
        leg += f' <span class="sw" style="background:{_C_PD}"></span>Past due'
    leg += "</div>"
    return "".join(parts) + leg


def _fmt_cell(v, kind: str, cur: str) -> str:
    if kind == "pct":
        return f"{v * 100:.1f}%" if isinstance(v, (int, float)) else "—"
    if kind == "rank":
        return f"{int(v)}" if isinstance(v, (int, float)) else ""
    if kind == "int":
        return f"{int(v):,}" if isinstance(v, (int, float)) else "—"
    if kind == "text":
        return _esc(v if v is not None else "")
    if v is None:                       # e.g. a change vs a day that doesn't exist yet
        return "—"
    return _nice_money(v, cur)


def _table(rows: list[dict], cols: list[tuple[str, str, str]], cur: str) -> str:
    head = "".join(f'<th class="l">{_esc(lbl)}</th>' if kind in ("text", "rank") else f"<th>{_esc(lbl)}</th>"
                   for _k, lbl, kind in cols)
    body = []
    for r in rows:
        tds = []
        for k, _lbl, kind in cols:
            v = r.get("name") if (k in ("name", "date") and "name" in r) else r.get(k)
            cls = ' class="l rank"' if kind == "rank" else (' class="l"' if kind == "text" else "")
            tds.append(f"<td{cls}>{_fmt_cell(v, kind, cur)}</td>")
        body.append("<tr>" + "".join(tds) + "</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def _kpi_cards(overall: dict, prior: dict | None, cur: str) -> str:
    cards = []
    for k, lbl, kind, good_down in _LEAD_METRICS:
        v = overall.get(k)
        disp = f"{v * 100:.1f}%" if (kind == "pct" and isinstance(v, (int, float))) else _nice_money(v, cur)
        delta = ""
        if prior is not None and isinstance(v, (int, float)) and isinstance(prior.get(k), (int, float)):
            d = v - prior[k]
            if abs(d) > (0.0005 if kind == "pct" else 0.5):
                ds = f"{d * 100:+.1f}pp" if kind == "pct" else money(d, cur)
                cls = "flat" if good_down is None else ("good" if (d < 0) == bool(good_down) else "bad")
                arrow = "▲" if d > 0 else "▼"
                delta = f'<span class="delta {cls}">{arrow} {_esc(ds)}</span>'
        cards.append(f'<div class="kpi"><div class="kpi-l">{_esc(lbl)}</div><div class="kpi-v">{_esc(disp)}</div>{delta}</div>')
    return f'<div class="kpis">{"".join(cards)}</div>'


def _svg_waterfall(mv: dict, cur: str, w: int = 780, h: int = 250) -> str:
    """AR-movement waterfall: Opening − Collections ± Net new & adjustments = Closing."""
    if not mv.get("has_prior") or mv.get("opening") is None:
        return ""
    op, coll, nn, cl = mv["opening"], mv["collected"], mv["net_new"], mv["closing"]
    steps = [("Opening AR", op, 0.0, op, _C_AR, "abs"),
             ("Collections", -coll, op, op - coll, _C_COLL, "flow"),
             ("Net new & adj.", nn, op - coll, cl, _C_DED, "flow"),
             ("Closing AR", cl, 0.0, cl, "#1f3a5f", "abs")]
    marks = [0.0] + [s[2] for s in steps] + [s[3] for s in steps]
    vmax, vmin = max(marks), min(marks)
    span = (vmax - vmin) or 1.0
    pl, pr, pt, pb = 10, 10, 26, 46
    pw, ph = w - pl - pr, h - pt - pb
    n = len(steps)
    bw = pw / n * 0.56
    cx = lambda i: pl + pw * (i + 0.5) / n          # noqa: E731
    yv = lambda v: pt + ph * (1 - (v - vmin) / span)  # noqa: E731
    out = [f'<svg viewBox="0 0 {w} {h}" width="100%" preserveAspectRatio="xMidYMid meet" '
           f'font-family="inherit" role="img" aria-label="AR movement waterfall">']
    out.append(f'<line x1="{pl}" y1="{yv(0):.1f}" x2="{w - pr}" y2="{yv(0):.1f}" stroke="#e7eaf0"/>')
    for i, (lbl, delta, base, top, color, kind) in enumerate(steps):
        x = cx(i) - bw / 2
        y0, y1 = yv(base), yv(top)
        ytop, hgt = min(y0, y1), max(abs(y1 - y0), 2.0)
        out.append(f'<rect x="{x:.1f}" y="{ytop:.1f}" width="{bw:.1f}" height="{hgt:.1f}" rx="3" fill="{color}"/>')
        txt = (("+" if delta >= 0 else "−") + money(abs(delta), cur)) if kind == "flow" else money(top, cur)
        out.append(f'<text x="{cx(i):.1f}" y="{ytop - 7:.1f}" text-anchor="middle" font-size="12" '
                   f'font-weight="600" fill="#1a2433">{_esc(txt)}</text>')
        out.append(f'<text x="{cx(i):.1f}" y="{h - pb + 18:.1f}" text-anchor="middle" font-size="11.5" '
                   f'fill="#5b6b82">{_esc(lbl)}</text>')
        if i < n - 1:
            out.append(f'<line x1="{cx(i) + bw / 2:.1f}" y1="{y1:.1f}" x2="{cx(i + 1) - bw / 2:.1f}" '
                       f'y2="{y1:.1f}" stroke="#b7c0cf" stroke-dasharray="3 3"/>')
    out.append("</svg>")
    return "".join(out)


def _insights_html(ins: dict, cur: str) -> str:
    """Executive summary block: narrative bullets + waterfall + ratio tiles + attention list."""
    if not ins:
        return ""
    narr, mv, ratio, rsk = ins["narrative"], ins["movement"], ins["ratios"], ins["risk"]
    bullets = "".join(
        f'<li class="ins {b["tone"]}"><span class="dot"></span>{_esc(b["text"])}</li>'
        for b in narr["bullets"])
    tiles = []
    for lbl, val in (
        ("Past due", f'{ratio["pastdue_pct"] * 100:.1f}%' if ratio.get("pastdue_pct") is not None else "—"),
        ("Collections attainment", f'{ratio["attainment"] * 100:.0f}%' if ratio.get("attainment") is not None else "—"),
        ("Top-5 concentration", f'{ratio["top5_pct"] * 100:.0f}%' if ratio.get("top5_pct") is not None else "—"),
        ("Deductions cleared", f'{ratio["resolved_pct"] * 100:.0f}%' if ratio.get("resolved_pct") is not None else "—"),
        ("Open accounts", f'{int(ratio["accounts"]):,}' if ratio.get("accounts") else "—"),
        ("Customers", f'{int(ratio["customers"]):,}' if ratio.get("customers") else "—"),
    ):
        tiles.append(f'<div class="rtile"><div class="rt-l">{_esc(lbl)}</div><div class="rt-v">{_esc(val)}</div></div>')
    att = []
    for m in rsk.get("rising_pastdue", [])[:4]:
        att.append(f'<li><span class="al-up">▲ {money(m["d_past"], cur)}</span> '
                   f'<b>{_esc(m["name"])}</b> — past due now {money(m.get("past_due"), cur)}</li>')
    for m in rsk.get("off_target", [])[:3]:
        a = m.get("attainment")
        att.append(f'<li><span class="al-off">◎ {f"{a * 100:.0f}%" if a is not None else "—"}</span> '
                   f'<b>{_esc(m["name"])}</b> — below collections target</li>')
    attention = (f'<div class="card att"><h3>Needs attention</h3><ul class="attlist">{"".join(att)}</ul></div>'
                 if att else "")
    wf = _svg_waterfall(mv, cur)
    wf_card = (f'<div class="card"><h3>AR movement — opening to closing</h3>{wf}</div>' if wf else "")
    return (
        "<h2>Executive summary</h2>"
        f'<div class="headline">{_esc(narr["headline"])}</div>'
        f'<div class="ins-grid"><ul class="inslist">{bullets}</ul>'
        f'<div class="rtiles">{"".join(tiles)}</div></div>'
        f"{wf_card}{attention}")


_EXPORT_CSS = """
*{box-sizing:border-box}
body{font:13.5px -apple-system,BlinkMacSystemFont,'Segoe UI',system-ui,sans-serif;margin:0;color:#1a2433;background:#fff}
.wrap{max-width:1000px;margin:0 auto;padding:36px 32px 64px}
.rpt-head{border-bottom:2px solid #1f3a5f;padding-bottom:14px;margin-bottom:8px}
.rpt-head h1{font-size:22px;margin:0 0 3px;letter-spacing:-.01em}
.rpt-head .sub{color:#5b6b82;font-size:13px}
h2{font-size:15px;margin:30px 0 10px;padding-top:8px;border-top:1px solid #eceef2;color:#1f3a5f;text-transform:uppercase;letter-spacing:.04em}
.kpis{display:grid;grid-template-columns:repeat(7,1fr);gap:8px;margin:6px 0 14px}
.kpi{border:1px solid #e7eaf0;border-radius:9px;padding:9px 10px;background:#fbfcfe}
.kpi-l{font-size:10.5px;color:#7a8699;text-transform:uppercase;letter-spacing:.03em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kpi-v{font-size:16px;font-weight:650;margin-top:3px;font-variant-numeric:tabular-nums}
.delta{font-size:11px;font-weight:600;display:inline-block;margin-top:2px}
.delta.good{color:#1f9d57}.delta.bad{color:#c0372c}.delta.flat{color:#8a93a3}
.card{border:1px solid #eceef2;border-radius:11px;padding:14px 16px;margin:12px 0}
.card h3{margin:0 0 8px;font-size:13px;color:#43506a}
table{border-collapse:collapse;width:100%;margin-top:6px;font-variant-numeric:tabular-nums}
th,td{padding:6px 9px;border-bottom:1px solid #eceef2;text-align:right;white-space:nowrap;font-size:12.5px}
th{background:#1f3a5f;color:#fff;font-weight:600}
td.l,th.l{text-align:left}
td.rank,th.rank{width:30px;color:#8a93a3;font-variant-numeric:tabular-nums}
tbody tr:nth-child(even){background:#fafbfc}
.legend{font-size:11.5px;color:#5b6b82;margin-top:6px}
.sw{display:inline-block;width:10px;height:10px;border-radius:2px;vertical-align:-1px;margin:0 4px 0 10px}
.sw:first-child{margin-left:0}
.muted{color:#8a93a3;font-size:12.5px}
.note{background:#fdf4dc;border:1px solid #9a6700;color:#6b4e00;border-radius:7px;padding:7px 11px;font-size:12px;margin:4px 0}
.headline{font-size:15px;font-weight:650;color:#17304f;margin:4px 0 12px;line-height:1.4}
.ins-grid{display:grid;grid-template-columns:1.6fr 1fr;gap:16px;align-items:start;margin-bottom:6px}
@media(max-width:760px){.ins-grid{grid-template-columns:1fr}}
.inslist{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:7px}
.ins{position:relative;padding-left:18px;font-size:13px;line-height:1.45;color:#2b3a52}
.ins .dot{position:absolute;left:2px;top:6px;width:8px;height:8px;border-radius:99px;background:#8a93a3}
.ins.good .dot{background:#1f9d57}.ins.bad .dot{background:#c0372c}.ins.warn .dot{background:#b5852a}
.rtiles{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.rtile{border:1px solid #e7eaf0;border-radius:9px;padding:9px 11px;background:#fbfcfe}
.rt-l{font-size:10.5px;color:#7a8699;text-transform:uppercase;letter-spacing:.03em}
.rt-v{font-size:17px;font-weight:650;margin-top:2px;font-variant-numeric:tabular-nums}
.att h3{color:#8a3a2f}
.attlist{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:5px;font-size:12.5px}
.attlist li{display:flex;gap:8px;align-items:baseline}
.al-up{color:#c0372c;font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap}
.al-off{color:#b5852a;font-weight:600;white-space:nowrap}
.foot{margin-top:28px;color:#9aa3b2;font-size:11px;border-top:1px solid #eceef2;padding-top:10px}
.pdfbar{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:12px;flex-wrap:wrap;
  background:#1f3a5f;color:#fff;padding:9px 18px;font-size:13px}
.pdfbar button{font:inherit;font-weight:600;cursor:pointer;background:#fff;color:#1f3a5f;border:0;
  border-radius:7px;padding:6px 14px}
.pdfbar button:hover{background:#eef3fb}
.pdfbar-hint{color:#ccd7e6;font-size:12px}
@media print{.pdfbar{display:none}.wrap{max-width:none;padding:0 6mm}h2{page-break-after:avoid}.card,table{page-break-inside:avoid}@page{margin:12mm}}
@media(max-width:760px){.kpis{grid-template-columns:repeat(3,1fr)}}
"""


def to_html(report: dict, company: str = "", currency: str = "USD") -> str:
    """The leadership report as a printable page (Save as PDF): overall trend, credit-analyst,
    dispute-analyst, plant and top-customer tables — exactly the ReportLayout — with inline SVG charts.
    Pure HTML + SVG, no external libraries, opens offline."""
    cur = currency
    title = company or "AR leadership report"
    trend = report.get("trend", [])
    overall, prior = report.get("overall", {}), report.get("overall_prior")
    gen = datetime.now().strftime("%Y-%m-%d %H:%M")
    notes = "".join(f'<div class="note">{_esc(n)}</div>' for n in report.get("notes", []))

    ar_pd = _svg_trend(trend, [("open", _C_AR, "Total AR"), ("past_due", _C_PD, "Past due")], cur)
    flows = _svg_trend(trend, [("collected", _C_COLL, "Collected"),
                               ("deductions_resolved", _C_DED, "Deductions cleared")], cur)

    def section(heading: str, rows: list[dict], cols, chart_val: str = "open", second: str | None = "past_due") -> str:
        if not rows:
            return ""
        chart = _svg_hbars(rows, cur, chart_val, second)
        measure = next((lbl for k, lbl, _ki in cols if k == chart_val), "Total AR")
        return (f"<h2>{_esc(heading)}</h2>"
                f'<div class="card"><h3>{_esc(measure)} — ranked high to low</h3>{chart}</div>'
                f"{_table(rows, cols, cur)}")

    def lead(label: str) -> list[tuple]:
        return _cols_named(label, _COLS_LEADER)

    month = report.get("month") or {}
    mdays = month.get("days") or []
    month_sec = ""
    if mdays:
        cmp_rows = [{"name": lbl, **month["compare"][k]} for k, lbl in _MONTH_LABELS if k in month.get("compare", {})]
        month_sec = (
            f"<h2>Month trend — {_esc(period_label(month['as_of']))}</h2>"
            f'<div class="sub"><b>{month.get("days_uploaded", 0)}</b> day(s) uploaded this month, starting '
            f"{_esc(month.get('first_day', ''))}. Changes are shown against the last uploaded day and "
            f"against the first day of the month.</div>"
            f'<div class="card"><h3>Total AR &amp; past due by day</h3>'
            f'{_svg_trend(mdays, [("open", _C_AR, "Total AR"), ("past_due", _C_PD, "Past due")], cur)}</div>'
            f'<div class="card"><h3>Collected by day and month-to-date</h3>'
            f'{_svg_trend(mdays, [("collected", _C_COLL, "Collected (day)"), ("collected_mtd", _C_AR, "Collected (MTD)")], cur)}</div>'
            f'<div class="card"><h3>Where the month stands now</h3>'
            f'{_table(cmp_rows, [("name", "Measure", "text"), ("value", "Today", "money"), ("vs_prior", "vs last day", "money"), ("vs_start", "vs month start", "money")], cur)}</div>'
            f'<div class="card"><h3>Day by day</h3>{_table(mdays, _COLS_MONTH, cur)}</div>')

    disp = section("By dispute analyst — ranked by % of deductions resolved (MTD)",
                   contest_ranked(report.get("dispute_analysts", []), "dispute_analyst"), _COLS_DISPUTE_LEADER,
                   "deductions_resolved_mtd", "deductions") if report.get("has_dispute") else ""
    reasons = ""
    if report.get("has_reason"):
        reasons = (f'<h2>Deductions resolved by reason</h2>'
                   f'<div class="card"><h3>Reason codes on the cleared deductions</h3>'
                   f"{_table(report.get('reasons', []), _COLS_REASON, cur)}</div>"
                   f'<div class="card"><h3>By dispute analyst and reason</h3>'
                   f"{_table(report.get('dispute_reasons', []), _COLS_DISP_REASON, cur)}</div>")
    region = section("By region", report.get("regions", []), lead("Region"), "open", "past_due") \
        if report.get("has_region") else ""
    country = section("By country", report.get("countries", []), lead("Country"), "open", "past_due") \
        if report.get("has_country") else ""
    plant = section("By plant", report.get("plants", []), lead("Plant")) if report.get("has_plant") else ""
    top5 = section("Top 5 customers", report.get("top_customers", []), lead("Customer"), "collected_mtd", "collected")
    cust = section("Top customers", report.get("customers", []), lead("Customer"))
    cg = section("By customer group", report.get("customer_groups", []), lead("Customer group")) \
        if report.get("has_customer_group") else ""

    ptp_items = report.get("ptp_items") or []
    ptp = ""
    if report.get("has_ptp") and ptp_items:
        prows = [{**it, "rank": i} for i, it in enumerate(ptp_items, 1)]
        ptp_total = sum(float(it.get("amount") or 0) for it in ptp_items)
        pchart = _svg_hbars([{"name": it["customer"], "open": it["amount"]} for it in ptp_items[:15]],
                            cur, "open", None)
        ptp = (f'<h2>Promise to pay</h2>'
               f'<div class="sub">{len(ptp_items)} account(s) flagged by collectors · '
               f'<b>{_esc(_nice_money(ptp_total, cur))}</b> promised</div>'
               f'<div class="card"><h3>Promised to pay by customer — ranked high to low</h3>{pchart}</div>'
               f"{_table(prows, _COLS_PTP, cur)}")

    # month to date + promise to pay, right under the headline figures
    pk = report.get("ptp") or {}
    mtd_items = [("Collected (MTD)", _nice_money(overall.get("collected_mtd"), cur)),
                 ("From past due (MTD)", _nice_money(overall.get("collected_pastdue_mtd"), cur)),
                 ("Deductions resolved (MTD)", _nice_money(overall.get("deductions_resolved_mtd"), cur))]
    if report.get("has_ptp"):
        mtd_items += [("Promised to pay", _nice_money(pk.get("total", overall.get("ptp")), cur)),
                      ("Promised · not yet due", _nice_money(pk.get("current"), cur)),
                      ("Promised · already past due", _nice_money(pk.get("past_due"), cur))]
    mtd_kpis = '<div class="kpis">' + "".join(
        f'<div class="kpi"><div class="kpi-l">{_esc(lbl)}</div><div class="kpi-v">{_esc(v)}</div></div>'
        for lbl, v in mtd_items) + "</div>"

    co = report.get("collections") or {}
    coll_sec = ""
    if co:
        ck = co.get("kpis", {})
        opd = co.get("opening_pastdue") or {}
        opd_line = (f'<div class="sub">Month-start past due cleared: <b>{opd["pct"] * 100:.1f}%</b> — '
                    f'{_esc(_nice_money(opd.get("cleared"), cur))} of {_esc(_nice_money(opd.get("opening_past_due"), cur))}</div>'
                    if isinstance(opd.get("pct"), (int, float)) else "")
        gaps = [d for d in co.get("days", []) if (d.get("gap_days") or 0) > 1]
        gap_line = ('<div class="note">' + "; ".join(
            f"{_esc(d['date'])} covers {d['gap_days']} days of collections (since {_esc(d.get('since') or '')}) — no uploads in between"
            for d in gaps) + ".</div>") if gaps else ""
        coll_sec = ("<h2>Collections — month to date</h2>"
                    f'<div class="sub">{_esc(_nice_money(ck.get("collected_mtd"), cur))} collected this month, '
                    f'{_esc(_nice_money(ck.get("collected_pastdue_mtd"), cur))} of it from past due · '
                    f'{ck.get("paying_customers", 0)} customer(s) paid</div>'
                    f"{opd_line}{gap_line}"
                    f'<div class="card"><h3>How the cash came in — against the due date</h3>'
                    f'{_table(co.get("timing", []), _COLS_TIMING, cur)}</div>'
                    f'<div class="card"><h3>Aging bucket on the previous upload</h3>'
                    f'{_table(co.get("by_bucket", []), _cols_named("Aging bucket", _COLS_BUCKET), cur)}</div>')
        for d in co.get("dims", []):
            coll_sec += section(f"Collected by {d['label'].lower()}", d["rows"], _cols_named(d["label"], _COLS_COLLECT),
                                "collected_mtd", "collected_pastdue_mtd")
        coll_sec += section("Customers who paid the most this month", co.get("customers", []),
                            _cols_named("Customer", _COLS_COLLECT), "collected_mtd", "collected_pastdue_mtd")
    di = report.get("disputes") or {}
    disp_sec = ""
    if di:
        dk = di.get("kpis", {})
        rp = dk.get("resolved_pct_mtd")
        disp_sec = ("<h2>Disputes — deductions</h2>"
                    f'<div class="sub">{_esc(_nice_money(dk.get("resolved_mtd"), cur))} resolved this month'
                    f'{f" ({rp * 100:.1f}% of deductions worked)" if isinstance(rp, (int, float)) else ""} · '
                    f'{_esc(_nice_money(dk.get("deductions"), cur))} still open on {dk.get("items", 0)} item(s) · '
                    f'{_esc(_nice_money(dk.get("new_mtd"), cur))} new this month</div>')
        if di.get("analysts"):
            disp_sec += section("Dispute analysts — ranked by % resolved (MTD)", di["analysts"],
                                _cols_named("Dispute analyst", _COLS_DISP_GROUP), "deductions_resolved_mtd", "deductions")
        if di.get("reasons"):
            disp_sec += section("By deduction reason", di["reasons"], _COLS_REASON_FULL,
                                "deductions_resolved_mtd", "deductions")
        if di.get("open_by_bucket"):
            disp_sec += (f'<div class="card"><h3>How old the open deductions are</h3>'
                         f'{_table(di["open_by_bucket"], _COLS_BUCKET, cur)}</div>')
        for d in di.get("dims", []):
            disp_sec += section(f"Deductions by {d['label'].lower()}", d["rows"], _cols_named(d["label"], _COLS_DISP_GROUP),
                                "deductions_resolved_mtd", "deductions")
        disp_sec += section("Customers with the most deductions", di.get("customers", []),
                            _cols_named("Customer", _COLS_DISP_GROUP), "deductions", "deductions_resolved_mtd")
    if pk.get("by_bucket"):
        pcols, prow2 = ptp_analyst_layout(pk)
        ptp_b = ('<div class="card"><h3>Promise to pay by aging bucket — when it should be collected</h3>'
                 f"{_table(pk['by_bucket'], _COLS_PTP_BUCKET, cur)}</div>"
                 f'<div class="card"><h3>Promise to pay by credit analyst and bucket</h3>{_table(prow2, pcols, cur)}</div>')
        ptp = (ptp[: ptp.index("</div>") + 6] + ptp_b + ptp[ptp.index("</div>") + 6:]) if ptp else ""

    return (
        "<!doctype html><html><head><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width,initial-scale=1">'
        f"<title>{_esc(title)} — AR leadership report</title><style>{_EXPORT_CSS}</style></head><body>"
        '<div class="pdfbar"><span>Leadership report</span>'
        '<button type="button" onclick="window.print()">⤓ Save as PDF</button>'
        '<span class="pdfbar-hint">Choose “Save as PDF” (or “Microsoft Print to PDF”) in the print dialog.</span></div>'
        "<div class=wrap>"
        f'<div class="rpt-head"><h1>{_esc(title)}</h1>'
        f'<div class="sub">AR leadership report · as of <b>{_esc(report.get("as_of", ""))}</b>'
        f' · {len(report.get("periods", []))} day(s) of history · generated {_esc(gen)}</div></div>'
        f"{notes}"
        f"{_insights_html(report.get('insights'), cur)}"
        "<h2>Overall</h2>"
        f"{_kpi_cards(overall, prior, cur)}"
        f"{mtd_kpis}"
        f'<div class="card"><h3>Total AR &amp; past due by day</h3>{ar_pd}</div>'
        f'<div class="card"><h3>Collected &amp; deductions cleared by day</h3>{flows}</div>'
        f'<div class="card"><h3>Daily summary (overall)</h3>{_table(trend, _COLS_TREND, cur)}</div>'
        f"{month_sec}"
        f"{coll_sec}{disp_sec}"
        f"{top5}{region}{country}"
        "<h2>By credit analyst</h2>"
        f'<div class="card"><h3>Total AR by analyst (past due overlaid)</h3>{_svg_hbars(report.get("credit_analysts", []), cur, "open", "past_due")}</div>'
        f"<div class=\"sub\">Ranked by % of portfolio collected from past due, month to date (past due collected "
        f"this month ÷ the analyst's Total AR at the start of the month).</div>"
        f"{_table(contest_ranked(report.get('credit_analysts', []), 'credit_analyst'), lead('Credit analyst'), cur)}"
        f"{disp}{reasons}{plant}{cg}{cust}{ptp}"
        f'<div class="foot">CloseLoop AR · generated {_esc(gen)} · figures in {_esc(cur)}. '
        "Total AR is the full open-item amount column (net of credit memos and deductions); past due is "
        "whatever is not current or future; collected and deductions-cleared are the day-on-day drops.</div>"
        "</div>"
        # When opened as the PDF export (?print=1) bring up the browser's print dialog, where the user
        # picks "Save as PDF". Done after load so the inline SVG charts are laid out first.
        "<script>if(location.search.indexOf('print=1')>-1){window.addEventListener('load',function(){"
        "setTimeout(function(){window.print();},400);});}</script>"
        "</body></html>")


def _xl_value(r: dict, key: str, kind: str):
    v = r.get("name") if (key in ("name", "date") and "name" in r) else r.get(key)
    if kind == "text":
        return "" if v is None else str(v)
    if kind == "pct":
        return round(v, 4) if isinstance(v, (int, float)) else None
    if kind in ("int", "rank"):
        return int(v) if isinstance(v, (int, float)) else None
    if v is None:
        return None
    return v if isinstance(v, (int, float)) else 0


def to_excel(report: dict, company: str = "", currency: str = "USD") -> bytes:
    """The leadership pack as a multi-sheet workbook in the ReportLayout: Summary (overall KPIs + daily
    trend with a line and a bar chart), then By credit analyst / By dispute analyst / By plant / By
    customer group / Top customers — each with the right columns and an AR bar chart. Figures are the
    real values (full precision), Total AR = the whole amount column."""
    import io

    from openpyxl import Workbook
    from openpyxl.chart import BarChart, LineChart, Reference
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    cur = currency
    head_fill = PatternFill("solid", fgColor="1F3A5F")
    head_font = Font(color="FFFFFF", bold=True)
    title_font = Font(bold=True, size=14)
    sub_font = Font(color="5B6B82", size=10)
    money_fmt, pct_fmt, int_fmt = "#,##0", "0.0%", "#,##0"
    as_of = report.get("as_of", "")
    wb = Workbook()

    def fmt_for(kind):
        return {"pct": pct_fmt, "int": int_fmt, "rank": "0", "text": None}.get(kind, money_fmt)

    def write_table(ws, top_row, cols, rows):
        for i, (_k, lbl, _kind) in enumerate(cols, 1):
            c = ws.cell(top_row, i, lbl)
            c.fill, c.font, c.alignment = head_fill, head_font, Alignment(horizontal="center", wrap_text=True)
        for ri, r in enumerate(rows, top_row + 1):
            for ci, (k, _lbl, kind) in enumerate(cols, 1):
                cell = ws.cell(ri, ci, _xl_value(r, k, kind))
                if fmt_for(kind):
                    cell.number_format = fmt_for(kind)
        for ci, (_k, _lbl, kind) in enumerate(cols, 1):
            ws.column_dimensions[get_column_letter(ci)].width = 5 if kind == "rank" else (26 if kind == "text" else 16)
        return top_row + len(rows)  # last data row

    def ar_bar(ws, header_row, last_row, cols, title="Total AR (ranked)", chart_key=None):
        if last_row <= header_row:
            return
        keys = [k for k, _l, _ki in cols]
        kinds = [ki for _k, _l, ki in cols]
        cat_col = (kinds.index("text") + 1) if "text" in kinds else 1
        val_key = chart_key if chart_key in keys else next(
            (k for k in ("open", "deductions_resolved_mtd") if k in keys), None)
        if chart_key in keys and title == "Total AR (ranked)":
            title = next(lbl for k, lbl, _ki in cols if k == chart_key)
        val_col = (keys.index(val_key) + 1) if val_key else cat_col + 1
        if val_key == "deductions_resolved_mtd" and title == "Total AR (ranked)":
            title = "Deductions resolved, month to date"
        chart = BarChart()
        chart.type = "bar"
        chart.title = title
        chart.height = min(2.2 + 0.45 * (last_row - header_row), 18)
        chart.width = 11
        chart.add_data(Reference(ws, min_col=val_col, min_row=header_row, max_row=last_row), titles_from_data=True)
        chart.set_categories(Reference(ws, min_col=cat_col, min_row=header_row + 1, max_row=last_row))
        chart.legend = None
        ws.add_chart(chart, f"{get_column_letter(len(cols) + 2)}{header_row}")

    def dim_sheet(name, rows, cols, chart_key=None, note=None):
        if not rows:
            return
        ws = wb.create_sheet(name[:31])
        ws.cell(1, 1, f"{company} — {name}").font = title_font
        ws.cell(2, 1, note or f"As of {as_of} · figures in {cur}").font = sub_font
        last = write_table(ws, 4, cols, rows)
        ws.freeze_panes = ws.cell(5, 1)
        ar_bar(ws, 4, last, cols, chart_key=chart_key)

    # ---- Executive summary sheet (first): narrative + key ratios + AR movement + attention
    ins = report.get("insights") or {}
    if ins:
        xs = wb.active
        xs.title = "Executive summary"
        bold12 = Font(bold=True, size=12)
        xs.cell(1, 1, f"{company} — Executive summary").font = title_font
        xs.cell(2, 1, f"As of {as_of} · figures in {cur}").font = sub_font
        xs.cell(4, 1, ins["narrative"]["headline"]).font = Font(bold=True, size=11)
        r = 6
        xs.cell(r, 1, "Key figures").font = bold12
        r += 1
        ratio, mv = ins["ratios"], ins["movement"]
        kf = [("Total AR", mv.get("closing"), money_fmt),
              ("Day-on-day change", mv.get("d_open"), money_fmt),
              ("Past due", mv.get("past_due"), money_fmt),
              ("Past due %", ratio.get("pastdue_pct"), pct_fmt),
              ("Collected", ratio.get("collected"), money_fmt),
              ("Collections attainment", ratio.get("attainment"), pct_fmt),
              ("Top-5 concentration", ratio.get("top5_pct"), pct_fmt),
              ("Deductions cleared %", ratio.get("resolved_pct"), pct_fmt),
              ("Open accounts", ratio.get("accounts"), int_fmt),
              ("Customers", ratio.get("customers"), int_fmt),
              ("Collected (MTD)", ratio.get("collected_mtd"), money_fmt),
              ("Collected from past due (MTD)", ratio.get("collected_pastdue_mtd"), money_fmt),
              ("Deductions resolved (MTD)", ratio.get("deductions_resolved_mtd"), money_fmt)]
        if report.get("has_ptp"):
            pk0 = report.get("ptp") or {}
            kf += [("Promised to pay", pk0.get("total", ratio.get("ptp")), money_fmt),
                   ("Promised · not yet due", pk0.get("current"), money_fmt),
                   ("Promised · already past due", pk0.get("past_due"), money_fmt)]
        for lbl, val, f in kf:
            xs.cell(r, 1, lbl)
            c = xs.cell(r, 2, val if isinstance(val, (int, float)) else None)
            c.number_format = f
            r += 1
        r += 1
        xs.cell(r, 1, "What the numbers say").font = bold12
        r += 1
        for b in ins["narrative"]["bullets"]:
            xs.cell(r, 1, "• " + b["text"])
            r += 1
        r += 1
        # AR movement table + bar chart
        mv_row = r
        xs.cell(r, 1, "AR movement").font = bold12
        r += 1
        for i, lbl in enumerate(("Step", "Amount"), 1):
            c = xs.cell(r, i, lbl)
            c.fill, c.font = head_fill, head_font
        r += 1
        steps = [("Opening AR", mv.get("opening")), ("Collections (−)", -(mv.get("collected") or 0)),
                 ("Net new & adjustments", mv.get("net_new")), ("Closing AR", mv.get("closing"))]
        mv_data_top = r
        for lbl, val in steps:
            xs.cell(r, 1, lbl)
            xs.cell(r, 2, val if isinstance(val, (int, float)) else None).number_format = money_fmt
            r += 1
        if mv.get("has_prior"):
            mvchart = BarChart()
            mvchart.title = "AR movement (opening → closing)"
            mvchart.height, mvchart.width = 8, 13
            mvchart.add_data(Reference(xs, min_col=2, min_row=mv_data_top - 1, max_row=r - 1), titles_from_data=True)
            mvchart.set_categories(Reference(xs, min_col=1, min_row=mv_data_top, max_row=r - 1))
            mvchart.legend = None
            xs.add_chart(mvchart, f"D{mv_row}")
        r += 1
        att = (ins["risk"].get("rising_pastdue", []) or [])[:6]
        if att:
            xs.cell(r, 1, "Needs attention — biggest past-due increases").font = bold12
            r += 1
            for i, lbl in enumerate(("Credit analyst", "Past-due increase", "Past due now"), 1):
                c = xs.cell(r, i, lbl)
                c.fill, c.font = head_fill, head_font
            r += 1
            for m in att:
                xs.cell(r, 1, m["name"])
                xs.cell(r, 2, m.get("d_past")).number_format = money_fmt
                xs.cell(r, 3, m.get("past_due")).number_format = money_fmt
                r += 1
        xs.column_dimensions["A"].width = 46
        for c in "BC":
            xs.column_dimensions[c].width = 18
        ws = wb.create_sheet("Summary")
    else:
        ws = wb.active
        ws.title = "Summary"

    # ---- Summary sheet: overall KPIs + daily trend + charts
    ws.cell(1, 1, f"{company} — AR leadership summary").font = title_font
    ws.cell(2, 1, f"As of {as_of} · figures in {cur}").font = sub_font
    ws.cell(4, 1, "Overall").font = Font(bold=True, size=12)
    overall, prior = report.get("overall", {}) or {}, report.get("overall_prior") or {}
    for i, lbl in enumerate(("Metric", "Today", "Prior day", "Change"), 1):
        c = ws.cell(5, i, lbl)
        c.fill, c.font, c.alignment = head_fill, head_font, Alignment(horizontal="center")
    srow = 6
    for k, lbl, kind in _COLS_TREND[1:]:  # same measures as the trend, minus Date
        ws.cell(srow, 1, lbl)
        tv, pv = overall.get(k), prior.get(k)
        f = fmt_for(kind)
        ws.cell(srow, 2, _xl_value(overall, k, kind)).number_format = f
        ws.cell(srow, 3, _xl_value(prior, k, kind) if prior else None).number_format = f
        if isinstance(tv, (int, float)) and isinstance(pv, (int, float)):
            ws.cell(srow, 4, round(tv - pv, 4) if kind == "pct" else (tv - pv)).number_format = f
        srow += 1
    ws.column_dimensions["A"].width = 24
    for c in "BCD":
        ws.column_dimensions[c].width = 16

    trend = report.get("trend", [])
    trow = srow + 2
    ws.cell(trow - 1, 1, "Daily summary (overall)").font = Font(bold=True, size=12)
    last = write_table(ws, trow, _COLS_TREND, trend)
    ws.column_dimensions["A"].width = 14
    if len(trend) >= 2:
        line = LineChart()
        line.title = "Total AR & past due by day"
        line.height, line.width = 8, 15
        line.add_data(Reference(ws, min_col=2, min_row=trow, max_row=last), titles_from_data=True)  # Total AR
        line.add_data(Reference(ws, min_col=3, min_row=trow, max_row=last), titles_from_data=True)  # Past due
        line.set_categories(Reference(ws, min_col=1, min_row=trow + 1, max_row=last))
        ws.add_chart(line, f"{get_column_letter(len(_COLS_TREND) + 2)}{trow}")
        bar = BarChart()
        bar.title = "Collected by day"
        bar.height, bar.width = 8, 15
        bar.add_data(Reference(ws, min_col=5, min_row=trow, max_row=last), titles_from_data=True)  # Collected
        bar.set_categories(Reference(ws, min_col=1, min_row=trow + 1, max_row=last))
        bar.legend = None
        ws.add_chart(bar, f"{get_column_letter(len(_COLS_TREND) + 2)}{trow + 17}")

    def lead(label: str) -> list[tuple]:
        return _cols_named(label, _COLS_LEADER)

    month = report.get("month") or {}
    if month.get("days"):
        dim_sheet("Month trend", month["days"], _COLS_MONTH)
        mw = wb.create_sheet("Month comparison")
        mw.cell(1, 1, f"{company} — month so far: changes vs last day and vs month start").font = title_font
        mw.cell(2, 1, f"{month.get('days_uploaded', 0)} day(s) uploaded in {month.get('month', '')} · "
                      f"figures in {cur}").font = sub_font
        cmp_rows = [{"name": lbl, **month["compare"][k]} for k, lbl in _MONTH_LABELS if k in month.get("compare", {})]
        write_table(mw, 4, [("name", "Measure", "text"), ("value", "Today", "money"),
                            ("vs_prior", "vs last day", "money"), ("vs_start", "vs month start", "money")], cmp_rows)
        mw.column_dimensions["A"].width = 30
    dim_sheet("By credit analyst", contest_ranked(report.get("credit_analysts", []), "credit_analyst"),
              lead("Credit analyst"))
    if report.get("has_dispute"):
        dim_sheet("By dispute analyst", contest_ranked(report.get("dispute_analysts", []), "dispute_analyst"),
                  _COLS_DISPUTE_LEADER)
    if report.get("has_region"):
        dim_sheet("By region", report.get("regions", []), lead("Region"))
    if report.get("has_country"):
        dim_sheet("By country", report.get("countries", []), lead("Country"))
    if report.get("has_reason"):
        dim_sheet("Deduction reasons", report.get("reasons", []), _COLS_REASON)
        dim_sheet("Dispute x reason", report.get("dispute_reasons", []), _COLS_DISP_REASON)
    if report.get("has_plant"):
        dim_sheet("By plant", report.get("plants", []), lead("Plant"))
    if report.get("has_customer_group"):
        dim_sheet("By customer group", report.get("customer_groups", []), lead("Customer group"))
    co = report.get("collections") or {}
    if co:
        ck = co.get("kpis", {})
        dim_sheet("Collections by bucket", co.get("by_bucket", []), _COLS_BUCKET, chart_key="amount",
                  note=f"Collected this month by the aging bucket the item was in · {int(ck.get('collected_mtd') or 0):,} "
                       f"{cur} collected, {int(ck.get('collected_pastdue_mtd') or 0):,} from past due")
        dim_sheet("Collections timing", co.get("timing", []), _COLS_TIMING, chart_key="amount",
                  note="How this month's cash came in against each item's due date")
        for d in co.get("dims", []):
            dim_sheet(f"Collected by {d['label']}", d["rows"], _cols_named(d["label"], _COLS_COLLECT),
                      chart_key="collected_mtd")
        dim_sheet("Collected by customer", co.get("customers", []), _cols_named("Customer", _COLS_COLLECT),
                  chart_key="collected_mtd")
    di = report.get("disputes") or {}
    if di:
        dk = di.get("kpis", {})
        note = (f"Resolved this month {int(dk.get('resolved_mtd') or 0):,} {cur} · still open "
                f"{int(dk.get('deductions') or 0):,} · new this month {int(dk.get('new_mtd') or 0):,}")
        dim_sheet("Disputes by reason", di.get("reasons", []), _COLS_REASON_FULL,
                  chart_key="deductions_resolved_mtd", note=note)
        dim_sheet("Open deductions by bucket", di.get("open_by_bucket", []), _COLS_BUCKET, chart_key="amount")
        for d in di.get("dims", []):
            dim_sheet(f"Disputes by {d['label']}", d["rows"], _cols_named(d["label"], _COLS_DISP_GROUP),
                      chart_key="deductions_resolved_mtd")
        dim_sheet("Disputes by customer", di.get("customers", []), _cols_named("Customer", _COLS_DISP_GROUP),
                  chart_key="deductions")
    pk = report.get("ptp") or {}
    if report.get("has_ptp") and pk.get("by_bucket"):
        dim_sheet("PTP by bucket", pk["by_bucket"], _COLS_PTP_BUCKET, chart_key="amount",
                  note=f"Promised to pay {int(pk.get('total') or 0):,} {cur} · not yet due {int(pk.get('current') or 0):,}"
                       f" · already past due {int(pk.get('past_due') or 0):,}")
        pcols, prows_a = ptp_analyst_layout(pk)
        dim_sheet("PTP by analyst & bucket", prows_a, pcols, chart_key="amount")
    dim_sheet("Top 5 customers", report.get("top_customers", []), lead("Customer"))
    dim_sheet("Top customers", report.get("customers", []), lead("Customer"))
    ptp_items = report.get("ptp_items") or []
    if report.get("has_ptp") and ptp_items:
        prows = [{**it, "rank": i} for i, it in enumerate(ptp_items, 1)]
        pw = wb.create_sheet("Promise to pay")
        ptp_total = sum(float(it.get("amount") or 0) for it in ptp_items)
        pw.cell(1, 1, f"{company} — Promise to pay").font = title_font
        pw.cell(2, 1, f"As of {as_of} · {len(ptp_items)} account(s) · {int(ptp_total):,} {cur} promised "
                      "· flagged by collector status").font = sub_font
        last = write_table(pw, 4, _COLS_PTP, prows)
        pw.freeze_panes = pw.cell(5, 1)
        ar_bar(pw, 4, last, _COLS_PTP, title="Promised to pay (ranked)")

    if report.get("summary_xl"):
        _excel_topn_sheets(wb, report["summary_xl"], company, cur, as_of, head_fill, head_font, title_font, sub_font)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _excel_topn_sheets(wb, sx: dict, company: str, cur: str, as_of: str, head_fill, head_font, title_font, sub_font) -> None:
    """Two sheets where the reader picks how many rows to show: every customer ranked by past due (split
    by aging bucket) and every plant's open disputes by reason. Type a number in the yellow 'Show top'
    cell and reapply the filter; the chart only draws the rows on show, so it follows the choice."""
    from openpyxl.chart import BarChart, Reference
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    money, pct = "#,##0", "0.0%"
    pick_fill = PatternFill("solid", fgColor="FFF2CC")

    def sheet(name: str, title: str, sub: str, cols: list[tuple[str, str, str]], rows: list[dict],
              chart_cols: list[int], chart_title: str, default_n: int, label_col: int) -> None:
        if not rows:
            return
        ws = wb.create_sheet(name[:31])
        ws.cell(1, 1, title).font = title_font
        ws.cell(2, 1, sub).font = sub_font
        lab = ws.cell(3, 2, "Show top →")
        lab.font, lab.alignment = Font(bold=True), Alignment(horizontal="right")
        n = ws.cell(3, 3, min(default_n, len(rows)))
        n.fill, n.font, n.alignment = pick_fill, Font(bold=True, size=12), Alignment(horizontal="center")
        dv = DataValidation(type="whole", operator="between", formula1="1", formula2=str(max(1, len(rows))),
                            showErrorMessage=True, error=f"Enter a number from 1 to {len(rows)}.")
        ws.add_data_validation(dv)
        dv.add("C3")
        ws.cell(3, 4, "← type how many to show (5, 10, 15…), then Data › Reapply (Ctrl+Alt+L). "
                      "The chart shows the same rows. Or use the filter arrow on any column.").font = sub_font
        head = 5
        all_cols = [("rank", "#", "int"), *cols, ("_top", "In top N", "text")]
        for i, (_k, lbl, _kind) in enumerate(all_cols, 1):
            c = ws.cell(head, i, lbl)
            c.fill, c.font, c.alignment = head_fill, head_font, Alignment(horizontal="center", wrap_text=True)
            ws.column_dimensions[get_column_letter(i)].width = 6 if i == 1 else (30 if _kind == "text" else 15)
        last = head + len(rows)
        flag_col = len(all_cols)
        for ri, r in enumerate(rows, head + 1):
            rank = ri - head
            for ci, (k, _lbl, kind) in enumerate(all_cols, 1):
                if k == "rank":
                    v = rank
                elif k == "_top":
                    v = f'=IF(A{ri}<=$C$3,"Yes","No")'
                else:
                    v = r.get(k)
                cell = ws.cell(ri, ci, v)
                if kind == "money":
                    cell.number_format = money
                elif kind == "pct":
                    cell.number_format = pct
            if rank > ws["C3"].value:
                ws.row_dimensions[ri].hidden = True         # matches the filter below, as saved
        ws.auto_filter.ref = f"A{head}:{get_column_letter(flag_col)}{last}"
        ws.auto_filter.add_filter_column(flag_col - 1, ["Yes"])
        ws.freeze_panes = ws.cell(head + 1, 3)

        ch = BarChart()
        ch.type, ch.grouping, ch.overlap = "bar", "stacked", 100
        ch.title, ch.style = chart_title, 10
        ch.y_axis.numFmt = money
        ch.x_axis.scaling.orientation = "maxMin"           # largest at the top
        ch.height, ch.width = 12, 24
        ch.gapWidth = 40
        for c in chart_cols:
            ch.add_data(Reference(ws, min_col=c, min_row=head, max_row=last), titles_from_data=True)
        ch.set_categories(Reference(ws, min_col=label_col, min_row=head + 1, max_row=last))
        ch.visible_cells_only = True                       # draw only the rows on show (the top N)
        ws.add_chart(ch, f"{get_column_letter(flag_col + 2)}5")

    # 1 · every customer by past due, split by aging bucket
    custs = sx.get("customers_by_past_due") or []
    buckets: list[str] = []
    for c in custs:
        for b in c.get("buckets", {}):
            if b not in buckets:
                buckets.append(b)
    buckets = [b for b in order_buckets(buckets)]
    crow = [{**c, **{f"b:{b}": c.get("buckets", {}).get(b, 0.0) for b in buckets}} for c in custs]
    ccols = [("name", "Customer", "text"), ("customer_no", "Customer no", "text"), ("credit_analyst", "Credit analyst", "text"),
             ("past_due", f"Past due ({cur})", "money"), *[(f"b:{b}", b, "money") for b in buckets],
             ("open", f"Total AR ({cur})", "money"), ("pastdue_pct", "Past due % of AR", "pct"),
             ("deductions", "Disputes open", "money"), ("ptp", "Promised to pay", "money")]
    sheet("Customers by past due", f"{company} — every customer by past due",
          f"As of {as_of} · {len(custs)} customers with anything past due, largest first, split by how overdue.",
          ccols, crow, chart_cols=list(range(6, 6 + len(buckets))), chart_title="Past due by customer and aging bucket",
          default_n=10, label_col=2)

    # 2 · every plant (or the chosen breakdown) — open disputes by reason, with amounts
    groups = [g for g in (sx.get("groups") or []) if g.get("deductions", 0) > 0.004 or g.get("deductions_resolved_mtd", 0) > 0.004]
    groups.sort(key=lambda g: -g.get("deductions", 0))
    tot: dict[str, float] = {}
    for g in groups:
        for r in g.get("reasons", []):
            tot[r["name"]] = tot.get(r["name"], 0.0) + r.get("deductions", 0.0)
    reasons = [k for k, v in sorted(tot.items(), key=lambda kv: -kv[1]) if v > 0.004]
    grows = [{**g, **{f"r:{x}": next((r["deductions"] for r in g.get("reasons", []) if r["name"] == x), 0.0) for x in reasons}}
             for g in groups]
    glabel = sx.get("group_label", "Plant")
    gcols = [("name", glabel, "text"), ("deductions", f"Disputes open ({cur})", "money"), *[(f"r:{x}", x, "money") for x in reasons],
             ("deductions_items", "Open disputes", "int"), ("deductions_resolved_mtd", "Resolved this month", "money"),
             ("deductions_resolved_pct_mtd", "% resolved (MTD)", "pct")]
    sheet(f"{glabel} disputes by reason", f"{company} — every {glabel.lower()}: open disputes by reason",
          f"As of {as_of} · {len(groups)} {glabel.lower()}(s) · each reason's open amount, plus what was resolved this month.",
          gcols, grows, chart_cols=list(range(4, 4 + len(reasons))), chart_title=f"Open disputes by {glabel.lower()} and reason",
          default_n=len(grows), label_col=2)
    # the same, one row per plant and reason (easy to pivot)
    long_rows = [{"g": g["name"], "reason": r["name"], "open": r.get("deductions", 0.0), "res": r.get("deductions_resolved_mtd", 0.0)}
                 for g in groups for r in g.get("reasons", [])]
    if long_rows:
        lw = wb.create_sheet(f"{glabel} x reason list"[:31])
        lw.cell(1, 1, f"{glabel} × dispute reason — one row each").font = title_font
        for i, h in enumerate([glabel, "Dispute reason", f"Open ({cur})", f"Resolved this month ({cur})"], 1):
            c = lw.cell(3, i, h)
            c.fill, c.font = head_fill, head_font
            lw.column_dimensions[get_column_letter(i)].width = 28 if i < 3 else 20
        for ri, r in enumerate(sorted(long_rows, key=lambda x: (-x["open"], x["g"])), 4):
            lw.cell(ri, 1, r["g"])
            lw.cell(ri, 2, r["reason"])
            lw.cell(ri, 3, r["open"]).number_format = money
            lw.cell(ri, 4, r["res"]).number_format = money
        lw.auto_filter.ref = f"A3:D{3 + len(long_rows)}"
        lw.freeze_panes = "A4"


def table_to_excel(title: str, columns: list[dict], rows: list[dict], label: str | None = None,
                   subtitle: str = "") -> bytes:
    """One on-screen table as a formatted workbook: the same columns, order and number formats."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    fmts = {"money": "#,##0.00", "delta": '+#,##0.00;-#,##0.00;0.00', "pct": "0.0%", "int": "#,##0"}
    cols = ([{"key": "name", "label": label, "kind": "text"}] if label else []) + \
        [c for c in columns if isinstance(c, dict) and c.get("key")]
    wb = Workbook()
    ws = wb.active
    ws.title = (re.sub(r"[\\/*?:\[\]]", " ", title or "Table").strip() or "Table")[:31]
    ws.cell(1, 1, title or "Table").font = Font(bold=True, size=14)
    if subtitle:
        ws.cell(2, 1, subtitle).font = Font(color="5B6B82", size=10)
    head = 4
    for i, c in enumerate(cols, 1):
        cell = ws.cell(head, i, str(c.get("label") or c["key"]))
        cell.fill, cell.font = PatternFill("solid", fgColor="1F3A5F"), Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(horizontal="center", wrap_text=True)
        kind = c.get("kind") or "money"
        ws.column_dimensions[get_column_letter(i)].width = 30 if kind in ("text", "date") else 17
    for ri, r in enumerate(rows or [], head + 1):
        for ci, c in enumerate(cols, 1):
            kind = c.get("kind") or "money"
            v = r.get(c["key"]) if isinstance(r, dict) else None
            if kind in fmts:
                try:
                    v = None if v is None or v == "" else float(v)
                except (TypeError, ValueError):
                    v = str(v)
            elif v is not None and not isinstance(v, (int, float, str)):
                v = str(v)
            cell = ws.cell(ri, ci, v)
            if kind in fmts and isinstance(v, float):
                cell.number_format = fmts[kind]
    ws.freeze_panes = ws.cell(head + 1, 2 if label else 1)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
