"""Report Builder: turn any spreadsheet into a finance report.

The user drops in an Excel/CSV file (typically a customer aging report, either
pre-bucketed or invoice-level), confirms what the columns mean and/or types a
plain-English brief, and gets KPIs, chart specs, breakdowns, a comparison with
the previous file, exceptions, data checks, a narrative and an Excel workbook.

Everything here is deterministic and offline. See docs/BUILDER_CONTRACT.md.
"""

from __future__ import annotations

import calendar
import copy
import csv
import difflib
import functools
import io
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from .ingest import MONTHS, IngestError, _guess_delimiter, parse_amount, parse_period
from .narrative import money, pct

ROLES = [
    {"key": "entity", "label": "Customer / name"},
    {"key": "amount", "label": "Amount / balance"},
    {"key": "date", "label": "Date"},
    {"key": "due_date", "label": "Due date"},
    {"key": "doc_date", "label": "Invoice / document date"},
    {"key": "doc_id", "label": "Document / invoice no."},
    {"key": "category", "label": "Group by (category)"},
    {"key": "bucket", "label": "Aging bucket amount"},
    {"key": "days", "label": "Days past due"},
    {"key": "limit", "label": "Credit limit"},
    {"key": "total", "label": "Row total"},
    {"key": "ignore", "label": "Ignore"},
]
ROLE_KEYS = {r["key"] for r in ROLES}
SINGLE_ROLES = {"entity", "amount", "due_date", "doc_date", "doc_id", "days", "limit", "total"}

DEFAULT_EDGES = [0, 30, 60, 90, 120]
DEFAULT_THRESHOLDS = {"overdue_days": 90, "concentration_pct": 0.1, "limit_utilisation": 1.0}
TABLE_MAX = 2000
SAMPLE_SIZE = 400

# --------------------------------------------------------------------------- small helpers


def _blank(v: object) -> bool:
    """True for None, NaN, NaT and empty strings."""
    if v is None:
        return True
    if isinstance(v, str):
        return not v.strip()
    try:
        return bool(pd.isna(v))
    except (TypeError, ValueError):
        return False


