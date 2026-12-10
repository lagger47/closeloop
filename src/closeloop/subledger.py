"""Receivables (AR) and payables (AP) - one engine, two lenses.

Feed an open-items / invoice register (any layout) and get the aging pack:
aging buckets, DSO/DPO, counterparty risk, predicted cash timing, suggested
bad-debt allowance (AR), duplicate-bill detection (AP), controls and commentary.

AR and AP are mirror images: a customer invoice and a vendor bill both have a
counterparty, document date, due date, amount and open balance. ``kind`` only
changes vocabulary and a few lens-specific analytics.
"""

from __future__ import annotations

import calendar
import io
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from .ingest import (
    IngestError,
    _find_header_row,
    _guess_delimiter,
    _text,
    normalize_header,
    parse_amount,
    parse_period,
)

DOC_COLUMNS = ["period", "counterparty", "doc_no", "doc_date", "due_date", "amount", "open_amount", "paid_date"]

SUB_ALIASES: dict[str, list[str]] = {
    "counterparty": ["customer", "customer name", "client", "client name", "debtor", "bill to", "sold to", "account name",
                     "vendor", "vendor name", "supplier", "supplier name", "payee", "creditor", "party", "counterparty", "name"],
    "doc_no": ["invoice", "invoice no", "invoice number", "inv", "inv no", "invoice id", "document", "document no",
               "doc no", "bill", "bill no", "bill number", "reference", "ref", "number", "transaction id"],
    "doc_date": ["invoice date", "bill date", "doc date", "document date", "date", "posting date", "issue date",
                 "transaction date", "inv date"],
    "due_date": ["due date", "due", "payment due", "net due date", "due on", "maturity date"],
    "amount": ["amount", "invoice amount", "bill amount", "original amount", "total", "gross amount", "value",
               "invoice total", "amount (usd)"],
    "open_amount": ["open amount", "balance", "balance due", "amount due", "outstanding", "open balance", "remaining",
                    "unpaid", "open", "amount remaining", "outstanding amount"],
    "paid_date": ["paid date", "payment date", "date paid", "cleared date", "settled date", "paid on"],
    "status": ["status", "state", "payment status"],
    "terms": ["terms", "payment terms"],
}

AP_WORDS = re.compile(r"vendor|supplier|payee|creditor|bill\b|payable", re.I)
AR_WORDS = re.compile(r"customer|client|debtor|receivable|sold to|bill to", re.I)

BUCKETS = [("current", "Current", None, 0), ("d1_30", "1–30 days", 1, 30), ("d31_60", "31–60 days", 31, 60),
           ("d61_90", "61–90 days", 61, 90), ("d90p", "90+ days", 91, None)]
RISK_WEIGHT = {"current": 0, "d1_30": 20, "d31_60": 45, "d61_90": 70, "d90p": 100}
ALLOWANCE_RATE = {"current": 0.01, "d1_30": 0.03, "d31_60": 0.10, "d61_90": 0.25, "d90p": 0.50}

VOCAB = {
    "ar": {"party": "Customer", "parties": "Customers", "doc": "Invoice", "total": "Total receivables",
           "days": "DSO", "days_long": "Days sales outstanding", "flow": "collections", "title": "Receivables"},
    "ap": {"party": "Vendor", "parties": "Vendors", "doc": "Bill", "total": "Total payables",
           "days": "DPO", "days_long": "Days payable outstanding", "flow": "payments", "title": "Payables"},
}

CHECKLISTS = {
    "ar": [("dunning", "Reminders sent for items 30+ days overdue", False),
           ("disputes", "Disputed invoices logged and owned", False),
           ("reserve", "Bad-debt allowance reviewed and booked", False),
           ("credit_holds", "Credit holds reviewed for high-risk customers", False),
           ("gl_tieout", "AR subledger tied to GL control account", False),
           ("data_checks", "Register imported with no failing checks", True),
           ("risk_review", "Every high-risk customer has an action note", True)],
    "ap": [("approvals", "All bills approved per delegation of authority", False),
           ("accruals", "Unbilled receipts / GRNI accrued", False),
           ("payment_run", "Payment run scheduled against cash forecast", False),
           ("vendor_master", "Vendor master changes independently reviewed", False),
           ("gl_tieout", "AP subledger tied to GL control account", False),
           ("data_checks", "Register imported with no failing checks", True),
           ("duplicates", "Potential duplicate bills investigated", True)],
}


