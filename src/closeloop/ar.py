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


def _col(df: pd.DataFrame, mapping: dict, role: str) -> pd.Series | None:
    name = mapping.get(role)
    return df[name] if name in df.columns else None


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

    cust_no = _key_text(_col(df, mapping, "customer_no")) if mapping.get("customer_no") in df.columns else pd.Series([""] * n, index=df.index)
    cust_name = _key_text(_col(df, mapping, "customer")) if mapping.get("customer") in df.columns else cust_no
    doc_no = _key_text(_col(df, mapping, "document_no")) if mapping.get("document_no") in df.columns else None

    data = {"customer_no": cust_no, "customer": cust_name, "open": open_amt, "cur": cur, "past": past,
            "type": classify(df, mapping)}
    for dim in _ROLE_DIMS:
        col = _col(df, mapping, dim)
        data[dim] = _key_text(col).replace("(blank)", _BLANK) if col is not None else pd.Series([_BLANK] * n, index=df.index)
    ab = _col(df, mapping, "aging_bucket")
    if ab is not None:
        data["aging_bucket"] = _key_text(ab).replace("(blank)", _BLANK)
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


# ---------------------------------------------------------------- daily flows (collected / resolved)
def _keyed_book(frame: pd.DataFrame, types: set[str] | None) -> pd.DataFrame:
    sel = frame if types is None else frame[frame["type"].isin(types)]
    if not len(sel):
        return pd.DataFrame(columns=["open", "cur", "past"]).set_index(pd.Index([], name="key"))
    return sel.groupby("key").agg(open=("open", "sum"), cur=("cur", "sum"), past=("past", "sum"))


def _collected(prior: pd.DataFrame, cur: pd.DataFrame) -> pd.DataFrame:
    """Per-key collection between two days (drop in the invoice book), split current vs past due."""
    if not len(prior):
        return pd.DataFrame(columns=["collected", "c_cur", "c_past"]).set_index(pd.Index([], name="key"))
    j = prior[["open", "cur", "past"]].join(cur["open"].rename("now"), how="left")
    j["now"] = j["now"].fillna(0.0)
    j["collected"] = (j["open"] - j["now"]).clip(lower=0.0)
    frac_past = (j["past"] / j["open"]).where(j["open"] > 0, 0.0).clip(0.0, 1.0)
    j["c_past"] = j["collected"] * frac_past
    j["c_cur"] = j["collected"] - j["c_past"]
    return j[["collected", "c_cur", "c_past"]][j["collected"] > 0.004]


def _resolved(prior: pd.DataFrame, cur: pd.DataFrame) -> pd.Series:
    """Per-key drop in a book's absolute open (e.g. deductions resolved)."""
    if not len(prior):
        return pd.Series(dtype=float, name="resolved")
    pa = prior["open"].abs().rename("was")
    na = cur["open"].abs().rename("now") if len(cur) else pd.Series(dtype=float)
    j = pd.concat([pa, na], axis=1).reindex(pa.index)
    j["now"] = j["now"].fillna(0.0)
    r = (j["was"] - j["now"]).clip(lower=0.0)
    return r[r > 0.004].rename("resolved")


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


def _dim_lookup(frame: pd.DataFrame, dim: str) -> pd.Series:
    return frame.groupby("key")[dim].first() if dim in frame.columns else pd.Series(dtype=object)


def aggregate(today: pd.DataFrame, prior: pd.DataFrame | None, collected: pd.DataFrame,
              resolved: pd.Series, dimension: str, coll_types: set[str] | None,
              filters: list[dict] | None = None, top_n: int | None = None) -> list[dict]:
    """Per-dimension AR metrics for one day. Stock from today; flows attributed by the prior day's dim."""
    today = _apply_filters(today, filters)
    inv = today if coll_types is None else today[today["type"].isin(coll_types)]
    ded = today[today["type"] == "deduction"]
    cre = today[today["type"] == "credit"]
    if dimension not in today.columns:
        dimension = "credit_analyst"

    g_open = inv.groupby(dimension).agg(open=("open", "sum"), cur=("cur", "sum"), past=("past", "sum"),
                                        accounts=("key", "nunique"), customers=("customer_no", "nunique"))
    g_ded = ded.assign(a=ded["open"].abs()).groupby(dimension)["a"].sum()
    g_cre = cre.assign(a=cre["open"].abs()).groupby(dimension)["a"].sum()

    # Flows: attribute by the prior snapshot's dimension value for each key.
    prior_dim = _dim_lookup(_apply_filters(prior, filters), dimension) if prior is not None and len(prior) else pd.Series(dtype=object)
    coll = collected.join(prior_dim.rename("_dim"), how="left")
    f_coll = coll.groupby("_dim").agg(collected=("collected", "sum"), c_cur=("c_cur", "sum"), c_past=("c_past", "sum")) if len(coll) else pd.DataFrame()
    res = resolved.to_frame().join(prior_dim.rename("_dim"), how="left") if len(resolved) else pd.DataFrame()
    f_res = res.groupby("_dim")["resolved"].sum() if len(res) else pd.Series(dtype=float)

    names = sorted(set(g_open.index) | set(g_ded.index) | set(f_coll.index) | set(f_res.index))
    rows = []
    for name in names:
        openv = float(g_open["open"].get(name, 0.0)) if name in g_open.index else 0.0
        pastv = float(g_open["past"].get(name, 0.0)) if name in g_open.index else 0.0
        rows.append({
            "name": name, "open": openv, "current": float(g_open["cur"].get(name, 0.0)) if name in g_open.index else 0.0,
            "past_due": pastv, "pastdue_pct": (pastv / openv if openv > 0 else None),
            "accounts": int(g_open["accounts"].get(name, 0)) if name in g_open.index else 0,
            "customers": int(g_open["customers"].get(name, 0)) if name in g_open.index else 0,
            "collected": float(f_coll["collected"].get(name, 0.0)) if name in getattr(f_coll, "index", []) else 0.0,
            "collected_current": float(f_coll["c_cur"].get(name, 0.0)) if name in getattr(f_coll, "index", []) else 0.0,
            "collected_pastdue": float(f_coll["c_past"].get(name, 0.0)) if name in getattr(f_coll, "index", []) else 0.0,
            "deductions": float(g_ded.get(name, 0.0)), "credits": float(g_cre.get(name, 0.0)),
            "deductions_resolved": float(f_res.get(name, 0.0)) if len(f_res) else 0.0,
        })
    rows.sort(key=lambda r: -r["open"])
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    return rows[:top_n] if top_n else rows