def _norm(s: object) -> str:
    """Lowercase, dashes unified, punctuation to spaces, single spaces."""
    t = str(s).lower().replace("–", "-").replace("—", "-")
    t = re.sub(r"[_./()#:\"'`]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _to_float(v: object) -> float | None:
    """A number from a cell, or None if the cell is not numeric."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float, np.integer, np.floating)):
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else f
    if isinstance(v, str) and v.strip():
        try:
            return parse_amount(v)
        except ValueError:
            return None
    return None


def map_unique(s: pd.Series, fn) -> pd.Series:
    """Run a Series->Series function on the distinct values of ``s`` only, then broadcast the result
    back to every row. A daily AR export repeats the same few hundred labels (regions, buckets,
    status text, analysts) across tens of thousands of rows, so per-cell Python work is done once per
    label instead of once per row. Same values and dtype as ``fn(s)``."""
    n = len(s)
    if n < 512:
        return fn(s)
    try:
        codes, uniq = pd.factorize(s, use_na_sentinel=False)
    except TypeError:                       # unhashable cells: fall back to the plain pass
        return fn(s)
    if len(uniq) * 2 > n:                   # mostly distinct (e.g. document numbers): no gain
        return fn(s)
    res = fn(pd.Series(uniq, dtype=s.dtype if s.dtype != bool else object))
    return pd.Series(res.array.take(codes), index=s.index, name=s.name)


def _num(s: pd.Series) -> pd.Series:
    """Numeric series (NaN where blank or not a number). Fast path for already-numeric data."""
    fast = pd.to_numeric(s, errors="coerce")
    todo = fast.isna() & map_unique(s, lambda u: u.map(lambda v: isinstance(v, str) and bool(v.strip()))).astype(bool)
    if todo.any():
        fast = fast.astype("float64")
        fast[todo] = map_unique(s[todo], lambda u: u.map(_pct_or_amount)).astype("float64")
    return fast.astype("float64").replace([np.inf, -np.inf], np.nan)


def _pct_or_amount(v: str) -> float:
    s = v.strip()
    if s.endswith("%"):
        f = _to_float(s[:-1])
        return f / 100 if f is not None else float("nan")
    f = _to_float(s)
    return float("nan") if f is None else f


def _dates(s: pd.Series) -> pd.Series:
    """Datetime series from datetimes, Excel serials or date strings (NaT where unreadable)."""
    return map_unique(s, _dates_all)


def _dates_all(s: pd.Series) -> pd.Series:
    vals = []
    for v in s.tolist():
        if isinstance(v, (datetime, date)):
            vals.append(pd.Timestamp(v))
        elif isinstance(v, (int, float)) and not isinstance(v, bool) and 20000 < float(v) < 80000:
            vals.append(pd.Timestamp("1899-12-30") + pd.Timedelta(days=float(v)))
        elif isinstance(v, str) and v.strip():
            vals.append(v.strip())
        else:
            vals.append(None)
    return pd.to_datetime(pd.Series(vals, index=s.index, dtype=object), errors="coerce", format="mixed")


def _key_text(s: pd.Series) -> pd.Series:
    """Grouping keys as clean strings (see ``_key_text_all``), computed once per distinct value."""
    return map_unique(s, _key_text_all)


def _key_text_all(s: pd.Series) -> pd.Series:
    """Grouping keys as clean strings; blanks become '(blank)', 1001.0 becomes '1001'.

    Vectorized for the common cases — an ERP export has tens of thousands of rows and a dozen
    key columns, so a per-cell Python pass here dominated report build time. Numeric and
    all-string columns take fast NumPy/pandas paths; only a genuinely mixed object column falls
    back to the per-cell version (and matches it exactly).
    """

    def one(v: object) -> str:
        if _blank(v):
            return "(blank)"
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        if isinstance(v, (datetime, date)):
            return v.strftime("%Y-%m-%d")
        return re.sub(r"\s+", " ", str(v)).strip()

    if pd.api.types.is_bool_dtype(s):
        return s.map(one).astype(object)
    if pd.api.types.is_numeric_dtype(s):
        arr = pd.to_numeric(s, errors="coerce").to_numpy(dtype="float64")
        finite = np.isfinite(arr)
        intlike = finite & (arr == np.floor(arr))
        out = np.empty(len(arr), dtype=object)
        out[~finite] = "(blank)"
        if intlike.any():
            out[intlike] = arr[intlike].astype("int64").astype(str)
        other = finite & ~intlike
        if other.any():
            out[other] = arr[other].astype(str)
        return pd.Series(out, index=s.index, dtype=object)
    if pd.api.types.is_datetime64_any_dtype(s):
        out = s.dt.strftime("%Y-%m-%d")
        return out.where(~s.isna(), "(blank)").astype(object)
    if pd.api.types.infer_dtype(s, skipna=True) in ("string", "empty"):
        cleaned = s.astype("string").str.strip()
        # collapse internal runs of whitespace only on the (usually few) cells that have them —
        # the per-cell regex is what made this slow on 40k-row columns.
        need = (cleaned.str.contains("  ", regex=False, na=False)
                | cleaned.str.contains("\t", regex=False, na=False)
                | cleaned.str.contains("\n", regex=False, na=False))
        if need.any():
            cleaned = cleaned.mask(need, cleaned.str.replace(r"\s+", " ", regex=True))
        blank = cleaned.isna() | cleaned.eq("")
        return cleaned.mask(blank, "(blank)").astype(object)
    return s.map(one).astype(object)


def _display(v: object) -> str:
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, float):
        return f"{int(v):,}" if v.is_integer() else f"{v:,.2f}"
    return str(v).strip()


def _month_end(y: int, m: int) -> date:
    return date(y, m, calendar.monthrange(y, m)[1])


def _iso(d: object) -> str | None:
    if d is None or _blank(d):
        return None
    return d.strftime("%Y-%m-%d") if isinstance(d, (datetime, date)) else str(d)


def _safe(obj: object) -> object:
    """Strictly JSON-safe: NaN/inf -> None, numpy -> Python, dates -> ISO strings."""
    if isinstance(obj, dict):
        return {str(k): _safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_safe(v) for v in obj]
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, (datetime, date)):
        return None if obj is pd.NaT else obj.strftime("%Y-%m-%d")
    if isinstance(obj, np.generic):
        obj = obj.item()
    if isinstance(obj, float):
        return None if math.isnan(obj) or math.isinf(obj) else obj
    if isinstance(obj, int):
        return obj
    return None if _blank(obj) else str(obj)


def _r(v: float | None, nd: int = 2) -> float | None:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return None
    return round(float(v), nd)


# --------------------------------------------------------------------------- 1. reading

_TOTAL_RE = re.compile(r"^\s*(grand\s+|sub\s*-?\s*)?totals?\b|^\s*sum\b", re.I)
_TOTAL_ONLY_RE = re.compile(r"^\s*(grand\s+|sub\s*-?\s*)?totals?\s*:?\s*$|^\s*sum\s*:?\s*$", re.I)
_TIME = r"(?:[ T]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?"
_NUMERIC_DATE = re.compile(
    rf"^(?:\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}|\d{{1,2}}[-/.]\d{{1,2}}[-/.]\d{{2,4}}|\d{{4}}-\d{{2}}){_TIME}$"
)
_NAMED_DATE = re.compile(
    r"^(?:\d{1,2}(?:st|nd|rd|th)?[- ])?([a-z]{3,9})\.?[- ,]+(?:\d{1,2}(?:st|nd|rd|th)?,? )?(\d{2}|\d{4})$"
)


def _is_date_str(v: str) -> bool:
    s = v.strip().lower()
    if _NUMERIC_DATE.match(s):
        return True
    m = _NAMED_DATE.match(s)
    return bool(m and m.group(1) in MONTHS)


def _is_texty(v: object) -> bool:
    """A string that reads like a label: not a number and not a date."""
    if not isinstance(v, str) or not v.strip():
        return False
    return _to_float(v) is None and not _is_date_str(v)


def _read_raw(content: bytes, filename: str, sheet: str | None) -> tuple[pd.DataFrame, str | None, list[str]]:
    """Raw grid (no header) of the chosen sheet, the sheet name, and all sheet names."""
    if filename.lower().endswith((".xlsx", ".xlsm", ".xls")):
        try:
            book = pd.read_excel(io.BytesIO(content), sheet_name=None, header=None, dtype=object)
        except Exception as exc:  # pragma: no cover - depends on corruption mode
            raise IngestError(f"Could not read spreadsheet: {exc}") from exc
        sheets = [str(s) for s in book]
        if sheet is not None and sheet not in book:
            raise IngestError(f"No sheet named {sheet!r}. Sheets: {', '.join(sheets)}")
        # default: the sheet with the most filled cells (cover/notes sheets are usually small)
        chosen = sheet if sheet is not None else max(book, key=lambda s: int(book[s].notna().sum().sum()))
        raw = book[chosen]
        name: str | None = str(chosen)
    else:
        text = content.decode("utf-8-sig", errors="replace")
        if not text.strip():
            raise IngestError("The file is empty.")
        rows = list(csv.reader(io.StringIO(text), delimiter=_guess_delimiter(text)))
        width = max((len(r) for r in rows), default=0)
        raw = pd.DataFrame([r + [""] * (width - len(r)) for r in rows], dtype=object)
        name, sheets = None, []
    raw = raw.map(lambda v: (v.strip() or None) if isinstance(v, str) else v)
    raw = raw.dropna(how="all").reset_index(drop=True)
    if raw.empty:
        raise IngestError("The file has no rows.")
    return raw, name, sheets


def _header_row(raw: pd.DataFrame) -> int:
    """First row that is wide enough and made of labels; title rows above it are skipped."""
    width = int(raw.head(30).notna().sum(axis=1).max())
    need = max(2, 0.6 * width)
    rows = [[v for v in raw.iloc[i].tolist() if not _blank(v)] for i in range(min(20, len(raw)))]
    for i, cells in enumerate(rows):
        if len(cells) >= need and sum(_is_texty(v) for v in cells) >= 0.7 * len(cells):
            return i
    return next((i for i, cells in enumerate(rows) if len(cells) >= need), 0)


def _headers(cells: list) -> list[str]:
    out, seen = [], {}
    for j, h in enumerate(cells):
        if _blank(h):
            name = f"Column {j + 1}"
        elif isinstance(h, (datetime, date)):
            name = h.strftime("%Y-%m-%d")
        elif isinstance(h, float) and h.is_integer():
            name = str(int(h))
        else:
            name = re.sub(r"\s+", " ", str(h)).strip()
        seen[name] = seen.get(name, 0) + 1
        out.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
    return out


def _total_label(row: list) -> str | None:
    """The total label if this row is a total/subtotal row, else None."""
    cells = [v for v in row if not _blank(v)]
    first = next((v for v in cells if isinstance(v, str)), None)
    if first is None or not _TOTAL_RE.match(first):
        return None
    others = [v for v in cells if v is not first and _is_texty(v)]
    return first if (_TOTAL_ONLY_RE.match(first) or not others) else None


def _drop_noise(df: pd.DataFrame, headers: list[str]) -> tuple[pd.DataFrame, int, dict]:
    """Remove blank, repeated-header, trailing-note and total rows. Returns footer totals."""
    keep, footer = [], {}
    rows = df.values.tolist()
    for i, row in enumerate(rows):
        filled = [v for v in row if not _blank(v)]
        if not filled:
            continue
        if sum(str(v) == h for v, h in zip(row, headers, strict=False)) >= max(2, 0.8 * len(filled)):
            continue
        label = _total_label(row)
        if label is not None:
            if not re.match(r"^\s*sub", label, re.I):
                footer = {h: f for h, v in zip(headers, row, strict=False) if (f := _to_float(v)) is not None}
            continue
        keep.append(i)
    while keep:  # trailing notes ("Printed by ...") have at most one filled cell
        last = [v for v in rows[keep[-1]] if not _blank(v)]
        if len(last) <= 1 and len(df.columns) > 2 and _is_texty(last[0]):
            keep.pop()
        else:
            break
    blank = sum(1 for row in rows if all(_blank(v) for v in row))
    return df.iloc[keep].reset_index(drop=True), len(rows) - len(keep) - blank, footer


def _day_date(text: str) -> date | None:
    """A day-level date mentioned in free text ("as at 30 November 2026", "as of 11/30/2026")."""
    s = text.lower()
    cands: list[tuple[int, int, int]] = []
    for m in re.finditer(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b", s):
        cands.append((int(m.group(1)), int(m.group(2)), int(m.group(3))))
    for m in re.finditer(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})\b", s):
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y = y + 2000 if y < 100 else y
        cands.append((y, b, a) if a > 12 else (y, a, b))  # month-first unless impossible
    for m in re.finditer(r"\b(\d{1,2})(?:st|nd|rd|th)?[\s-]+([a-z]{3,9})\.?,?[\s-]+(\d{4})\b", s):
        if m.group(2) in MONTHS:
            cands.append((int(m.group(3)), MONTHS[m.group(2)], int(m.group(1))))
    for m in re.finditer(r"\b([a-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", s):
        if m.group(1) in MONTHS:
            cands.append((int(m.group(3)), MONTHS[m.group(1)], int(m.group(2))))
    for y, mo, d in cands:
        try:
            return date(y, mo, d)
        except ValueError:
            continue
    return None


def _month_date(text: str) -> date | None:
    """Last day of a month mentioned in text ("Nov-26", "2026-11")."""
    try:
        p = parse_period(text)
    except (ValueError, OverflowError):  # pragma: no cover - defensive
        return None
    if not p:
        return None
    y, m = map(int, p.split("-"))
    return _month_end(y, m)


def detect_as_of(titles: list[str], filename: str) -> str | None:
    """As-of date from title rows (day first, then month) or else from the filename."""
    for t in titles:
        if d := _day_date(t):
            return d.isoformat()
    for t in titles:
        if re.search(r"\b(as (at|of)|period|month|ending|ended|end)\b", t, re.I) and (d := _month_date(t)):
            return d.isoformat()
    stem = Path(filename).stem.replace("_", " ")
    d = _day_date(stem) or _month_date(stem)
    return d.isoformat() if d else None


def read_any(content: bytes, filename: str, sheet: str | None = None) -> tuple[pd.DataFrame, dict]:
    """Read CSV/TSV/XLSX bytes into a clean DataFrame plus an info dict (see the contract, section 1).

    The frame keeps raw cell values (numbers, datetimes, strings); ``profile`` and ``run`` interpret
    them. ``df.attrs`` carries ``as_of`` and ``footer_totals`` (from a dropped grand-total row).
    """
    raw, sheet_name, sheets = _read_raw(content, filename, sheet)
    hdr = _header_row(raw)
    headers = _headers(raw.iloc[hdr].tolist())
    titles = [" ".join(str(v) for v in raw.iloc[i].tolist() if not _blank(v)) for i in range(hdr)]
    titles = [t for t in titles if t.strip()]
    body = raw.iloc[hdr + 1 :].copy()
    body.columns = headers
    blank_cols = [h for h in headers if h.startswith("Column ") and body[h].isna().all()]
    body = body.drop(columns=blank_cols)
    headers = [h for h in headers if h not in blank_cols]
    df, dropped, footer = _drop_noise(body, headers)
    as_of = detect_as_of(titles, filename)
    df.attrs["as_of"] = as_of
    df.attrs["footer_totals"] = footer
    info = {
        "sheet": sheet_name,
        "sheets": sheets,
        "header_row": int(hdr),
        "title": titles[0] if titles else None,
        "as_of": as_of,
        "rows": int(len(df)),
        "dropped_rows": int(dropped),
    }
    return df, info


# --------------------------------------------------------------------------- 2. profiling

_BUCKET_FILLER = re.compile(r"\b(days?|dys|past due|overdue|aged|ageing|aging|bucket|old|outstanding|due)\b")
_PERCENT_HINT = re.compile(r"%|\b(pct|percent|percentage|margin|rate|utili[sz]ation|share)\b")
_DAYS_HINT = re.compile(r"\b(days?|dpd|age|aging|ageing)\b")
_NUMBER_HINT = re.compile(
    r"\b(qty|quantity|units?|count|number|no|num|year|score|rating|rank|terms|months?|"
    r"weeks?|hours?|headcount|fte|items?)\b"
)
_MONEY_HINT = re.compile(
    r"\b(amount|amt|balance|bal|total|value|revenue|sales|price|cost|limit|outstanding|"
    r"paid|net|gross|fee|spend|budget|usd|eur|gbp)\b"
)
_ID_HINT = re.compile(r"\b(id|no|nbr|num|number|ref|reference|code|key)\b|#|^invoice$|^document$")
_DATE_HINT = re.compile(r"\b(date|dated|due|dt|day|month|period|posted|issued)\b")
_ENTITY_RE = re.compile(
    r"\b(customer|client|debtor|vendor|supplier|payee|creditor|tenant|counterparty|party|"
    r"account name|company|name|account|member|patient|store|buyer)\b"
)
_ENTITY_EXACT = {
    "customer",
    "customer name",
    "client",
    "client name",
    "debtor",
    "vendor",
    "vendor name",
    "supplier",
    "supplier name",
    "payee",
    "name",
    "account name",
    "company",
    "counterparty",
}
_CATEGORY_RE = re.compile(
    r"\b(rep|representative|salesperson|sales person|owner|collector|manager|region|"
    r"territory|country|state|city|branch|division|department|dept|segment|status|type|"
    r"class|classification|group|terms|currency|channel|product|category|team|industry|"
    r"tier|brand|sku|location|site)\b"
)
_LIMIT_RE = re.compile(r"\b(credit limit|limit|credit line)\b")
_DOC_DATE_RE = re.compile(r"\b(invoice|inv|doc|document|bill|posting|issue|transaction|txn)\b.*\bdate\b")
_DOC_ID_RE = re.compile(r"\b(invoice|inv|document|doc|bill|reference|ref|transaction|txn|order|po|receipt)\b")
_AMOUNT_SCORES = [
    (
        3,
        re.compile(
            r"\b(balance|bal|outstanding|open amount|open balance|amount due|balance due|remaining|unpaid|"
            r"open)\b"
        ),
    ),
    (2, re.compile(r"\b(amount|amt|value|revenue|sales|net|gross|spend|cost|price|income)\b")),
    (1, re.compile(r"\btotal\b")),
]
_CAT_PRIORITY = [
    r"\b(rep|salesperson|sales person|collector|manager|owner)\b",
    r"\b(region|territory|country|branch|division|department|site|location)\b",
    r"\b(segment|industry|tier|channel|product|category|group|class|type|team)\b",
]


@functools.lru_cache(maxsize=8192)
def bucket_range(name: str) -> tuple[int | None, int | None, bool] | None:
    """Parse an aging-bucket header into (lo_days, hi_days, open_form) or None.

    "Current" -> (None, 0); "1 - 30 days" -> (1, 30); "90+" / "Over 90" / ">90" -> (91, None);
    "30 days" -> (30, None, open_form=True) whose hi is later set from the next bucket.
    """
    raw = _norm(name)
    had_day = bool(re.search(r"\bdays?\b|\bdys\b", raw))
    s = re.sub(r"\s+", " ", _BUCKET_FILLER.sub(" ", raw)).strip()
    if re.fullmatch(r"current|not (yet )?due|not overdue|within terms|0", s) or re.fullmatch(
        r"current|not (yet )?due|not overdue|within terms", raw
    ):
        return (None, 0, False)
    if m := re.fullmatch(r"(\d{1,3}) ?(?:-|to) ?(\d{1,3})", s):
        lo, hi = int(m.group(1)), int(m.group(2))
        return (lo, hi, False) if lo <= hi else None
    if m := re.fullmatch(
        r"(?:over|more than|above|older than|greater than|>) ?(\d{1,3})|(\d{1,3}) ?\+|\+ ?(\d{1,3})", s
    ):
        n = int(next(g for g in m.groups() if g))
        return (n + 1, None, False)
    if m := re.fullmatch(
        r"(?:>= ?(\d{1,3}))|(\d{1,3}) (?:and|&) (?:over|above|older|more)|(\d{1,3}) plus", s
    ):
        return (int(next(g for g in m.groups() if g)), None, False)
    if had_day and (m := re.fullmatch(r"(\d{1,3})", s)):
        return (int(m.group(1)), None, True)
    return None


def _bucket_ranges(names: list[str]) -> dict[str, list]:
    """Bucket ranges for several headers, closing open-form ("30 days") buckets at the next bucket."""
    parsed = {n: bucket_range(n) for n in names}
    parsed = {n: r for n, r in parsed.items() if r is not None}
    los = sorted(r[0] for r in parsed.values() if r[0] is not None)
    out = {}
    for n, (lo, hi, open_form) in parsed.items():
        if open_form:
            nxt = [x for x in los if x > lo]
            hi = nxt[0] - 1 if nxt else None
        out[n] = [lo, hi]
    return out


def _sample(vals: list) -> list:
    if len(vals) <= SAMPLE_SIZE:
        return vals
    step = len(vals) / SAMPLE_SIZE
    return [vals[int(i * step)] for i in range(SAMPLE_SIZE)]


def _is_date_value(v: object, norm: str) -> bool:
    if isinstance(v, (datetime, date)):
        return True
    if isinstance(v, str):
        return _is_date_str(v)
    f = _to_float(v)
    return f is not None and 20000 < f < 80000 and bool(_DATE_HINT.search(norm))


def infer_type(name: str, vals: list) -> str:
    """Column type from its header and non-blank values (see the contract's type list)."""
    if not vals:
        return "empty"
    norm, samp = _norm(name), _sample(vals)
    n = len(samp)
    if sum(_is_date_value(v, norm) for v in samp) >= 0.9 * n:
        return "date"
    if sum(isinstance(v, str) and v.strip().endswith("%") for v in samp) >= 0.9 * n:
        return "percent"
    nums = [_to_float(v) for v in samp]
    if sum(x is not None for x in nums) >= 0.9 * n:
        return _numeric_type(
            name, norm, [x for x in nums if x is not None], len(set(map(str, vals))), len(vals)
        )
    return _text_type(name, vals)


def _numeric_type(name: str, norm: str, nums: list[float], uniq: int, count: int) -> str:
    if bucket_range(name):
        return "money"
    if _PERCENT_HINT.search(name.lower()) and all(abs(x) <= 2 for x in nums):
        return "percent"
    if (
        _ID_HINT.search(name.lower())
        and all(x.is_integer() for x in nums)
        and not _MONEY_HINT.search(norm)
        and (uniq >= 0.9 * count or _DOC_ID_RE.search(norm))
    ):
        return "id"
    if _DAYS_HINT.search(norm) or (_NUMBER_HINT.search(norm) and not _MONEY_HINT.search(norm)):
        return "number"
    return "money"


def _text_type(name: str, vals: list) -> str:
    strs = [str(v).strip() for v in vals]
    uniq = len(set(strs))
    digits = sum(bool(re.search(r"\d", s)) for s in strs)
    lengths = sorted(len(s) for s in strs)
    if (
        len(strs) >= 5
        and uniq >= 0.95 * len(strs)
        and digits >= 0.8 * len(strs)
        and lengths[len(lengths) // 2] <= 24
    ):
        return "id"
    if _ID_HINT.search(name.lower()) and uniq >= 0.5 * len(strs) and digits >= 0.5 * len(strs):
        return "id"
    if uniq <= 50 and (uniq <= 0.5 * len(strs) or (len(strs) <= 10 and uniq < len(strs))):
        return "category"
    return "text"


def _stats(vals: list, ctype: str, series: pd.Series) -> tuple:
    """(min, max, sum) for numeric and date columns."""
    if ctype in ("money", "number", "percent", "id"):
        x = _num(series).dropna()
        if x.empty:
            return None, None, None
        return _r(x.min(), 4), _r(x.max(), 4), (None if ctype == "id" else _r(x.sum(), 2))
    if ctype == "date":
        d = _dates(series).dropna()
        return (_iso(d.min()), _iso(d.max()), None) if not d.empty else (None, None, None)
    return None, None, None


def _keyword_role(name: str, ctype: str) -> tuple[str | None, float]:
    """Role suggested from header words and the column type."""
    n = _norm(name)
    numeric = ctype in ("money", "number")
    if ctype == "empty":
        return "ignore", 0.9
    if numeric and bucket_range(name):
        return "bucket", 0.9
    if numeric and _LIMIT_RE.search(n):
        return "limit", 0.9
    if ctype == "date":
        if re.search(r"\bdue\b", n):
            return "due_date", 0.9
        if _DOC_DATE_RE.search(n) or n in ("invoice date", "date of invoice"):
            return "doc_date", 0.9
        return "date", 0.7
    if numeric and _DAYS_HINT.search(n):
        return "days", 0.8
    if ctype == "id" or (
        ctype in ("text", "category") and _DOC_ID_RE.search(n) and _ID_HINT.search(name.lower())
    ):
        return ("doc_id", 0.85) if _DOC_ID_RE.search(n) else (None, 0.0)
    if ctype in ("text", "category"):
        if _CATEGORY_RE.search(n):
            return "category", 0.8
        if _ENTITY_RE.search(n):
            return "entity", 0.9 if n in _ENTITY_EXACT else 0.7
        return ("category", 0.5) if ctype == "category" else (None, 0.0)
    if ctype == "money":
        for score, rx in _AMOUNT_SCORES:
            if rx.search(n):
                return "amount", 0.5 + 0.15 * score
    return None, 0.0


def _detect_total(df: pd.DataFrame, prof: list[dict]) -> None:
    """Mark a money column as ``total`` when it equals the row sum of the bucket columns."""
    buckets = [p["name"] for p in prof if p["role"] == "bucket"]
    if len(buckets) < 2:
        return
    bsum = sum(_num(df[b]).fillna(0) for b in buckets)
    for p in prof:
        if p["type"] != "money" or p["role"] in ("bucket", "limit"):
            continue
        x = _num(df[p["name"]])
        ok = x.notna()
        if ok.sum() == 0:
            continue
        close = ((x - bsum).abs() <= 1.0 + 0.001 * x.abs()) & ok
        if close.sum() >= 0.95 * ok.sum():
            p["role"], p["confidence"] = "total", 0.95


def _dedupe_roles(prof: list[dict]) -> None:
    """Keep one column per single-valued role (the most confident, then the first)."""
    for role in SINGLE_ROLES:
        holders = [p for p in prof if p["role"] == role]
        if len(holders) < 2:
            continue
        best = max(holders, key=lambda p: p["confidence"])  # first wins ties
        for p in holders:
            if p is not best:
                p["role"] = {"entity": "category", "due_date": "date", "doc_date": "date"}.get(role)
                p["confidence"] = 0.4 if p["role"] else 0.0


def profile(df: pd.DataFrame) -> list[dict]:
    """One entry per column with its type, suggested role, confidence and summary stats."""
    out = []
    for col in df.columns:
        s = df[col]
        vals = [v for v in s.tolist() if not _blank(v)]
        ctype = infer_type(col, vals)
        role, conf = _keyword_role(col, ctype)
        mn, mx, sm = _stats(vals, ctype, s)
        uniq = len(set(map(str, vals)))
        sample, seen = [], set()
        for v in vals:
            d = _display(v)
            if d not in seen:
                seen.add(d)
                sample.append(d)
            if len(sample) == 5:
                break
        out.append(
            {
                "name": str(col),
                "type": ctype,
                "role": role,
                "confidence": round(conf, 2),
                "non_null": len(vals),
                "unique": uniq,
                "sample": sample,
                "min": mn,
                "max": mx,
                "sum": sm,
            }
        )
    ranges = _bucket_ranges([p["name"] for p in out if p["role"] == "bucket"])
    for p in out:
        if p["role"] == "bucket":
            p["bucket_range"] = ranges.get(p["name"], [None, None])
    _detect_total(df, out)
    _dedupe_roles(out)
    if not any(p["role"] in ("amount", "total", "bucket") for p in out):
        spare = next((p for p in out if p["type"] == "money" and p["role"] is None), None)
        if spare:
            spare["role"], spare["confidence"] = "amount", 0.4
    return _safe(out)


# --------------------------------------------------------------------------- 3. recipe


def _with_role(prof_or_cols, role: str) -> list[str]:
    if isinstance(prof_or_cols, dict):
        return [c for c, v in prof_or_cols.items() if v.get("role") == role]
    return [p["name"] for p in prof_or_cols if p["role"] == role]


def _rank_categories(prof: list[dict]) -> list[str]:
    """Category columns, most useful grouping first (rep, then region, then segment-like, then the rest)."""
    cats = [p for p in prof if p["role"] == "category" and 1 < p["unique"] <= 50]

    def rank(p: dict) -> int:
        n = _norm(p["name"])
        return next((i for i, rx in enumerate(_CAT_PRIORITY) if re.search(rx, n)), len(_CAT_PRIORITY))

    return [p["name"] for p in sorted(cats, key=rank)]


def _aging_default(cols: dict) -> dict:
    for basis, role in (
        ("buckets", "bucket"),
        ("due_date", "due_date"),
        ("days", "days"),
        ("doc_date", "doc_date"),
    ):
        if _with_role(cols, role):
            return {"enabled": True, "basis": basis, "buckets": list(DEFAULT_EDGES)}
    return {"enabled": False, "basis": "due_date", "buckets": list(DEFAULT_EDGES)}


def suggest_recipe(profile: list[dict], info: dict | None = None) -> dict:
    """Sensible default recipe from a profile (and the read info for title/as-of)."""
    info = info or {}
    cols = {}
    for p in profile:
        cols[p["name"]] = {"role": p["role"], "label": p["name"]}
        if p.get("bucket_range") is not None:
            cols[p["name"]]["bucket_range"] = p["bucket_range"]
    measure = (_with_role(cols, "amount") or _with_role(cols, "total") or [None])[0]
    entity = _with_role(cols, "entity")
    cats = _rank_categories(profile)
    dims = (entity + cats[:1]) if entity else cats[:2]
    aging = _aging_default(cols)
    title = info.get("title") or ("Aging report" if aging["enabled"] else "Report")
    return {
        "columns": cols,
        "measure": measure,
        "dimensions": dims,
        "aging": aging,
        "as_of": info.get("as_of"),
        "compare": {"enabled": True, "key": dims[0] if dims else None},
        "top_n": 10,
        "thresholds": dict(DEFAULT_THRESHOLDS),
        "filters": [],
        "title": title,
    }


def _complete(recipe: dict) -> dict:
    """Fill any keys a caller left out, without mutating the input."""
    r = copy.deepcopy(recipe or {})
    r.setdefault("columns", {})
    r.setdefault("measure", None)
    r.setdefault("dimensions", [])
    r["aging"] = {
        "enabled": False,
        "basis": "due_date",
        "buckets": list(DEFAULT_EDGES),
        **(r.get("aging") or {}),
    }
    r["compare"] = {"enabled": True, "key": None, **(r.get("compare") or {})}
    r["thresholds"] = {**DEFAULT_THRESHOLDS, **(r.get("thresholds") or {})}
    r["top_n"] = int(r.get("top_n") or 10)
    r.setdefault("filters", [])
    r.setdefault("as_of", None)
    r["title"] = r.get("title") or "Report"
    return r


# --------------------------------------------------------------------------- brief parsing

_ROLE_WORDS = [
    (r"credit limit|limit", "limit"),
    (r"due date|due", "due_date"),
    (r"invoice date|document date|doc date|bill date|posting date", "doc_date"),
    (r"invoice (?:number|no|#|id)|document (?:number|no|id)|reference|invoice|doc id|ref", "doc_id"),
    (r"days past due|days overdue|days outstanding|days|age", "days"),
    (r"row total|total", "total"),
    (r"amount|balance|outstanding|value|measure|revenue|sales", "amount"),
    (r"customer|client|vendor|supplier|debtor|entity|name|account", "entity"),
    (r"date", "date"),
    (r"category|dimension|group|region|segment|rep", "category"),
    (r"bucket", "bucket"),
    (r"ignored?|nothing|irrelevant", "ignore"),
]
_ROLE_NOTE = {
    "amount": "the amount",
    "entity": "the customer / name",
    "due_date": "the due date",
    "doc_date": "the invoice date",
    "doc_id": "the document number",
    "days": "days past due",
    "limit": "the credit limit",
    "total": "the row total",
    "date": "a date",
    "category": "a grouping",
    "bucket": "an aging bucket",
    "ignore": "ignored",
}
_STOP_LIST = re.compile(
    r"\b(compare|comparing|flag|flagging|top|show|only|exclude|ignore|with|where|over|"
    r"more than|for|vs|versus|against|sorted|sort|please|in \d+)\b.*$"
)
_FILLER = {
    "please",
    "i",
    "want",
    "need",
    "would",
    "like",
    "a",
    "an",
    "the",
    "report",
    "show",
    "me",
    "give",
    "can",
    "you",
    "also",
    "and",
    "then",
    "it",
    "to",
    "of",
    "make",
    "build",
    "create",
    "this",
    "that",
    "file",
    "data",
    "my",
    "us",
    "we",
    "let",
    "lets",
    "s",
    "everything",
    "all",
    "thanks",
    "thank",
    "just",
    "is",
}


def match_column(
    phrase: str, profile: list[dict], recipe: dict | None = None, cutoff: float = 0.6
) -> str | None:
    """Fuzzy, case-insensitive column lookup against names and labels."""
    p = _norm(phrase)
    p = re.sub(r"^(the|column|field)\s+|\s+(column|field)$", "", p).strip()
    p = re.sub(r"^(the|column)\s+", "", p).strip()
    if not p:
        return None
    keys: dict[str, str] = {}
    for prof in profile:
        keys.setdefault(_norm(prof["name"]), prof["name"])
    for name, c in ((recipe or {}).get("columns") or {}).items():
        if c.get("label"):
            keys.setdefault(_norm(c["label"]), name)
    if p in keys:
        return keys[p]
    if len(p) >= 3:
        pref = [k for k in keys if k.startswith(p)]
        if pref:
            return keys[min(pref, key=len)]
        words = [k for k in keys if re.search(rf"\b{re.escape(p)}\b", k)]
        if words:
            return keys[min(words, key=len)]
    close = difflib.get_close_matches(p, list(keys), n=1, cutoff=cutoff)
    return keys[close[0]] if close else None


def _role_of(text: str) -> str | None:
    t = _norm(text)
    t = re.sub(r"^(the|a|an|our|its)\s+", "", t)
    for rx, role in _ROLE_WORDS:
        if re.search(rf"\b(?:{rx})\b", t):
            return role
    return None


@dataclass
class _Brief:
    profile: list[dict]
    recipe: dict
    notes: list[str] = field(default_factory=list)
    raw: str = ""  # the current clause in its original case (for titles and filter values)

    def col(self, phrase: str) -> str | None:
        return match_column(phrase, self.profile, self.recipe)

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)


def _assign_role(b: _Brief, col: str, role: str) -> None:
    """Set a column's role, demoting any other holder of a single-valued role, and update the recipe."""
    r, cols = b.recipe, b.recipe["columns"]
    cols.setdefault(col, {"role": None, "label": col})
    if role in SINGLE_ROLES:
        for other, c in cols.items():
            if other != col and c.get("role") == role:
                c["role"] = "category" if role == "entity" else None
    cols[col]["role"] = role
    dims = r["dimensions"]
    if role == "amount":
        r["measure"] = col
    elif role == "entity":
        r["dimensions"] = [col] + [d for d in dims if d != col]
        r["compare"]["key"] = col
    elif role == "ignore":
        r["dimensions"] = [d for d in dims if d != col]
        if r["measure"] == col:
            r["measure"] = None
    elif role in ("due_date", "doc_date", "days") and r["aging"]["basis"] != "buckets" and (
        role == "due_date" or not _with_role(cols, "due_date")  # a due date beats invoice date or days
    ):
        r["aging"].update(enabled=True, basis=role)
    if role == "bucket":
        r["aging"].update(enabled=True, basis="buckets")
    label = cols[col].get("label") or col
    if role == "amount":
        b.note(f"Using '{label}' as the amount")
    else:
        b.note(f"Treating '{label}' as {_ROLE_NOTE.get(role, role)}")


def _h_role(b: _Brief, clause: str) -> bool:
    """ "X is the amount", "X = customer", "X means due date"."""
    m = re.match(
        r"^(?:use\s+)?(?P<col>.+?)\s*(?:\bis\b|\bare\b|=|\bmeans\b|\bholds\b|\bcontains\b|\bas\b)"
        r"\s*(?P<role>.+)$",
        clause,
    )
    if not m:
        return False
    col_txt, role_txt = m.group("col"), m.group("role")
    role = _role_of(role_txt)
    col = b.col(col_txt)
    if role is None or col is None:
        alt_role, alt_col = _role_of(col_txt), b.col(role_txt)  # "customer = Client Name"
        if alt_role and alt_col and role is None:
            role, col = alt_role, alt_col
    if role is None:
        return False
    if col is None:
        b.note(f"Could not find a column called '{col_txt.strip()}'")
        return True
    _assign_role(b, col, role)
    return True


def _h_group(b: _Brief, clause: str) -> bool:
    m = re.search(
        r"\b(?:group(?:ed)?|split|break(?:\s*it)?\s*down|breakdown|segment|summari[sz]e|analy[sz]e|"
        r"show(?:\s+it)?|totals?|subtotal)\s*(?:it\s+|them\s+)?(?:by|per)\s+(?P<list>.+)$",
        clause,
    ) or re.match(r"^(?:by|per)\s+(?P<list>.+)$", clause)
    if not m:
        return False
    text = _STOP_LIST.sub("", m.group("list")).strip()
    whole = b.col(text)
    parts = (
        [whole]
        if whole and _norm(text) == _norm(whole)
        else [b.col(x) for x in re.split(r",|\band\b|&|\bthen\b|/|\+", text) if x.strip()]
    )
    dims = [d for d in dict.fromkeys(parts) if d]
    if not dims:
        b.note(f"Could not find a column to group by in '{text}'")
        return True
    b.recipe["dimensions"] = dims
    if b.recipe["compare"].get("key") not in dims:
        b.recipe["compare"]["key"] = dims[0]
    labels = [b.recipe["columns"].get(d, {}).get("label") or d for d in dims]
    b.note("Grouping by " + ", then ".join(labels))
    return True


def _h_compare(b: _Brief, clause: str) -> bool:
    if not re.search(
        r"\b(compare|comparison|comparing|vs\.?|versus|against|movement|change)\b", clause
    ) or not re.search(r"\b(last|previous|prior|month|period|file|upload|before)\b|\bcompare\b", clause):
        return False
    r = b.recipe
    m = re.search(r"\b(?:on|by|using|key(?:ed)? on)\s+(?P<col>[\w\s'-]+)$", clause)
    key = b.col(m.group("col")) if m else None
    r["compare"]["enabled"] = True
    r["compare"]["key"] = key or r["compare"].get("key") or (r["dimensions"][0] if r["dimensions"] else None)
    k = r["compare"]["key"]
    b.note(
        f"Comparing with the previous file on '{r['columns'].get(k, {}).get('label') or k}'"
        if k
        else "Comparing totals with the previous file"
    )
    return True


def _set_edges(b: _Brief, edges: list[int], how: str) -> None:
    ag = b.recipe["aging"]
    if ag["basis"] == "buckets":
        b.note("The file is already bucketed, so its own bucket columns are used")
        return
    ag["buckets"] = edges
    basis_col = (_with_role(b.recipe["columns"], ag["basis"]) or [None])[0]
    ag["enabled"] = basis_col is not None
    if basis_col:
        b.note(f"Aging from '{basis_col}' in {how}")
    else:
        b.note("No due date, invoice date or days column found, so aging is off")


def _h_buckets(b: _Brief, clause: str) -> bool:
    if m := re.search(r"\bbuckets?\s+of\s+(\d+)\s*(?:-\s*)?days?\b|\b(\d+)[\s-]*days?\s+buckets?\b", clause):
        n = int(m.group(1) or m.group(2))
        if n > 0:
            _set_edges(b, [n * i for i in range(5)], f"{n}-day buckets")
        return True
    ranges = re.findall(r"(\d+)\s*-\s*(\d+)", clause)
    if len(ranges) >= 2 and ("bucket" in clause or "," in clause or len(ranges) >= 3):
        edges = sorted({0, *(int(hi) for _lo, hi in ranges)})
        tail = re.search(r"(\d+)\s*\+|over\s+(\d+)", clause)
        if tail:
            edges = sorted(set(edges) | {int(tail.group(1) or tail.group(2))})
        labels = ", ".join(_edge_buckets(edges, False)[i]["label"] for i in range(len(edges) + 1))
        _set_edges(b, edges, f"buckets {labels}")
        return True
    return False


def _h_overdue(b: _Brief, clause: str) -> bool:
    m = re.search(
        r"\b(?:over|more than|older than|greater than|above|beyond|past|>)\s*(\d+)\s*\+?\s*days?\b|"
        r"\b(\d+)\s*\+\s*days?\b",
        clause,
    )
    if not m or re.search(r"\bwhere\b|\bonly\b", clause):
        return False
    n = int(m.group(1) or m.group(2))
    b.recipe["thresholds"]["overdue_days"] = n
    if not b.recipe["aging"]["enabled"]:
        dflt = _aging_default(b.recipe["columns"])
        if dflt["enabled"]:
            b.recipe["aging"].update(enabled=True, basis=dflt["basis"])
    b.note(f"Flagging items over {n} days")
    return True


def _h_top(b: _Brief, clause: str) -> bool:
    m = re.search(r"\btop\s*(\d+)\b", clause)
    if not m:
        return False
    b.recipe["top_n"] = max(1, min(100, int(m.group(1))))
    b.note(f"Top {b.recipe['top_n']}")
    return True


def _filter_value(v: str) -> object:
    v = v.strip().strip("'\"")
    f = _to_float(v)
    return f if f is not None and re.fullmatch(r"[-$€£\d,.\s()]+", v) else v


def _h_filter(b: _Brief, clause: str) -> bool:
    m = re.search(
        r"\b(?P<neg>exclude|ignore|drop|remove|except|without|only|just|where|filter)\b.*?"
        r"(?:\bwhere\b\s*|\bfor\b\s*|\brows?\b\s*)?(?P<col>[\w\s'-]+?)\s*"
        r"(?P<op>is not|isn't|is|=|==|!=|equals|in|>|<|over|under|above|below|greater than|less than)"
        r"\s+(?P<val>.+)$",
        b.raw,
        re.I,
    )
    if not m or not re.search(r"\b(where|only|just|filter|rows?)\b", clause):
        return False
    col = b.col(re.sub(r"^(rows?|where|for|the)\s+", "", m.group("col").strip()))
    if col is None:
        b.note(f"Could not find a column called '{m.group('col').strip()}' to filter on")
        return True
    op_txt, vals = m.group("op"), [x for x in re.split(r",|\bor\b|\band\b", m.group("val")) if x.strip()]
    op_txt = op_txt.lower()
    negative = m.group("neg").lower() in (
        "exclude",
        "ignore",
        "drop",
        "remove",
        "except",
        "without",
    ) or op_txt in ("is not", "isn't", "!=")
    if op_txt in (">", "over", "above", "greater than", "<", "under", "below", "less than"):
        op = ">" if op_txt in (">", "over", "above", "greater than") else "<"
        value: object = _filter_value(vals[0])
    elif len(vals) > 1 or op_txt == "in":
        op, value = "in", [_filter_value(v) for v in vals]
    else:
        op, value = "==", _filter_value(vals[0])
    if negative and op in ("==", "in"):
        op = "!=" if op == "==" else "not in"
    flt = {"column": col, "op": op, "value": value}
    b.recipe["filters"].append(flt)
    b.note(f"Only rows where {_describe_filter(flt)}")
    return True


def _describe_filter(f: dict) -> str:
    v = f["value"]
    shown = ", ".join(map(str, v)) if isinstance(v, list) else str(v)
    words = {"==": "is", "!=": "is not", "in": "is one of", "not in": "is not one of", ">": ">", "<": "<"}
    return f"{f['column']} {words.get(f['op'], f['op'])} {shown}"


def _h_exclude_col(b: _Brief, clause: str) -> bool:
    m = re.match(
        r"^(?:exclude|ignore|drop|hide|remove|skip)\s+(?:the\s+)?(?:columns?\s+)?(?P<cols>.+)$", clause
    )
    if not m or re.search(r"\bwhere\b", clause):
        return False
    found = [b.col(x) for x in re.split(r",|\band\b|&", m.group("cols")) if x.strip()]
    if not any(found):
        b.note(f"Could not find a column called '{m.group('cols').strip()}'")
        return True
    for col in filter(None, found):
        _assign_role(b, col, "ignore")
    return True


def _h_limit(b: _Brief, clause: str) -> bool:
    if not re.search(r"\b(credit )?limits?\b", clause):
        return False
    if m := re.search(r"(\d+)\s*%\s*of\s*(?:the\s*|their\s*)?(?:credit\s*)?limit", clause):
        b.recipe["thresholds"]["limit_utilisation"] = int(m.group(1)) / 100
    limit = _with_role(b.recipe["columns"], "limit")
    if limit:
        u = b.recipe["thresholds"]["limit_utilisation"]
        b.note(f"Checking balances against '{limit[0]}' (flag above {u:.0%} of limit)")
    else:
        b.note("No credit limit column found; say which column it is, e.g. 'Limit is the credit limit'")
    return True


def _h_title(b: _Brief, clause: str) -> bool:
    m = re.search(r"\b(?:title|call it|name it|titled)\s*[:=]?\s*(?P<t>.+)$", b.raw, re.I)
    if not m:
        return False
    b.recipe["title"] = m.group("t").strip().strip("'\"")
    b.note(f"Title: {b.recipe['title']}")
    return True


def _h_as_of(b: _Brief, clause: str) -> bool:
    m = re.search(r"\bas (?:at|of)\s+(?P<d>.+)$", clause)
    if not m:
        return False
    d = _day_date(m.group("d")) or _month_date(m.group("d"))
    if d:
        b.recipe["as_of"] = d.isoformat()
        b.note(f"As of {d.isoformat()}")
    return bool(d)


def _h_concentration(b: _Brief, clause: str) -> bool:
    m = re.search(r"concentrat\w*.*?(\d+(?:\.\d+)?)\s*%|(\d+(?:\.\d+)?)\s*%.*concentrat", clause)
    if not m:
        return False
    v = float(m.group(1) or m.group(2)) / 100
    b.recipe["thresholds"]["concentration_pct"] = v
    b.note(f"Flagging any single name above {v:.0%} of the total")
    return True


_HANDLERS = [
    _h_title,
    _h_as_of,
    _h_filter,
    _h_exclude_col,
    _h_buckets,
    _h_compare,
    _h_overdue,
    _h_top,
    _h_limit,
    _h_concentration,
    _h_group,
]


def _clauses(text: str) -> list[str]:
    """Split a brief into clauses, keeping bucket lists ("0-30, 31-60, 90+") and 1,000s intact."""
    t = text.replace("–", "-").replace("—", "-")
    t = re.sub(r"(\d),(\d{3})\b", r"\1\2", t)
    t = re.sub(
        r"(\d+\s*-\s*\d+|\d+\s*\+)\s*(?:days?)?\s*,\s*(?=\d+\s*(?:-|\+)|over\s+\d)",
        lambda m: m.group(0).replace(",", " ~"),
        t,
    )
    for _ in range(3):  # chains of ranges need repeated passes
        t = re.sub(
            r"(\d+\s*-\s*\d+|\d+\s*\+)\s*(?:days?)?\s*,\s*(?=\d+\s*(?:-|\+)|over\s+\d)",
            lambda m: m.group(0).replace(",", " ~"),
            t,
        )
    parts = re.split(r"[;\n]|,|\.(?=\s|$)", t)
    return [p.replace(" ~", ",").strip() for p in parts if p.strip()]


def parse_brief(text: str, profile: list[dict], recipe: dict) -> tuple[dict, list[str]]:
    """Apply a plain-English brief to a recipe. Returns the new recipe and notes on what was understood."""
    b = _Brief(profile=profile, recipe=_complete(recipe))
    for raw in _clauses(text or ""):
        b.raw, clause = raw, raw.lower()
        hit = False
        for handler in _HANDLERS:
            hit = handler(b, clause) or hit
        if not hit:
            hit = _h_role(b, clause)
        if not hit:
            words = [w for w in re.findall(r"[a-z0-9']+", clause) if w not in _FILLER]
            if words:
                b.note(f"Not understood: '{raw}'")
    return b.recipe, b.notes


# --------------------------------------------------------------------------- 4. running: preparation


@dataclass
class _Frame:
    """Filtered rows plus per-row computed amounts and aging."""

    d: pd.DataFrame
    amt: pd.Series
    buckets: list[dict] = field(default_factory=list)
    bmat: pd.DataFrame | None = None
    days: pd.Series | None = None
    row_bucket: pd.Series | None = None
    overdue: pd.Series | None = None
    severe: pd.Series | None = None
    weighted_days: float | None = None
    days_estimated: bool = False
    as_of: date | None = None
    quality: list[dict] = field(default_factory=list)


def _cols(recipe: dict, role: str, df: pd.DataFrame) -> list[str]:
    return [c for c in _with_role(recipe["columns"], role) if c in df.columns]


def _apply_filters(df: pd.DataFrame, filters: list[dict], quality: list[dict]) -> pd.DataFrame:
    for f in filters or []:
        col = f.get("column")
        if col not in df.columns:
            quality.append(
                {"status": "warn", "label": "Filter skipped", "detail": f"No column '{col}' in this file."}
            )
            continue
        before = len(df)
        df = df[_filter_mask(df[col], f.get("op", "=="), f.get("value"))]
        quality.append(
            {
                "status": "info",
                "label": "Filter",
                "detail": f"{_describe_filter(f)}: kept {len(df):,} of {before:,} rows.",
            }
        )
    return df


def _filter_mask(s: pd.Series, op: str, value: object) -> pd.Series:
    if op in (">", "<", ">=", "<="):
        x, v = _num(s), _to_float(value)
        if v is None:
            return pd.Series(True, index=s.index)
        return {">": x > v, "<": x < v, ">=": x >= v, "<=": x <= v}[op].fillna(False)
    txt = _key_text(s).str.lower()
    vals = value if isinstance(value, list) else [value]
    wanted = {_display(v).lower() if isinstance(v, float) else str(v).strip().lower() for v in vals}
    hit = txt.isin(wanted)
    return ~hit if op in ("!=", "not in") else hit


def _edge_buckets(edges: list[int], doc_basis: bool) -> list[dict]:
    """Bucket definitions from edges; days <= 0 is Current (for invoice-date aging the first band is 0-N)."""
    e = sorted({int(x) for x in edges if x is not None and int(x) >= 0} | {0})
    if len(e) == 1:
        e = list(DEFAULT_EDGES)
    out = [{"key": "current", "label": "Current", "lo": None, "hi": 0, "overdue": False}]
    for a, b in zip(e, e[1:], strict=False):
        out.append({"key": f"d{a + 1}_{b}", "label": f"{a + 1}-{b}", "lo": a + 1, "hi": b, "overdue": True})
    out.append({"key": f"d{e[-1] + 1}p", "label": f"{e[-1]}+", "lo": e[-1] + 1, "hi": None, "overdue": True})
    if doc_basis:  # age since invoice: the first band is within normal terms, not overdue
        first = out.pop(1)
        out[0] = {
            "key": f"d0_{first['hi']}",
            "label": f"0-{first['hi']}",
            "lo": None,
            "hi": first["hi"],
            "overdue": False,
        }
    return out


def _resolve_as_of(df: pd.DataFrame, recipe: dict, quality: list[dict]) -> date:
    for cand in (recipe.get("as_of"), df.attrs.get("as_of")):
        if cand:
            try:
                return pd.Timestamp(cand).date()
            except (ValueError, TypeError):
                continue
    for role in ("doc_date", "date"):
        for c in _cols(recipe, role, df):
            d = _dates(df[c]).dropna()
            if not d.empty:
                ao = d.max().date()
                quality.append(
                    {
                        "status": "info",
                        "label": "As-of date assumed",
                        "detail": f"No as-of date given; using the latest '{c}' ({ao.isoformat()}).",
                    }
                )
                return ao
    ao = date.today()
    quality.append(
        {
            "status": "info",
            "label": "As-of date assumed",
            "detail": f"No as-of date given; using today ({ao.isoformat()}).",
        }
    )
    return ao


def _measure(d: pd.DataFrame, recipe: dict, quality: list[dict]) -> pd.Series:
    m = recipe.get("measure")
    if m in d.columns:
        x = _num(d[m])
        bad = int((x.isna() & d[m].map(lambda v: not _blank(v))).sum())
        if bad:
            quality.append(
                {
                    "status": "warn",
                    "label": "Non-numeric amounts",
                    "detail": f"{bad} value(s) in '{m}' are not numbers and count as zero.",
                }
            )
        return x.fillna(0.0)
    buckets = _cols(recipe, "bucket", d)
    if buckets:
        return sum((_num(d[b]).fillna(0.0) for b in buckets), pd.Series(0.0, index=d.index))
    return pd.Series(1.0, index=d.index)


def _aging_from_columns(fr: _Frame, recipe: dict, cols: list[str]) -> None:
    """Pre-bucketed file: each bucket column is one bucket."""
    stored = {c: recipe["columns"][c].get("bucket_range") for c in cols}
    parsed = _bucket_ranges(cols)
    rng = {c: (stored[c] if stored[c] else parsed.get(c, [None, None])) for c in cols}
    order = sorted(cols, key=lambda c: -1 if rng[c][0] is None else rng[c][0])
    fr.buckets = [
        {
            "key": _slug(c),
            "label": recipe["columns"][c].get("label") or c,
            "lo": rng[c][0],
            "hi": rng[c][1],
            "overdue": rng[c][0] is not None and rng[c][0] >= 1,
            "column": c,
        }
        for c in order
    ]
    fr.bmat = pd.DataFrame(
        {b["key"]: _num(fr.d[b["column"]]).fillna(0.0) for b in fr.buckets}, index=fr.d.index
    )
    mids = np.array([_midpoint(b) for b in fr.buckets])
    nz = fr.bmat.abs().to_numpy() > 0.005
    worst = np.where(nz.any(axis=1), nz.shape[1] - 1 - np.argmax(nz[:, ::-1], axis=1), 0)
    fr.days = pd.Series([int(fr.buckets[i]["lo"] or 0) for i in worst], index=fr.d.index)
    fr.row_bucket = pd.Series([fr.buckets[i]["label"] for i in worst], index=fr.d.index)
    pos = fr.bmat.clip(lower=0)
    tot = float(pos.to_numpy().sum())
    fr.weighted_days = float((pos.to_numpy() * mids).sum() / tot) if tot > 0 else None
    fr.days_estimated = True


def _midpoint(b: dict) -> float:
    lo, hi = b["lo"], b["hi"]
    if lo is None:
        return 0.0
    return (lo + hi) / 2 if hi is not None else lo + 30.0


def _slug(s: str) -> str:
    t = _norm(s).replace("+", " plus").replace(">", "over ")
    return re.sub(r"[^a-z0-9]+", "_", t).strip("_") or "bucket"


def _row_days(fr: _Frame, recipe: dict, basis: str) -> pd.Series:
    """Days per row: past due (due date), age (invoice date) or a given days column."""
    d = fr.d
    if basis == "days":
        c = _cols(recipe, "days", d)[0]
        return _num(d[c])
    ts = pd.Timestamp(fr.as_of)
    if basis == "due_date":
        due = _dates(d[_cols(recipe, "due_date", d)[0]])
        missing = due.isna()
        docs = _cols(recipe, "doc_date", d)
        if missing.any() and docs:
            due = due.fillna(_dates(d[docs[0]]) + pd.Timedelta(days=30))
        if missing.any():
            fr.quality.append(
                {
                    "status": "warn",
                    "label": "Missing due dates",
                    "detail": f"{int(missing.sum())} row(s) had no due date"
                    + ("; assumed 30-day terms from the invoice date." if docs else "; shown as Current."),
                }
            )
        return (ts - due).dt.days.astype("float64")
    return (ts - _dates(d[_cols(recipe, "doc_date", d)[0]])).dt.days.astype("float64")


def _aging_from_days(fr: _Frame, recipe: dict, basis: str) -> None:
    days = _row_days(fr, recipe, basis).fillna(0.0)
    fr.buckets = _edge_buckets(recipe["aging"].get("buckets") or DEFAULT_EDGES, basis == "doc_date")
    his = [b["hi"] for b in fr.buckets[:-1]]
    idx = np.searchsorted(np.array(his, dtype="float64"), days.to_numpy(), side="left")
    mat = np.zeros((len(days), len(fr.buckets)))
    mat[np.arange(len(days)), idx] = fr.amt.to_numpy()
    fr.bmat = pd.DataFrame(mat, columns=[b["key"] for b in fr.buckets], index=fr.d.index)
    fr.days = days.round().astype(int)
    fr.row_bucket = pd.Series([fr.buckets[i]["label"] for i in idx], index=fr.d.index)
    pos = fr.amt > 0
    w = days.clip(lower=0) if basis != "doc_date" else days
    tot = float(fr.amt[pos].sum())
    fr.weighted_days = float((w[pos] * fr.amt[pos]).sum() / tot) if tot > 0 else None


def _prepare(df: pd.DataFrame, recipe: dict, as_of: date | None = None) -> _Frame:
    """Filter rows and compute the measure and aging for every row."""
    quality: list[dict] = []
    d = _apply_filters(df, recipe.get("filters"), quality)
    fr = _Frame(d=d, amt=_measure(d, recipe, quality), quality=quality)
    fr.as_of = as_of or _resolve_as_of(df, recipe, quality)
    ag = recipe["aging"]
    basis = ag.get("basis")
    if ag.get("enabled"):
        if basis == "buckets" and _cols(recipe, "bucket", d):
            _aging_from_columns(fr, recipe, _cols(recipe, "bucket", d))
        elif basis in ("due_date", "doc_date", "days") and _cols(recipe, basis, d):
            _aging_from_days(fr, recipe, basis)
        else:
            quality.append(
                {
                    "status": "warn",
                    "label": "Aging off",
                    "detail": f"No column with the role needed for aging by '{basis}'.",
                }
            )
    if fr.bmat is not None:
        thr = int(recipe["thresholds"]["overdue_days"])
        od_keys = [b["key"] for b in fr.buckets if b["overdue"]]
        fr.overdue = fr.bmat[od_keys].sum(axis=1) if od_keys else pd.Series(0.0, index=d.index)
        if basis == "buckets":
            sev = [b["key"] for b in fr.buckets if b["lo"] is not None and b["lo"] >= thr]
            fr.severe = fr.bmat[sev].sum(axis=1) if sev else pd.Series(0.0, index=d.index)
        else:
            fr.severe = fr.amt.where(fr.days > thr, 0.0)
    return fr


# --------------------------------------------------------------------------- 4. running: aggregation


def _group(fr: _Frame, dim: str, recipe: dict) -> pd.DataFrame:
    """Per-key sums: amt, count, overdue, severe, max_days, limit and one column per bucket."""
    g = pd.DataFrame({"key": _key_text(fr.d[dim]), "amt": fr.amt, "count": 1}, index=fr.d.index)
    agg = {"amt": "sum", "count": "sum"}
    if fr.bmat is not None:
        for b in fr.buckets:
            g["b_" + b["key"]] = fr.bmat[b["key"]]
            agg["b_" + b["key"]] = "sum"
        g["overdue"], g["severe"], g["max_days"] = fr.overdue, fr.severe, fr.days.where(fr.amt.abs() > 0.005)
        agg.update(overdue="sum", severe="sum", max_days="max")
    limits = _cols(recipe, "limit", fr.d)
    if limits and dim in (_cols(recipe, "entity", fr.d) + recipe["dimensions"][:1]):
        g["limit"] = _num(fr.d[limits[0]])
        agg["limit"] = "max"
    out = g.groupby("key", sort=False).agg(agg)
    return out.sort_values("amt", ascending=False, kind="stable")


def _summary(fr: _Frame, recipe: dict) -> dict:
    """Headline numbers for one file (used for both current and prior)."""
    total = float(fr.amt.sum())
    s = {
        "total": total,
        "count": int(len(fr.d)),
        "entities": None,
        "overdue": None,
        "overdue_pct": None,
        "severe": None,
        "severe_pct": None,
        "weighted_days": fr.weighted_days,
        "over_limit": None,
        "top1_share": None,
        "credit_balances": float(fr.amt[fr.amt < 0].sum()),
    }
    if fr.overdue is not None:
        s["overdue"], s["severe"] = float(fr.overdue.sum()), float(fr.severe.sum())
        s["overdue_pct"] = s["overdue"] / total if total else None
        s["severe_pct"] = s["severe"] / total if total else None
    dims = [x for x in recipe["dimensions"] if x in fr.d.columns]
    if dims:
        g = _group(fr, dims[0], recipe)
        s["entities"] = int(len(g))
        pos = float(g["amt"].clip(lower=0).sum())
        s["top1_share"] = float(g["amt"].iloc[0]) / pos if pos and len(g) else None
        if "limit" in g:
            s["over_limit"] = int(_over_limit(g, recipe).sum())
    return s


def _over_limit(g: pd.DataFrame, recipe: dict) -> pd.Series:
    lim = g["limit"]
    return (lim > 0) & (g["amt"] > lim * float(recipe["thresholds"]["limit_utilisation"]) + 0.005)


def _breakdown(fr: _Frame, dim: str, recipe: dict, prior: _Frame | None) -> dict:
    g = _group(fr, dim, recipe)
    pg = _group(prior, dim, recipe) if prior is not None and dim in prior.d.columns else None
    total = float(g["amt"].sum())
    thr = recipe["thresholds"]
    rows = []
    for key, r in g.head(recipe["top_n"]).iterrows():
        rows.append(_breakdown_row(key, r, total, pg, fr, thr, recipe))
    rest = g.iloc[recipe["top_n"] :]
    other = {"amount": _r(rest["amt"].sum()), "count": int(rest["count"].sum())} if len(rest) else None
    label = recipe["columns"].get(dim, {}).get("label") or dim
    return {"dimension": dim, "label": label, "rows": rows, "other": other}


def _breakdown_row(
    key: str, r: pd.Series, total: float, pg: pd.DataFrame | None, fr: _Frame, thr: dict, recipe: dict
) -> dict:
    amt = float(r["amt"])
    prior = float(pg["amt"].get(key, 0.0)) if pg is not None else None
    limit = float(r["limit"]) if "limit" in r and not pd.isna(r["limit"]) else None
    util = amt / limit if limit else None
    flags = []
    severe = float(r["severe"]) if "severe" in r else 0.0
    if severe > 0.005:
        was = float(pg["severe"].get(key, 0.0)) if pg is not None and "severe" in pg else None
        flags.append(
            f"newly over {thr['overdue_days']} days"
            if was is not None and was <= 0.005
            else f"over {thr['overdue_days']} days"
        )
    if util is not None and util > float(thr["limit_utilisation"]) + 1e-9:
        flags.append("over credit limit")
    if amt < -0.005:
        flags.append("credit balance")
    if pg is not None and key not in pg.index:
        flags.append("new")
    if total > 0 and amt / total > float(thr["concentration_pct"]):
        flags.append("concentration")
    return {
        "key": key,
        "amount": _r(amt),
        "count": int(r["count"]),
        "share": _r(amt / total, 4) if total else None,
        "buckets": {b["key"]: _r(r["b_" + b["key"]]) for b in fr.buckets} if fr.bmat is not None else None,
        "overdue": _r(r["overdue"]) if "overdue" in r else None,
        "max_days": int(r["max_days"]) if "max_days" in r and not pd.isna(r["max_days"]) else None,
        "prior": _r(prior),
        "delta": _r(amt - prior) if prior is not None else None,
        "limit": _r(limit),
        "utilisation": _r(util, 4),
        "flags": flags,
    }


def _comparison(fr: _Frame, prior: _Frame, recipe: dict, label: str | None) -> dict | None:
    key = recipe["compare"].get("key") or (recipe["dimensions"][0] if recipe["dimensions"] else None)
    if key is None or key not in fr.d.columns or key not in prior.d.columns:
        return None
    cur = _group(fr, key, recipe)["amt"]
    pri = _group(prior, key, recipe)["amt"]
    live_c, live_p = cur[cur.abs() > 0.005], pri[pri.abs() > 0.005]
    new = [k for k in live_c.index if k not in live_p.index]
    gone = [k for k in live_p.sort_values(ascending=False).index if k not in live_c.index]
    keys = list(dict.fromkeys(list(cur.index) + list(pri.index)))
    movers = []
    for k in keys:
        c, p = float(cur.get(k, 0.0)), float(pri.get(k, 0.0))
        if abs(c - p) > 0.005:
            movers.append(
                {
                    "key": k,
                    "prior": _r(p),
                    "current": _r(c),
                    "delta": _r(c - p),
                    "delta_pct": _r((c - p) / abs(p), 4) if abs(p) > 0.005 else None,
                }
            )
    movers.sort(key=lambda m: -abs(m["delta"]))
    return {
        "label": label or "Previous file",
        "key": key,
        "new": new,
        "gone": gone,
        "movers": movers[: max(recipe["top_n"], 10)],
        "total_prior": _r(prior.amt.sum()),
        "total_current": _r(fr.amt.sum()),
    }


# --------------------------------------------------------------------------- 4. running: outputs


def _kpis(cur: dict, pri: dict | None, recipe: dict, labels: dict) -> list[dict]:
    thr = recipe["thresholds"]["overdue_days"]
    spec = [("total", labels["measure"], "money", 0), ("count", labels["rows"], "count", 0)]
    if cur["entities"] is not None:
        spec.append(("entities", labels["entities"], "count", 0))
    if cur["overdue"] is not None:
        spec += [
            ("overdue", "Past due", "money", -1),
            ("overdue_pct", "Past due %", "pct", -1),
            ("severe", f"Over {thr} days", "money", -1),
            ("severe_pct", f"Over {thr} days %", "pct", -1),
        ]
    if cur["weighted_days"] is not None:
        spec.append(("weighted_days", "Weighted avg days", "days", -1))
    if cur["over_limit"] is not None:
        spec.append(("over_limit", "Over credit limit", "count", -1))
    if cur["top1_share"] is not None:
        spec.append(("top1_share", f"Largest {labels['entity'].lower()} share", "pct", -1))
    out = []
    for key, label, fmt, pol in spec:
        v = cur[key]
        p = pri.get(key) if pri else None
        delta = v - p if v is not None and p is not None else None
        dp = delta / abs(p) if delta is not None and p else None
        nd = 4 if fmt == "pct" else 2

        def rnd(x: float | None, nd: int = nd, fmt: str = fmt) -> float | int | None:
            return (int(round(x)) if x is not None else None) if fmt == "count" else _r(x, nd)

        out.append(
            {
                "key": key,
                "label": label,
                "value": rnd(v),
                "format": fmt,
                "prior": rnd(p),
                "delta": rnd(delta),
                "delta_pct": _r(dp, 4),
                "polarity": pol,
            }
        )
    return out


def _aging_block(fr: _Frame, cur: dict) -> dict | None:
    if fr.bmat is None:
        return None
    total = float(fr.amt.sum())
    rows = []
    for b in fr.buckets:
        col = fr.bmat[b["key"]]
        amt = float(col.sum())
        rows.append(
            {
                "key": b["key"],
                "label": b["label"],
                "amount": _r(amt),
                "count": int((col.abs() > 0.005).sum()),
                "share": _r(amt / total, 4) if total else None,
                "lo": b["lo"],
                "hi": b["hi"],
            }
        )
    return {
        "buckets": rows,
        "overdue": _r(cur["overdue"]),
        "overdue_pct": _r(cur["overdue_pct"], 4),
        "severe": _r(cur["severe"]),
        "severe_pct": _r(cur["severe_pct"], 4),
        "weighted_days": _r(cur["weighted_days"], 1),
        "weighted_days_estimated": fr.days_estimated,
        "as_of": fr.as_of,
    }


def _charts(fr: _Frame, result: dict, recipe: dict, labels: dict) -> list[dict]:
    charts = []
    ml = labels["measure"]
    if result["aging"]:
        bk = result["aging"]["buckets"]
        charts.append(
            {
                "id": "aging",
                "type": "bar",
                "title": "Aging",
                "labels": [b["label"] for b in bk],
                "series": [{"label": ml, "values": [b["amount"] for b in bk]}],
                "format": "money",
                "diverging": False,
            }
        )
    bds = result["breakdowns"]
    if bds:
        first = bds[0]
        keys = [r["key"] for r in first["rows"]]
        charts.append(
            {
                "id": "top",
                "type": "bar",
                "horizontal": True,
                "title": f"Top {len(keys)} by {first['label']}",
                "labels": keys,
                "series": [{"label": ml, "values": [r["amount"] for r in first["rows"]]}],
                "format": "money",
                "diverging": False,
            }
        )
        if result["aging"]:
            charts.append(
                {
                    "id": "top_aging",
                    "type": "stacked",
                    "horizontal": True,
                    "title": f"Aging of top {first['label']}",
                    "labels": keys,
                    "series": [
                        {"label": b["label"], "values": [r["buckets"][b["key"]] for r in first["rows"]]}
                        for b in result["aging"]["buckets"]
                    ],
                    "format": "money",
                    "diverging": False,
                }
            )
    cmp_ = result["comparison"]
    if cmp_ and cmp_["movers"]:
        mv = cmp_["movers"]
        charts.append(
            {
                "id": "movers",
                "type": "bar",
                "horizontal": True,
                "title": f"Biggest changes vs {cmp_['label']}",
                "labels": [m["key"] for m in mv],
                "series": [{"label": "Change", "values": [m["delta"] for m in mv]}],
                "format": "money",
                "diverging": True,
            }
        )
    if len(bds) > 1:
        second = bds[1]
        charts.append(
            {
                "id": f"by_{_slug(second['dimension'])}",
                "type": "bar",
                "title": f"By {second['label']}",
                "labels": [r["key"] for r in second["rows"]],
                "series": [{"label": ml, "values": [r["amount"] for r in second["rows"]]}],
                "format": "money",
                "diverging": False,
            }
        )
    if trend := _trend(fr, recipe):
        charts.append(trend)
    return charts


def _trend(fr: _Frame, recipe: dict) -> dict | None:
    """Monthly line chart from the first generic date column (or the invoice date when not aging by it)."""
    cols = _cols(recipe, "date", fr.d) or ([] if fr.bmat is not None else _cols(recipe, "doc_date", fr.d))
    if not cols:
        return None
    dt = _dates(fr.d[cols[0]])
    ok = dt.notna()
    if not ok.any():
        return None
    months = dt[ok].dt.strftime("%Y-%m")
    by = fr.amt[ok].groupby(months).sum().sort_index()
    if len(by) < 2:
        return None
    return {
        "id": "trend",
        "type": "line",
        "title": f"By month ({cols[0]})",
        "labels": list(by.index),
        "series": [{"label": "Amount", "values": [_r(v) for v in by.to_numpy()]}],
        "format": "money",
        "diverging": False,
    }


def _quality(fr: _Frame, df: pd.DataFrame, recipe: dict) -> list[dict]:
    q = list(fr.quality)
    d = fr.d
    dims = [x for x in recipe["dimensions"] if x in d.columns]
    if dims:
        blanks = int(d[dims[0]].map(_blank).sum())
        q.append(
            {
                "status": "warn" if blanks else "pass",
                "label": f"Blank {dims[0]}",
                "detail": f"{blanks} row(s) have no {dims[0]}." if blanks else f"Every row has a {dims[0]}.",
            }
        )
    q += _tie_checks(fr, df, recipe)
    neg = fr.amt < -0.005
    if neg.any():
        q.append(
            {
                "status": "info",
                "label": "Credit balances",
                "detail": f"{int(neg.sum())} row(s) are negative, "
                f"totalling {money(float(fr.amt[neg].sum()))}.",
            }
        )
    q.append(_dupe_check(d, recipe))
    q += _date_checks(fr, recipe)
    return q


def _tie_checks(fr: _Frame, df: pd.DataFrame, recipe: dict) -> list[dict]:
    out = []
    d = fr.d
    buckets = _cols(recipe, "bucket", d)
    totals = _cols(recipe, "total", d) or ([recipe["measure"]] if recipe.get("measure") in d.columns else [])
    if len(buckets) >= 2 and totals and totals[0] not in buckets:
        bsum = sum(_num(d[b]).fillna(0.0) for b in buckets)
        diff = (_num(d[totals[0]]).fillna(0.0) - bsum).abs() > 1.0
        n = int(diff.sum())
        out.append(
            {
                "status": "fail" if n else "pass",
                "label": "Buckets add up to total",
                "detail": f"{n} row(s) where the buckets do not add up to '{totals[0]}'."
                if n
                else f"Bucket columns add up to '{totals[0]}' on every row.",
            }
        )
    footer = df.attrs.get("footer_totals") or {}
    m = recipe.get("measure")
    col = m if m in footer else next((t for t in totals if t in footer), None)
    if col and not recipe.get("filters"):
        ours, theirs = float(_num(d[col]).fillna(0).sum()), float(footer[col])
        ok = abs(ours - theirs) <= max(1.0, abs(theirs) * 1e-6)
        out.append(
            {
                "status": "pass" if ok else "fail",
                "label": "Ties to the file's total row",
                "detail": f"Rows add up to {money(ours, precise=True)}"
                + (
                    " which matches the TOTAL row."
                    if ok
                    else f" but the TOTAL row says {money(theirs, precise=True)}."
                ),
            }
        )
    return out


def _dupe_check(d: pd.DataFrame, recipe: dict) -> dict:
    ids = _cols(recipe, "doc_id", d)
    if ids:
        k = _key_text(d[ids[0]])
        n = int(k[k != "(blank)"].duplicated(keep=False).sum())
        what = f"'{ids[0]}'"
    elif recipe["aging"].get("basis") == "buckets" and _cols(recipe, "entity", d):
        n = int(_key_text(d[_cols(recipe, "entity", d)[0]]).duplicated(keep=False).sum())
        what = "customer"
    else:
        n = int(d.astype(str).duplicated(keep=False).sum())
        what = "row"
    return {
        "status": "warn" if n else "pass",
        "label": "Duplicates",
        "detail": f"{n} rows share the same {what}." if n else f"No duplicate {what}s.",
    }


def _date_checks(fr: _Frame, recipe: dict) -> list[dict]:
    out = []
    d = fr.d
    docs, dues = _cols(recipe, "doc_date", d), _cols(recipe, "due_date", d)
    if docs and fr.as_of:
        dd = _dates(d[docs[0]])
        fut = int((dd > pd.Timestamp(fr.as_of)).sum())
        out.append(
            {
                "status": "warn" if fut else "pass",
                "label": "Future-dated documents",
                "detail": f"{fut} document(s) are dated after {fr.as_of.isoformat()}."
                if fut
                else f"No documents dated after {fr.as_of.isoformat()}.",
            }
        )
        if dues:
            bad = int((_dates(d[dues[0]]) < dd).sum())
            if bad:
                out.append(
                    {
                        "status": "warn",
                        "label": "Due before invoice date",
                        "detail": f"{bad} row(s) are due before they were issued.",
                    }
                )
    return out


def _labels(recipe: dict, d: pd.DataFrame) -> dict:
    cols = recipe["columns"]
    m = recipe.get("measure")
    if m in d.columns:
        measure = cols.get(m, {}).get("label") or m
    elif _cols(recipe, "bucket", d):
        measure = "Total"
    else:
        measure = "Count"
    dims = [x for x in recipe["dimensions"] if x in d.columns]
    ent = (cols.get(dims[0], {}).get("label") or dims[0]) if dims else "Item"
    return {
        "measure": measure,
        "entity": ent,
        "entities": ent if ent.endswith("s") else ent + "s",
        "rows": "Documents" if _cols(recipe, "doc_id", d) else "Rows",
    }


def _insights(
    cur: dict, pri: dict | None, fr: _Frame, prior: _Frame | None, result: dict, recipe: dict, labels: dict
) -> list[dict]:
    out: list[dict] = []

    def add(tone: str, text: str, topic: str) -> None:
        out.append({"tone": tone, "text": text, "topic": topic})

    ents = f" across {cur['entities']:,} {labels['entities'].lower()}" if cur["entities"] else ""
    add("neutral", f"{labels['measure']} is {money(cur['total'])}{ents} ({cur['count']:,} rows).", "total")
    _insight_aging(add, cur, pri, recipe, result)
    _insight_concentration(add, result, recipe, labels)
    _insight_worst(add, result, recipe)
    _insight_limits(add, result, labels)
    _insight_change(add, cur, pri, result)
    if cur["weighted_days"] is not None:
        est = " (estimated from bucket midpoints)" if fr.days_estimated else ""
        add(
            "bad" if cur["weighted_days"] > 45 else "neutral",
            f"The balance-weighted average is {cur['weighted_days']:.0f} days past due{est}.",
            "days",
        )
    if cur["credit_balances"] < -0.005:
        n = int((fr.amt < -0.005).sum())
        add(
            "neutral",
            f"{n} credit balance(s) total {money(cur['credit_balances'])}; check for unapplied cash.",
            "credit_balance",
        )
    if trend := next((c for c in result["charts"] if c["id"] == "trend"), None):
        vals, lab = trend["series"][0]["values"], trend["labels"]
        ch = (vals[-1] - vals[-2]) / abs(vals[-2]) if vals[-2] else None
        add(
            "neutral",
            f"Latest month {lab[-1]} was {money(vals[-1])}"
            + (f", {pct(ch)} on {lab[-2]}." if ch is not None else "."),
            "trend",
        )
    issues = [q for q in result["quality"] if q["status"] in ("warn", "fail")]
    if issues:
        add(
            "bad",
            f"Data checks: {len(issues)} issue(s) - " + "; ".join(q["label"].lower() for q in issues) + ".",
            "quality",
        )
    return out


def _insight_aging(add, cur: dict, pri: dict | None, recipe: dict, result: dict) -> None:
    if cur["overdue"] is None:
        return
    thr = recipe["thresholds"]["overdue_days"]
    tone = "bad" if (cur["severe_pct"] or 0) > 0.1 else "neutral"
    add(
        tone,
        f"{money(cur['overdue'])} ({pct(cur['overdue_pct'], signed=False)}) is past due and "
        f"{money(cur['severe'])} ({pct(cur['severe_pct'], signed=False)}) is over {thr} days.",
        "aging",
    )
    if pri and pri.get("severe_pct") is not None and cur["severe_pct"] is not None:
        d = cur["severe_pct"] - pri["severe_pct"]
        if abs(d) >= 0.001:
            add(
                "bad" if d > 0 else "good",
                f"The over-{thr} share {'rose' if d > 0 else 'fell'} from "
                f"{pct(pri['severe_pct'], signed=False)} to {pct(cur['severe_pct'], signed=False)}.",
                "deterioration",
            )
    newly = [e for e in result["exceptions"] if e["reason"].startswith("Slipped")]
    if newly:
        add(
            "bad",
            f"Slipped past {thr} days this month: "
            + ", ".join(f"{e['key']} ({money(e['amount'])})" for e in newly[:5])
            + ".",
            "deterioration",
        )


def _insight_concentration(add, result: dict, recipe: dict, labels: dict) -> None:
    if not result["breakdowns"]:
        return
    rows = result["breakdowns"][0]["rows"]
    total = sum(r["amount"] for r in rows) + (result["breakdowns"][0]["other"] or {}).get("amount", 0)
    if not rows or total <= 0:
        return
    top1, top5 = rows[0], sum(r["amount"] for r in rows[:5]) / total
    share = top1["amount"] / total
    lim = float(recipe["thresholds"]["concentration_pct"])
    if share > lim:
        add(
            "bad",
            f"{top1['key']} alone is {pct(share, signed=False)} of the total ({money(top1['amount'])}), "
            f"above the {lim:.0%} concentration threshold; the top 5 are {pct(top5, signed=False)}.",
            "concentration",
        )
    else:
        add(
            "neutral",
            f"The largest {labels['entity'].lower()} is {top1['key']} at {pct(share, signed=False)}; "
            f"the top 5 make up {pct(top5, signed=False)}.",
            "concentration",
        )


def _insight_worst(add, result: dict, recipe: dict) -> None:
    """Worst-aged names, from the exceptions (which cover every name, not only the top N)."""
    thr = recipe["thresholds"]["overdue_days"]
    aged = [
        e for e in result["exceptions"] if e["reason"].startswith(("Slipped", "Over")) and "limit" not in e
    ]
    worst = sorted(aged, key=lambda e: -e["amount"])[:3]
    if worst:
        add(
            "bad",
            f"Most over {thr} days: " + ", ".join(f"{e['key']} ({money(e['amount'])})" for e in worst) + ".",
            "worst",
        )


def _insight_limits(add, result: dict, labels: dict) -> None:
    over = [e for e in result["exceptions"] if e["reason"] == "Over credit limit"]
    if over:
        add(
            "bad",
            f"{len(over)} {labels['entity'].lower()}(s) over credit limit: "
            + ", ".join(
                f"{e['key']} ({money(e['amount'])} vs {money(e['limit'])}, "
                f"{pct(e['utilisation'], signed=False)})"
                for e in over[:5]
            )
            + ".",
            "credit_limit",
        )


def _insight_change(add, cur: dict, pri: dict | None, result: dict) -> None:
    cmp_ = result["comparison"]
    if pri is None:
        return
    d = cur["total"] - pri["total"]
    lbl = cmp_["label"] if cmp_ else "the previous file"
    ch = d / abs(pri["total"]) if pri["total"] else None
    add(
        "neutral",
        f"Total {'up' if d >= 0 else 'down'} {money(abs(d))}"
        + (f" ({pct(ch)})" if ch is not None else "")
        + f" vs {lbl}.",
        "change",
    )
    if not cmp_:
        return
    ups = [m for m in cmp_["movers"] if m["delta"] > 0][:3]
    downs = [m for m in cmp_["movers"] if m["delta"] < 0][:3]
    if ups:
        add(
            "bad",
            "Largest increases: " + ", ".join(f"{m['key']} (+{money(m['delta'])})" for m in ups) + ".",
            "change",
        )
    if downs:
        add(
            "good",
            "Largest decreases: " + ", ".join(f"{m['key']} ({money(m['delta'])})" for m in downs) + ".",
            "change",
        )
    if cmp_["new"]:
        cur_amt = {m["key"]: m["current"] for m in cmp_["movers"]}
        add(
            "neutral",
            "New this month: "
            + ", ".join(f"{k} ({money(cur_amt[k])})" if k in cur_amt else k for k in cmp_["new"][:5])
            + ".",
            "new_gone",
        )
    if cmp_["gone"]:
        was = {m["key"]: m["prior"] for m in cmp_["movers"]}
        add(
            "good",
            "No longer outstanding: "
            + ", ".join(f"{k} (was {money(was[k])})" if k in was else k for k in cmp_["gone"][:5])
            + ".",
            "new_gone",
        )


def _exceptions(fr: _Frame, prior: _Frame | None, recipe: dict) -> list[dict]:
    d = fr.d
    dims = [x for x in recipe["dimensions"] if x in d.columns] or _cols(recipe, "doc_id", d)
    if not dims:
        return []
    g = _group(fr, dims[0], recipe)
    pg = _group(prior, dims[0], recipe) if prior is not None and dims[0] in prior.d.columns else None
    thr = recipe["thresholds"]
    total = float(g["amt"].clip(lower=0).sum())
    out: list[dict] = []
    for key, r in g.iterrows():
        amt = float(r["amt"])
        if "severe" in r and float(r["severe"]) > 0.005:
            was = float(pg["severe"].get(key, 0.0)) if pg is not None and "severe" in pg else None
            newly = was is not None and was <= 0.005
            out.append(
                {
                    "key": key,
                    "reason": f"Slipped into {thr['overdue_days']}+ days"
                    if newly
                    else f"Over {thr['overdue_days']} days",
                    "amount": _r(float(r["severe"])),
                    "detail": f"{money(float(r['severe']))} of {money(amt)} is more than "
                    f"{thr['overdue_days']} days past due" + (" (none last month)." if newly else "."),
                }
            )
        if (
            "limit" in r
            and not pd.isna(r["limit"])
            and r["limit"] > 0
            and amt > float(r["limit"]) * float(thr["limit_utilisation"]) + 0.005
        ):
            out.append(
                {
                    "key": key,
                    "reason": "Over credit limit",
                    "amount": _r(amt),
                    "limit": _r(float(r["limit"])),
                    "utilisation": _r(amt / float(r["limit"]), 4),
                    "detail": f"Balance {money(amt)} vs limit {money(float(r['limit']))} "
                    f"({pct(amt / float(r['limit']), signed=False)}).",
                }
            )
        if amt < -0.005:
            out.append(
                {
                    "key": key,
                    "reason": "Credit balance",
                    "amount": _r(amt),
                    "detail": f"Negative balance of {money(amt)}; check for unapplied cash or credit notes.",
                }
            )
        if total > 0 and amt / total > float(thr["concentration_pct"]):
            out.append(
                {
                    "key": key,
                    "reason": "Concentration",
                    "amount": _r(amt),
                    "detail": f"{pct(amt / total, signed=False)} of the total.",
                }
            )
    order = {"Slipped": 0, "Over credit": 1, "Over": 2, "Credit": 3, "Concentration": 4}
    out.sort(
        key=lambda e: (next((v for k, v in order.items() if e["reason"].startswith(k)), 9), -abs(e["amount"]))
    )
    return out[:200]


def _column_format(recipe: dict, d: pd.DataFrame, col: str) -> str:
    role = recipe["columns"].get(col, {}).get("role")
    if role in ("amount", "total", "bucket", "limit"):
        return "money"
    if role in ("date", "due_date", "doc_date"):
        return "date"
    if role == "days":
        return "days"
    t = infer_type(col, [v for v in d[col].head(SAMPLE_SIZE).tolist() if not _blank(v)])
    return {"money": "money", "number": "number", "percent": "pct", "date": "date"}.get(t, "text")


def _table(fr: _Frame, recipe: dict) -> dict:
    d = fr.d
    cols = [c for c in d.columns if recipe["columns"].get(c, {}).get("role") != "ignore"]
    order = fr.amt.sort_values(ascending=False, kind="stable").index[:TABLE_MAX]
    data, meta = {}, []
    for c in cols:
        f = _column_format(recipe, d, c)
        s = d.loc[order, c]
        if f in ("money", "number", "pct", "days"):
            data[c] = [_r(v, 4) for v in _num(s).tolist()]
        elif f == "date":
            data[c] = [_iso(v) for v in _dates(s).tolist()]
        else:
            data[c] = ["" if _blank(v) else _display(v) for v in s.tolist()]
        meta.append({"name": c, "label": recipe["columns"].get(c, {}).get("label") or c, "format": f})
    if fr.bmat is not None:
        data["Days"] = [int(v) for v in fr.days.loc[order].tolist()]
        data["Bucket"] = fr.row_bucket.loc[order].tolist()
        meta += [
            {
                "name": "Days",
                "label": "Oldest bucket (days)" if fr.days_estimated else "Days",
                "format": "days",
            },
            {"name": "Bucket", "label": "Bucket", "format": "text"},
        ]
    rows = [[data[m["name"]][i] for m in meta] for i in range(len(order))]
    return {"columns": meta, "rows": rows, "total_rows": int(len(d)), "truncated": len(d) > TABLE_MAX}


def _headline(cur: dict, pri: dict | None, recipe: dict, labels: dict, prior_label: str | None) -> str:
    title, thr = recipe["title"], recipe["thresholds"]["overdue_days"]
    ents = f" across {cur['entities']:,} {labels['entities'].lower()}" if cur["entities"] else ""
    text = f"{title}: {money(cur['total'])}{ents}"
    if pri and pri["total"]:
        ch = (cur["total"] - pri["total"]) / abs(pri["total"])
        text += f" ({pct(ch)} vs {prior_label or 'previous'})"
    if cur["overdue_pct"] is not None:
        text += (
            f"; {pct(cur['overdue_pct'], signed=False)} past due, "
            f"{pct(cur['severe_pct'], signed=False)} over {thr} days"
        )
    return text + "."


def _prior_frame(
    prior_df: pd.DataFrame | None, recipe: dict, as_of: date
) -> tuple[_Frame | None, list[dict]]:
    if prior_df is None or not recipe["compare"].get("enabled"):
        return None, []
    needed = [recipe["measure"]] if recipe.get("measure") else _with_role(recipe["columns"], "bucket")
    missing = [c for c in needed if c not in prior_df.columns]
    if missing:
        return None, [
            {
                "status": "warn",
                "label": "Comparison skipped",
                "detail": f"The previous file has no column {', '.join(repr(m) for m in missing)}.",
            }
        ]
    pa = prior_df.attrs.get("as_of")
    if pa:
        p_as_of = pd.Timestamp(pa).date()
    else:
        first = as_of.replace(day=1) - pd.Timedelta(days=1)
        p_as_of = first if isinstance(first, date) else first.date()
    return _prepare(prior_df, recipe, as_of=p_as_of), []


def filter_options(df: pd.DataFrame, recipe: dict, limit: int = 60) -> list[dict]:
    """Distinct values for each grouping dimension, so the UI can offer an interactive filter.

    Values are returned most-common first, capped at ``limit`` per dimension. ``(blank)`` stands
    for empty cells and matches the same label the grouping and filtering use.
    """
    recipe = _complete(recipe)
    cols = recipe["columns"]
    out = []
    for dim in [x for x in recipe["dimensions"] if x in df.columns]:
        vc = _key_text(df[dim]).value_counts()
        values = [{"value": str(k), "count": int(v)} for k, v in vc.head(limit).items()]
        out.append(
            {
                "column": dim,
                "label": cols.get(dim, {}).get("label") or dim,
                "values": values,
                "total": int(len(vc)),
                "truncated": int(len(vc)) > limit,
            }
        )
    return out


def run(
    df: pd.DataFrame, recipe: dict, prior_df: pd.DataFrame | None = None, prior_label: str | None = None
) -> dict:
    """Build the full report for a file (and optionally the previous file). See the contract, section 4."""
    recipe = _complete(recipe)
    recipe["dimensions"] = [x for x in recipe["dimensions"] if x in df.columns]
    fr = _prepare(df, recipe)
    recipe["as_of"] = fr.as_of.isoformat()
    prior, pq = _prior_frame(prior_df, recipe, fr.as_of)
    labels = _labels(recipe, fr.d)
    cur = _summary(fr, recipe)
    pri = _summary(prior, recipe) if prior is not None else None
    result: dict = {
        "title": recipe["title"],
        "as_of": recipe["as_of"],
        "rows": int(len(fr.d)),
        "measure_label": labels["measure"],
    }
    result["kpis"] = _kpis(cur, pri, recipe, labels)
    result["aging"] = _aging_block(fr, cur)
    result["breakdowns"] = [_breakdown(fr, dim, recipe, prior) for dim in recipe["dimensions"]]
    result["comparison"] = _comparison(fr, prior, recipe, prior_label) if prior is not None else None
    result["charts"] = _charts(fr, result, recipe, labels)
    result["quality"] = _quality(fr, df, recipe) + pq
    result["exceptions"] = _exceptions(fr, prior, recipe)
    result["insights"] = _insights(cur, pri, fr, prior, result, recipe, labels)
    result["table"] = _table(fr, recipe)
    headline = _headline(cur, pri, recipe, labels, prior_label)
    md = f"**{headline}**\n\n" + "\n".join(f"- {x['text']}" for x in result["insights"])
    result["narrative"] = {"headline": headline, "bullets": result["insights"], "markdown": md}
    result["recipe"] = recipe
    return _safe(result)


# --------------------------------------------------------------------------- 5. Excel output

MONEY_FMT = "#,##0;(#,##0)"
PCT_FMT = "0.0%"
DAYS_FMT = "#,##0"
_FMT = {"money": MONEY_FMT, "pct": PCT_FMT, "days": DAYS_FMT, "count": DAYS_FMT, "number": "#,##0.##"}


def _xl_header(ws, row: int, values: list[str]) -> None:
    from openpyxl.styles import Alignment, Border, Font

    from .export import HEAD_FILL, INK, THIN

    for j, v in enumerate(values, start=1):
        c = ws.cell(row=row, column=j, value=v)
        c.font = Font(bold=True, color=INK)
        c.fill = HEAD_FILL
        c.border = Border(bottom=THIN)
        c.alignment = Alignment(horizontal="left" if j == 1 else "right", vertical="center")


def _xl_title(ws, company: str, result: dict, subtitle: str) -> int:
    from openpyxl.styles import Font

    from .export import INK, MUTED

    ws["A1"] = company or result["title"]
    ws["A1"].font = Font(bold=True, size=14, color=INK)
    ws["A2"] = f"{subtitle} · {result['title']}" + (
        f" · as of {result['as_of']}" if result.get("as_of") else ""
    )
    ws["A2"].font = Font(size=11, color=MUTED)
    return 4


def _xl_rows(ws, start: int, rows: list[list], formats: list[str | None]) -> int:
    r = start
    for row in rows:
        r += 1
        for j, v in enumerate(row, start=1):
            c = ws.cell(row=r, column=j, value=v)
            f = formats[j - 1] if j - 1 < len(formats) else None
            if f and isinstance(v, (int, float)):
                c.number_format = _FMT.get(f, f)
    return r


def _xl_autofit(ws) -> None:
    from openpyxl.utils import get_column_letter

    widths: dict[int, int] = {}
    for row in ws.iter_rows(min_row=4):
        for c in row:
            if c.value is not None:
                n = len(f"{c.value:,.0f}") + 2 if isinstance(c.value, (int, float)) else len(str(c.value))
                widths[c.column] = max(widths.get(c.column, 8), min(60, n + 2))
    for j, w in widths.items():
        ws.column_dimensions[get_column_letter(j)].width = w


def _sheet_name(name: str, used: set[str]) -> str:
    base = re.sub(r"[\[\]:*?/\\]", " ", name).strip()[:31] or "Sheet"
    out, i = base, 2
    while out.lower() in used:
        out = f"{base[:28]} {i}"
        i += 1
    used.add(out.lower())
    return out


def _xl_summary(wb, result: dict, company: str) -> None:
    from openpyxl.styles import Alignment, Font

    ws = wb.active
    ws.title = "Summary"
    r = _xl_title(ws, company, result, "Report")
    ws.cell(row=r, column=1, value=result["narrative"]["headline"]).font = Font(bold=True, size=12)
    r += 2
    _xl_header(ws, r, ["Metric", "Value", "Prior", "Change", "Change %"])
    for k in result["kpis"]:
        r = _xl_rows(
            ws,
            r,
            [[k["label"], k["value"], k["prior"], k["delta"], k["delta_pct"]]],
            [None, k["format"], k["format"], k["format"], "pct"],
        )
    r += 2
    ws.cell(row=r, column=1, value="Insights").font = Font(bold=True)
    for b in result["insights"]:
        r += 1
        c = ws.cell(row=r, column=1, value="• " + b["text"])
        c.alignment = Alignment(wrap_text=False, vertical="top")
    _xl_autofit(ws)
    ws.column_dimensions["A"].width = 44


def _xl_table(
    wb,
    used: set,
    result: dict,
    company: str,
    name: str,
    headers: list[str],
    rows: list[list],
    formats: list[str | None],
) -> None:
    ws = wb.create_sheet(_sheet_name(name, used))
    r = _xl_title(ws, company, result, name)
    _xl_header(ws, r, headers)
    ws.freeze_panes = ws.cell(row=r + 1, column=2)
    _xl_rows(ws, r, rows, formats)
    _xl_autofit(ws)


def to_excel(result: dict, company: str = "") -> bytes:
    """Workbook: Summary, Aging, one sheet per breakdown, Comparison, Exceptions and Data."""
    from openpyxl import Workbook

    wb = Workbook()
    used = {"summary"}
    _xl_summary(wb, result, company)
    if result.get("aging"):
        ag = result["aging"]
        rows = [[b["label"], b["amount"], b["count"], b["share"]] for b in ag["buckets"]]
        rows.append(["Total past due", ag["overdue"], None, ag["overdue_pct"]])
        _xl_table(
            wb,
            used,
            result,
            company,
            "Aging",
            ["Bucket", "Amount", "Count", "Share"],
            rows,
            [None, "money", "count", "pct"],
        )
    for bd in result["breakdowns"]:
        _xl_breakdown(wb, used, result, company, bd)
    cmp_ = result.get("comparison")
    if cmp_:
        rows = [[m["key"], m["prior"], m["current"], m["delta"], m["delta_pct"]] for m in cmp_["movers"]]
        rows += [
            [],
            [
                "Total",
                cmp_["total_prior"],
                cmp_["total_current"],
                (cmp_["total_current"] or 0) - (cmp_["total_prior"] or 0),
                None,
            ],
        ]
        rows += [[], ["New", ", ".join(cmp_["new"])], ["Gone", ", ".join(cmp_["gone"])]]
        _xl_table(
            wb,
            used,
            result,
            company,
            "Comparison",
            ["Key", cmp_["label"], "Current", "Change", "Change %"],
            rows,
            [None, "money", "money", "money", "pct"],
        )
    _xl_table(
        wb,
        used,
        result,
        company,
        "Exceptions",
        ["Key", "Reason", "Amount", "Detail"],
        [[e["key"], e["reason"], e["amount"], e["detail"]] for e in result["exceptions"]],
        [None, None, "money", None],
    )
    t = result["table"]
    _xl_table(
        wb,
        used,
        result,
        company,
        "Data",
        [c["label"] for c in t["columns"]],
        t["rows"],
        [c["format"] for c in t["columns"]],
    )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _xl_breakdown(wb, used: set, result: dict, company: str, bd: dict) -> None:
    bkeys = (
        [b for b in (result["aging"] or {}).get("buckets", [])]
        if bd["rows"] and bd["rows"][0]["buckets"]
        else []
    )
    headers = (
        [bd["label"], "Amount", "Count", "Share"]
        + [b["label"] for b in bkeys]
        + ["Past due", "Prior", "Change", "Limit", "Utilisation", "Flags"]
    )
    fmts = (
        [None, "money", "count", "pct"]
        + ["money"] * len(bkeys)
        + ["money", "money", "money", "money", "pct", None]
    )
    rows = []
    for r in bd["rows"]:
        rows.append(
            [r["key"], r["amount"], r["count"], r["share"]]
            + [r["buckets"][b["key"]] for b in bkeys]
            + [r["overdue"], r["prior"], r["delta"], r["limit"], r["utilisation"], ", ".join(r["flags"])]
        )
    if bd["other"]:
        rows.append(["Other", bd["other"]["amount"], bd["other"]["count"]])
    _xl_table(wb, used, result, company, f"By {bd['label']}", headers, rows, fmts)