# --------------------------------------------------------------------------- detection


def _match(headers: list[str], aliases: dict[str, list[str]]) -> dict[str, str]:
    norm = {h: normalize_header(h) for h in headers}
    found: dict[str, str] = {}
    used: set[str] = set()
    for exact in (True, False):
        for fld, al in aliases.items():
            if fld in found:
                continue
            for alias in sorted(al, key=len, reverse=True):
                hit = next((h for h, n in norm.items() if h not in used and
                            (n == alias if exact else re.search(rf"\b{re.escape(alias)}\b", n))), None)
                if hit is not None:
                    found[fld] = hit
                    used.add(hit)
                    break
    return found


def detect_kind(headers: list[object], filename: str = "") -> tuple[str, str]:
    """Return (kind, reason) where kind is 'ledger', 'ar' or 'ap'."""
    hs = [str(h) for h in headers]
    joined = " ".join(normalize_header(h) for h in hs)
    m = _match(hs, SUB_ALIASES)
    has_doc = "due_date" in m or ("doc_no" in m and "doc_date" in m)
    has_party = "counterparty" in m
    if has_doc and has_party:
        fname = normalize_header(Path(filename).stem) if filename else ""
        if AP_WORDS.search(joined) or re.search(r"\bap\b|payable|vendor|supplier|bills?\b", fname):
            return "ap", f"Found {m['counterparty']!r} with due dates - looks like a payables register."
        if AR_WORDS.search(joined) or re.search(r"\bar\b|receivable|customer|debtor", fname):
            return "ar", f"Found {m['counterparty']!r} with due dates - looks like a receivables register."
        return "ar", "Found counterparty and due dates; assumed receivables (change in settings if this is AP)."
    return "ledger", "Found accounts and amounts - treating this as a trial balance / general ledger."


def peek_headers(content: bytes, filename: str) -> list[str]:
    raw = _read_raw(content, filename)
    hdr = _find_header_row_any(raw)
    return [str(h) for h in raw.iloc[hdr].tolist() if h is not None and str(h).strip()]


def _read_raw(content: bytes, filename: str) -> pd.DataFrame:
    import csv

    if filename.lower().endswith((".xlsx", ".xlsm", ".xls")):
        try:
            raw = pd.read_excel(io.BytesIO(content), header=None, dtype=object)
        except Exception as exc:  # pragma: no cover
            raise IngestError(f"Could not read spreadsheet: {exc}") from exc
    else:
        text = content.decode("utf-8-sig", errors="replace")
        if not text.strip():
            raise IngestError("The file is empty.")
        rows = list(csv.reader(io.StringIO(text), delimiter=_guess_delimiter(text)))
        width = max((len(r) for r in rows), default=0)
        rows = [r + [""] * (width - len(r)) for r in rows if any(c.strip() for c in r)]
        raw = pd.DataFrame(rows, dtype=object).replace({"": None})
    raw = raw.dropna(how="all")
    if raw.empty:
        raise IngestError("The file has no rows.")
    return raw


def _find_header_row_any(raw: pd.DataFrame) -> int:
    best, hits_best = _find_header_row(raw), -1
    best_sub = best
    for i in range(min(15, len(raw))):
        cells = [str(c) for c in raw.iloc[i].tolist() if isinstance(c, str) and c.strip()]
        hits = len(_match(cells, SUB_ALIASES))
        if hits > hits_best:
            hits_best, best_sub = hits, i
        if hits >= 4:
            return i
    return best_sub if hits_best >= 3 else best


# --------------------------------------------------------------------------- ingestion


@dataclass
class DocsResult:
    docs: pd.DataFrame
    column_map: dict[str, str]
    as_of: str
    warnings: list[str] = field(default_factory=list)

    @property
    def periods(self) -> list[str]:
        return sorted(self.docs["period"].unique().tolist())