def _totals(rows: list[dict]) -> dict:
    openv = sum(r["open"] for r in rows)
    past = sum(r["past_due"] for r in rows)
    return {
        "open": openv, "current": sum(r["current"] for r in rows), "past_due": past,
        "pastdue_pct": (past / openv if openv > 0 else None),
        "collected": sum(r["collected"] for r in rows), "collected_pastdue": sum(r["collected_pastdue"] for r in rows),
        "collected_current": sum(r["collected_current"] for r in rows),
        "deductions": sum(r["deductions"] for r in rows), "credits": sum(r["credits"] for r in rows),
        "deductions_resolved": sum(r["deductions_resolved"] for r in rows),
        "accounts": sum(r["accounts"] for r in rows), "customers": sum(r["customers"] for r in rows),
        "groups": len(rows),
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
        pts.append({"date": d, "open": t["open"], "past_due": t["past_due"], "collected": t["collected"]})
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


# ---------------------------------------------------------------- the report
def run(snapshots: list[tuple[str, pd.DataFrame]], mapping: dict, analyst_map: dict | None = None,
        as_of: str | None = None, dimension: str = "credit_analyst", filters: list[dict] | None = None,
        top_n: int | None = None) -> dict:
    """Build the AR dashboard payload for one day, grouped by ``dimension``."""
    snaps = sorted(snapshots, key=lambda x: x[0])
    dates = [d for d, _ in snaps]
    if not dates:
        raise ValueError("No snapshots to report on.")
    as_of = as_of or dates[-1]
    if as_of not in dates:
        raise ValueError(f"No snapshot for {as_of}.")
    idx = dates.index(as_of)

    parsed: dict[str, pd.DataFrame] = {}
    notes: list[str] = []
    for d, df in snaps:
        parsed[d], n = parse_snapshot(df, mapping, analyst_map, d)
        for msg in n:
            if msg not in notes:
                notes.append(msg)

    coll_types = collectible_set(mapping)
    inv_books = {d: _keyed_book(parsed[d], coll_types) for d in dates}
    ded_books = {d: _keyed_book(parsed[d][parsed[d]["type"] == "deduction"], None) for d in dates}

    collected_by_day: dict[str, pd.DataFrame] = {}
    resolved_by_day: dict[str, pd.Series] = {}
    for i in range(1, len(dates)):
        collected_by_day[dates[i]] = _collected(inv_books[dates[i - 1]], inv_books[dates[i]])
        resolved_by_day[dates[i]] = _resolved(ded_books[dates[i - 1]], ded_books[dates[i]])

    today = parsed[as_of]
    prior = parsed[dates[idx - 1]] if idx > 0 else None
    collected = collected_by_day.get(as_of, _collected(pd.DataFrame(columns=["open", "cur", "past"]).set_index(pd.Index([], name="key")),
                                                        pd.DataFrame(columns=["open"]).set_index(pd.Index([], name="key"))))
    resolved = resolved_by_day.get(as_of, pd.Series(dtype=float, name="resolved"))

    if dimension not in {d["key"] for d in DIMENSIONS}:
        dimension = "credit_analyst"
    rows = aggregate(today, prior, collected, resolved, dimension, coll_types, filters, top_n)
    team = _totals(aggregate(today, prior, collected, resolved, dimension, coll_types, filters, None))

    # Per-day team totals for the trend (respecting filters).
    by_day: dict[str, dict] = {}
    for i, d in enumerate(dates):
        c = collected_by_day.get(d, pd.DataFrame())
        p = parsed[dates[i - 1]] if i > 0 else None
        by_day[d] = _totals(aggregate(parsed[d], p, c if len(c) else _collected(pd.DataFrame(columns=["open", "cur", "past"]).set_index(pd.Index([], name="key")), pd.DataFrame(columns=["open"]).set_index(pd.Index([], name="key"))),
                                      resolved_by_day.get(d, pd.Series(dtype=float, name="resolved")), dimension, coll_types, filters, None))

    today_f = _apply_filters(today, filters)
    customers = aggregate(today, prior, collected, resolved, "customer", coll_types, filters, None)
    return {
        "kind": "ar", "as_of": as_of, "dimension": dimension, "dimensions": DIMENSIONS,
        "dim_label": DIM_LABEL.get(dimension, dimension),
        "rows": rows, "team": team, "customers": customers[:50],
        "aging": _aging(today_f, mapping, coll_types), "trend": _trend(by_day, dates, as_of),
        "filter_options": filter_options(today_f), "active_filters": filters or [],
        "periods": dates, "has_prior": prior is not None, "notes": notes,
        "mapping_applied": bool(analyst_map),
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