def _to_date(v) -> date | None:
    if v is None or (isinstance(v, float) and pd.isna(v)) or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, (pd.Timestamp,)):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)) and 20000 < float(v) < 80000:  # Excel serial
        return (pd.Timestamp("1899-12-30") + pd.Timedelta(days=float(v))).date()
    try:
        ts = pd.to_datetime(str(v).strip(), errors="raise", dayfirst=False)
    except (ValueError, TypeError, OverflowError):
        return None
    return None if pd.isna(ts) else ts.date()


def month_end(period: str) -> date:
    y, m = map(int, period.split("-"))
    return date(y, m, calendar.monthrange(y, m)[1])


def ingest_docs(content: bytes, filename: str, *, period: str | None = None) -> DocsResult:
    raw = _read_raw(content, filename)
    hdr = _find_header_row_any(raw)
    headers = [str(h).strip() if h is not None and str(h).strip() else f"col{j}" for j, h in enumerate(raw.iloc[hdr].tolist())]
    df = raw.iloc[hdr + 1:].copy()
    df.columns = headers
    cmap = _match(headers, SUB_ALIASES)
    if "counterparty" not in cmap:
        raise IngestError("Could not find a customer/vendor column.")
    if "amount" not in cmap and "open_amount" not in cmap:
        raise IngestError("Could not find an amount or balance column.")
    warnings: list[str] = []

    out = pd.DataFrame(index=df.index)
    out["counterparty"] = _text(df[cmap["counterparty"]])
    out["doc_no"] = _text(df[cmap["doc_no"]]) if "doc_no" in cmap else ""
    out["doc_date"] = df[cmap["doc_date"]].map(_to_date) if "doc_date" in cmap else None
    out["due_date"] = df[cmap["due_date"]].map(_to_date) if "due_date" in cmap else None
    out["paid_date"] = df[cmap["paid_date"]].map(_to_date) if "paid_date" in cmap else None

    def nums(col: str) -> pd.Series:
        vals = []
        for v in df[col].tolist():
            try:
                vals.append(parse_amount(v))
            except ValueError:
                vals.append(float("nan"))
        return pd.Series(vals, index=df.index, dtype="float64")

    out["amount"] = nums(cmap["amount"]) if "amount" in cmap else nums(cmap["open_amount"])
    if "open_amount" in cmap:
        out["open_amount"] = nums(cmap["open_amount"])
    elif "status" in cmap:
        paid = _text(df[cmap["status"]]).str.lower().str.contains(r"paid|closed|settled|cleared", regex=True)
        out["open_amount"] = out["amount"].where(~paid, 0.0)
    else:
        out["open_amount"] = float("nan")  # derived from paid_date at report time, else = amount

    total_like = out["counterparty"].str.lower().str.match(r"^\s*(grand\s+)?(sub)?totals?\b")
    blank = out["counterparty"] == ""
    if int(total_like.sum()):
        warnings.append(f"Ignored {int(total_like.sum())} total row(s).")
    out = out[~total_like & ~blank]
    bad = out["amount"].isna()
    if bad.any():
        warnings.append(f"{int(bad.sum())} row(s) had non-numeric amounts and were skipped.")
        out = out[~bad]
    if out.empty:
        raise IngestError("No usable invoice rows were found in the file.")

    p = period or parse_period(Path(filename).stem)
    if not p:
        dd = [d for d in out["doc_date"].tolist() if d]
        if not dd:
            raise IngestError("Could not tell the as-of date. Put the month in the filename, e.g. AR_2026-11.csv.")
        last = max(dd)
        p = f"{last.year:04d}-{last.month:02d}"
        warnings.append(f"As-of date inferred from the latest document date ({last.isoformat()}).")
    out["period"] = p
    out = out[DOC_COLUMNS].reset_index(drop=True)
    return DocsResult(docs=out, column_map=cmap, as_of=month_end(p).isoformat(), warnings=warnings)


# --------------------------------------------------------------------------- analytics


def _bucket(days: int) -> str:
    if days <= 0:
        return "current"
    if days <= 30:
        return "d1_30"
    if days <= 60:
        return "d31_60"
    if days <= 90:
        return "d61_90"
    return "d90p"


def _prep(docs: pd.DataFrame, as_of: date, default_terms: int) -> tuple[pd.DataFrame, list[str]]:
    d = docs.copy()
    notes: list[str] = []
    for c in ("doc_date", "due_date", "paid_date"):
        d[c] = d[c].map(lambda v: _to_date(v) if not isinstance(v, date) else v)
    no_due = d["due_date"].isna()
    if no_due.any():
        d.loc[no_due, "due_date"] = d.loc[no_due, "doc_date"].map(lambda x: x + timedelta(days=default_terms) if x else as_of)
        notes.append(f"{int(no_due.sum())} item(s) had no due date; assumed {default_terms}-day terms.")
    opn = d["open_amount"].astype("float64")
    derived = opn.isna()
    if derived.any():
        paid_by = d["paid_date"].map(lambda x: x is not None and not pd.isna(x) and x <= as_of)
        d.loc[derived, "open_amount"] = d.loc[derived, "amount"].where(~paid_by[derived], 0.0)
    d["open_amount"] = d["open_amount"].astype("float64")
    d = d[d["doc_date"].map(lambda x: x is None or pd.isna(x) or x <= as_of) | (d["open_amount"] != 0)]
    d["days_past_due"] = d["due_date"].map(lambda x: (as_of - x).days)
    d["bucket"] = d["days_past_due"].map(_bucket)
    return d, notes


def build_subledger_report(docs_all: pd.DataFrame, period: str | None = None, *, kind: str = "ar",
                           settings: dict | None = None, notes: dict | None = None,
                           checklist_state: dict | None = None, ingest_warnings: list[str] | None = None,
                           workspace_name: str = "") -> dict:
    from .engine import _clean, period_label

    st = {"currency": "USD", "company_name": workspace_name, "default_terms": 30, **(settings or {})}
    v = VOCAB[kind]
    if docs_all is None or docs_all.empty:
        raise ValueError("No data uploaded yet.")
    periods = sorted(docs_all["period"].unique().tolist())
    period = period or periods[-1]
    if period not in periods:
        raise ValueError(f"No data for period {period}. Available: {', '.join(periods)}")
    as_of = month_end(period)
    d, prep_notes = _prep(docs_all[docs_all["period"] == period], as_of, int(st.get("default_terms") or 30))
    notes = notes or {}
    open_items = d[d["open_amount"].abs() > 0.005]
    total = float(open_items["open_amount"].sum())
    overdue = float(open_items.loc[open_items["days_past_due"] > 0, "open_amount"].sum())

    aging = []
    for key, label, _lo, _hi in BUCKETS:
        sel = open_items[open_items["bucket"] == key]
        amt = float(sel["open_amount"].sum())
        aging.append({"key": key, "label": label, "amount": amt, "count": int(len(sel)),
                      "share": amt / total if total else None})

    window = d[d["doc_date"].map(lambda x: x is not None and not pd.isna(x) and as_of - timedelta(days=90) < x <= as_of)]
    billed_90 = float(window["amount"].sum())
    days_metric = total / billed_90 * 90 if billed_90 > 0 else None

    # lateness history per counterparty (from paid items)
    paid = d[d["paid_date"].map(lambda x: x is not None and not pd.isna(x) and x <= as_of)]
    late = paid.assign(late=[(p - due).days for p, due in zip(paid["paid_date"], paid["due_date"], strict=True)]) \
        if not paid.empty else paid.assign(late=[])
    avg_late = late.groupby("counterparty")["late"].mean().to_dict() if not late.empty else {}
    overall_late = float(late["late"].mean()) if not late.empty else 0.0

    parties = []
    for name, g in open_items.groupby("counterparty"):
        buckets = {k: float(g.loc[g["bucket"] == k, "open_amount"].sum()) for k, *_ in BUCKETS}
        bal = float(g["open_amount"].sum())
        weight = sum(RISK_WEIGHT[k] * max(a, 0) for k, a in buckets.items()) / bal if bal > 0 else 0
        al = avg_late.get(name)
        risk = min(100, round(weight * 0.8 + (min(max(al, 0), 60) / 60 * 20 if al is not None else 0)))
        parties.append({
            "name": name, "open": bal, "buckets": buckets,
            "overdue": float(g.loc[g["days_past_due"] > 0, "open_amount"].sum()),
            "max_days": int(g["days_past_due"].max()), "items": int(len(g)),
            "avg_days_late": None if al is None else round(al, 1),
            "risk": risk, "risk_level": "high" if risk >= 60 else "medium" if risk >= 30 else "low",
            "share": bal / total if total else None, "note": notes.get(name, {}),
        })
    parties.sort(key=lambda p: p["open"], reverse=True)
    top5 = sum(p["open"] for p in parties[:5])
    concentration = top5 / total if total else None

    # predicted cash timing (next 4 weeks + later)
    weeks = [{"label": f"Week {i + 1}", "start": (as_of + timedelta(days=7 * i + 1)).isoformat(), "amount": 0.0}
             for i in range(4)]
    later = 0.0
    for r in open_items.itertuples():
        if kind == "ar":
            lag = avg_late.get(r.counterparty, overall_late)
            exp = r.due_date + timedelta(days=round(max(lag, 0)))
        else:
            exp = r.due_date  # AP: plan to pay on due date
        if exp <= as_of:
            exp = as_of + timedelta(days=7 if kind == "ar" else 1)  # overdue: assume chased / paid in week 1
        idx = (exp - as_of).days - 1
        if idx < 28:
            weeks[max(0, idx) // 7]["amount"] += float(r.open_amount)
        else:
            later += float(r.open_amount)

    # allowance (AR) / duplicates (AP)
    allowance = None
    if kind == "ar":
        rows = [{"key": a["key"], "label": a["label"], "balance": a["amount"], "rate": ALLOWANCE_RATE[a["key"]],
                 "reserve": a["amount"] * ALLOWANCE_RATE[a["key"]]} for a in aging]
        allowance = {"rows": rows, "total": sum(r["reserve"] for r in rows),
                     "pct_of_ar": (sum(r["reserve"] for r in rows) / total) if total else None}
    duplicates = _duplicates(d) if kind == "ap" else []

    top_items = open_items[open_items["days_past_due"] > 0].sort_values(
        ["days_past_due", "open_amount"], ascending=[False, False]).head(25)
    items = [{"counterparty": r.counterparty, "doc_no": r.doc_no, "doc_date": _iso(r.doc_date), "due_date": _iso(r.due_date),
              "days_past_due": int(r.days_past_due), "open": float(r.open_amount), "bucket": r.bucket}
             for r in top_items.itertuples()]

    # trend over snapshots
    trend_ps = periods[max(0, periods.index(period) - 11): periods.index(period) + 1]
    tr = {"periods": trend_ps, "labels": [period_label(p)[:3] + " " + p[2:4] for p in trend_ps],
          "series": {"open": [], "overdue": [], "days": []}}
    for p in trend_ps:
        if p == period:
            o, ov, dm = total, overdue, days_metric
        else:
            ao = month_end(p)
            dp, _ = _prep(docs_all[docs_all["period"] == p], ao, int(st.get("default_terms") or 30))
            op = dp[dp["open_amount"].abs() > 0.005]
            o = float(op["open_amount"].sum())
            ov = float(op.loc[op["days_past_due"] > 0, "open_amount"].sum())
            w = dp[dp["doc_date"].map(lambda x, ao=ao: x is not None and not pd.isna(x) and ao - timedelta(days=90) < x <= ao)]
            b = float(w["amount"].sum())
            dm = o / b * 90 if b > 0 else None
        tr["series"]["open"].append(o)
        tr["series"]["overdue"].append(ov)
        tr["series"]["days"].append(dm)
    prior = None
    if len(trend_ps) > 1:
        prior = {"period": trend_ps[-2], "open": tr["series"]["open"][-2], "overdue": tr["series"]["overdue"][-2],
                 "days": tr["series"]["days"][-2]}

    next30 = sum(w["amount"] for w in weeks)
    d90 = next(a["amount"] for a in aging if a["key"] == "d90p")
    kpis = [
        _kpi("total", v["total"], "money", total, prior and prior["open"], 0),
        _kpi("overdue_pct", "Overdue", "pct", overdue / total if total else None,
             (prior["overdue"] / prior["open"]) if prior and prior["open"] else None, -1),
        _kpi("days", v["days_long"], "days", days_metric, prior and prior["days"], -1 if kind == "ar" else 1),
        _kpi("d90p", "90+ days overdue", "money", d90, None, -1),
        _kpi("next30", f"Expected {v['flow']} · 4 weeks", "money", next30, None, 0),
        (_kpi("concentration", "Top-5 concentration", "pct", concentration, None, -1) if kind == "ar"
         else _kpi("duplicates", "Possible duplicate bills", "count", float(len(duplicates)), None, -1)),
    ]
    for k in kpis:
        k["spark"] = {"total": tr["series"]["open"], "overdue_pct": [ (ov / o if o else None) for ov, o in
                      zip(tr["series"]["overdue"], tr["series"]["open"], strict=True)], "days": tr["series"]["days"]}.get(k["key"], [])

    for x in duplicates:
        x["note"] = notes.get(f"dup:{x['id']}", {})
    checks = _checks(d, open_items, as_of, prep_notes, ingest_warnings or [], duplicates, kind, total)
    high_risk = [p for p in parties if p["risk_level"] == "high"]
    cl_auto = {"data_checks": all(c["status"] != "fail" for c in checks),
               "risk_review": all(p["note"].get("text") for p in high_risk),
               "duplicates": all(notes.get(f"dup:{x['id']}", {}).get("text") for x in duplicates)}
    checklist = [{"key": k, "label": lbl, "auto": a, "done": cl_auto.get(k, False) if a else bool((checklist_state or {}).get(k))}
                 for k, lbl, a in CHECKLISTS[kind]]
    pts = {"pass": 1.0, "info": 1.0, "warn": 0.5, "fail": 0.0}
    data_q = sum(pts[c["status"]] for c in checks) / len(checks)
    reviewed = (sum(1 for p in high_risk if p["note"].get("text")) / len(high_risk)) if high_risk else 1.0
    cl_s = sum(1 for c in checklist if c["done"]) / len(checklist)
    comps = [{"key": "data", "label": "Data quality checks", "weight": 40, "score": data_q},
             {"key": "risk", "label": f"High-risk {v['parties'].lower()} actioned", "weight": 35, "score": reviewed},
             {"key": "checklist", "label": "Close checklist", "weight": 25, "score": cl_s}]
    value = round(sum(c["weight"] * c["score"] for c in comps))
    grade = ("Ready to publish" if value >= 90 else "Nearly there" if value >= 75
             else "In progress" if value >= 50 else "Getting started")

    report = {
        "kind": kind, "vocab": v,
        "workspace": {"name": workspace_name, "company_name": st.get("company_name") or workspace_name, "currency": st["currency"]},
        "period": period, "period_label": period_label(period), "as_of": as_of.isoformat(), "periods": periods,
        "comparatives": {"prior": prior and prior["period"], "prior_label": prior and period_label(prior["period"])},
        "totals": {"open": total, "overdue": overdue, "days": days_metric, "billed_90": billed_90,
                   "items": int(len(open_items)), "parties": len(parties), "avg_days_late": overall_late if not late.empty else None},
        "kpis": kpis, "aging": aging, "counterparties": parties, "items": items,
        "forecast": {"weeks": weeks, "later": later, "basis": "customer payment history" if kind == "ar" else "due dates"},
        "allowance": allowance, "duplicates": duplicates, "trend": tr, "checks": checks, "checklist": checklist,
        "score": {"value": value, "grade": grade, "components": comps},
        "warnings": prep_notes + list(ingest_warnings or []),
    }
    report["narrative"] = _narrative(report)
    return _clean(report)


def _iso(x) -> str | None:
    return x.isoformat() if isinstance(x, date) else None


def _kpi(key, label, fmt, value, prior, polarity) -> dict:
    delta = None if value is None or prior is None else value - prior
    pct = None if delta is None or not prior or fmt in ("pct", "days") else delta / abs(prior)
    return {"key": key, "label": label, "format": fmt, "value": value, "prior": prior, "delta": delta,
            "delta_pct": pct, "polarity": polarity}


def _norm_doc(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower()).lstrip("0")


def _duplicates(d: pd.DataFrame) -> list[dict]:
    out, seen = [], set()
    rows = d.reset_index(drop=True)
    for (_cp, amt), g in rows.groupby(["counterparty", rows["amount"].round(2)]):
        if len(g) < 2 or abs(amt) < 1:
            continue
        g = g.sort_values("doc_date", key=lambda s: s.map(lambda x: x or date.min))
        recs = list(g.itertuples())
        for i in range(len(recs)):
            for j in range(i + 1, len(recs)):
                a, b = recs[i], recs[j]
                same_no = a.doc_no and _norm_doc(a.doc_no) == _norm_doc(b.doc_no)
                close = a.doc_date and b.doc_date and abs((b.doc_date - a.doc_date).days) <= 5
                if (same_no or close) and (a.Index, b.Index) not in seen:
                    seen.add((a.Index, b.Index))
                    out.append({"id": f"{_norm_doc(a.counterparty)[:12]}-{_norm_doc(a.doc_no)}-{_norm_doc(b.doc_no)}",
                                "counterparty": a.counterparty, "amount": float(a.amount),
                                "docs": [a.doc_no, b.doc_no], "dates": [_iso(a.doc_date), _iso(b.doc_date)],
                                "reason": "Same document number" if same_no else "Same amount within 5 days"})
    return out


def _checks(d, open_items, as_of, prep_notes, ingest_warnings, duplicates, kind, total) -> list[dict]:
    from .checks import _chk

    v = VOCAB[kind]
    out = []
    future = d[d["doc_date"].map(lambda x: x is not None and not pd.isna(x) and x > as_of)]
    out.append(_chk("future", "No future-dated documents", "warn" if len(future) else "pass",
                    f"{len(future)} document(s) are dated after the as-of date." if len(future) else "All documents dated on or before the as-of date."))
    neg = open_items[open_items["open_amount"] < 0]
    out.append(_chk("credits", "Credit balances reviewed", "warn" if len(neg) else "pass",
                    (f"{len(neg)} item(s) carry credit balances ({neg['open_amount'].sum():,.0f}) - unapplied cash or credit notes?"
                     if len(neg) else "No unapplied credits."),
                    [f"{r.counterparty} {r.doc_no} ({r.open_amount:,.0f})" for r in neg.itertuples()][:30]))
    over = d[(d["open_amount"] > d["amount"] + 0.01) & (d["amount"] > 0)]
    out.append(_chk("open_le_amount", "Open balance never exceeds the original amount", "fail" if len(over) else "pass",
                    f"{len(over)} item(s) have more open than invoiced." if len(over) else "Balances are consistent."))
    dn = d[d["doc_no"] != ""]
    dup_no = dn[dn.duplicated(["counterparty", "doc_no"], keep=False)]
    out.append(_chk("doc_numbers", "Document numbers are unique", "warn" if len(dup_no) else "pass",
                    f"{dup_no['doc_no'].nunique()} document number(s) appear more than once." if len(dup_no) else "No repeated numbers.",
                    sorted({f"{r.counterparty} {r.doc_no}" for r in dup_no.itertuples()})[:30]))
    if kind == "ap":
        out.append(_chk("dup_bills", "No potential duplicate bills", "warn" if duplicates else "pass",
                        f"{len(duplicates)} pair(s) look like duplicates - check before the payment run." if duplicates
                        else "No duplicates detected.", [f"{x['counterparty']}: {', '.join(x['docs'])} ({x['amount']:,.0f})" for x in duplicates]))
    stale = open_items[open_items["days_past_due"] > 180]
    out.append(_chk("stale", "No items over 180 days old", "warn" if len(stale) else "pass",
                    (f"{len(stale)} item(s) totalling {stale['open_amount'].sum():,.0f} are 180+ days overdue - "
                     + ("consider write-off." if kind == "ar" else "confirm they are still owed."))
                    if len(stale) else "Nothing stale."))
    if prep_notes or ingest_warnings:
        out.append(_chk("ingest", "Register imported cleanly", "info", "Import notes", list(prep_notes) + list(ingest_warnings)))
    else:
        out.append(_chk("ingest", "Register imported cleanly", "pass", "No adjustments needed."))
    _ = v, total
    return out


def _narrative(r: dict) -> dict:
    from .narrative import money

    v, cur, t = r["vocab"], r["workspace"]["currency"], r["totals"]
    b = []
    od_pct = t["overdue"] / t["open"] if t["open"] else 0
    tone = "bad" if od_pct > 0.3 else "neutral" if od_pct > 0.15 else "good"
    text = f"{v['total']} of {money(t['open'], cur)} across {t['parties']} {v['parties'].lower()} and {t['items']} open items; " \
           f"{od_pct:.0%} ({money(t['overdue'], cur)}) is past due."
    b.append({"tone": tone, "text": text, "topic": "total"})
    prior = r["kpis"][0]["prior"]
    if prior:
        ch = (t["open"] - prior) / abs(prior)
        b.append({"tone": "neutral", "text": f"Balance {'rose' if ch > 0 else 'fell'} {abs(ch):.1%} versus {r['comparatives']['prior_label']}.",
                  "topic": "trend"})
    if t["days"] is not None:
        b.append({"tone": "neutral", "text": f"{v['days_long']} is {t['days']:.0f} days on a 90-day count-back.", "topic": "days"})
    d90 = next(a for a in r["aging"] if a["key"] == "d90p")
    if d90["amount"] > 0:
        b.append({"tone": "bad", "text": f"{money(d90['amount'], cur)} sits in the 90+ day bucket ({d90['count']} items).", "topic": "aging"})
    hr = [p for p in r["counterparties"] if p["risk_level"] == "high"]
    if hr:
        names = ", ".join(p["name"] for p in hr[:3])
        b.append({"tone": "bad", "text": f"{len(hr)} high-risk {(v['parties'] if len(hr) > 1 else v['party']).lower()} need{'' if len(hr) > 1 else 's'} action, led by {names}.", "topic": "risk"})
    if r["kind"] == "ar":
        if r["allowance"]:
            b.append({"tone": "neutral", "text": f"Suggested bad-debt allowance: {money(r['allowance']['total'], cur)} "
                                                 f"({(r['allowance']['pct_of_ar'] or 0):.1%} of receivables) using a standard aging matrix.",
                      "topic": "allowance"})
        conc = r["kpis"][5]["value"]
        if conc and conc > 0.5:
            b.append({"tone": "bad", "text": f"Top five customers make up {conc:.0%} of receivables - concentration risk.", "topic": "concentration"})
    if r["duplicates"]:
        tot = sum(x["amount"] for x in r["duplicates"])
        b.append({"tone": "bad", "text": f"{len(r['duplicates'])} potential duplicate bill pair(s) worth {money(tot, cur)} - hold before paying.",
                  "topic": "duplicates"})
    wk = sum(w["amount"] for w in r["forecast"]["weeks"])
    b.append({"tone": "neutral", "text": f"Expected {v['flow']} over the next four weeks: {money(wk, cur)} (based on {r['forecast']['basis']}).",
              "topic": "forecast"})
    headline = f"{r['period_label']}: {v['total'].lower()} {money(t['open'], cur)}, {od_pct:.0%} overdue" + \
               (f", {v['days']} {t['days']:.0f} days." if t["days"] is not None else ".")
    return {"headline": headline[0].upper() + headline[1:], "bullets": b,
            "markdown": f"**{headline}**\n\n" + "\n".join(f"- {x['text']}" for x in b)}
