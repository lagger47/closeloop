"""Ingestion: turn whatever spreadsheet finance exported into clean ledger lines.

Real-world trial-balance exports are messy: title rows above the header,
``(1,234.00)`` negatives, ``1,000 CR`` suffixes, subtotal rows, debit/credit
split columns, a period hidden in the filename. This module absorbs all of it
and returns a normalized frame with a fixed schema::

    period | account_code | account_name | department | amount | budget
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import pandas as pd

LINE_COLUMNS = ["period", "account_code", "account_name", "department", "amount", "budget"]

# Canonical field -> header aliases (normalized: lowercase, single spaces).
COLUMN_ALIASES: dict[str, list[str]] = {
    "account_code": [
        "account code", "account", "acct", "account number", "account no", "acct no", "acct code",
        "gl account", "gl code", "gl", "code", "account id", "ledger account", "nominal code",
    ],
    "account_name": [
        "account name", "account description", "description", "name", "gl name", "acct name",
        "account title", "title", "gl description", "nominal name",
    ],
    "department": ["department", "dept", "cost center", "cost centre", "cc", "division", "segment", "team"],
    "debit": ["debit", "debits", "dr", "debit amount"],
    "credit": ["credit", "credits", "cr", "credit amount"],
    "amount": [
        "amount", "balance", "net", "net amount", "ending balance", "closing balance", "net balance",
        "value", "actual", "actuals", "total", "mtd", "period activity", "activity",
    ],
    "budget": ["budget", "plan", "budget amount", "planned", "target", "bud"],
    "period": ["period", "month", "posting period", "fiscal period", "date", "period end", "as of"],
}

MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
            ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
            ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"), ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}


class IngestError(ValueError):
    """Raised when a file cannot be understood as ledger data."""


@dataclass
class IngestResult:
    lines: pd.DataFrame
    column_map: dict[str, str]
    warnings: list[str] = field(default_factory=list)

    @property
    def periods(self) -> list[str]:
        return sorted(self.lines["period"].unique().tolist())


# --------------------------------------------------------------------------- helpers


def normalize_header(h: object) -> str:
    s = str(h).strip().lower()
    s = re.sub(r"[_\-./()#:]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def detect_columns(headers: list[object]) -> dict[str, str]:
    """Map canonical fields to the actual header names. Exact alias matches win,
    then word-boundary containment ("Account Code (GL)" -> account_code)."""
    norm = {h: normalize_header(h) for h in headers}
    found: dict[str, str] = {}
    used: set[object] = set()
    # pass 1: exact
    for fld, aliases in COLUMN_ALIASES.items():
        for h, n in norm.items():
            if h not in used and n in aliases:
                found[fld] = str(h)
                used.add(h)
                break
    # pass 2: containment, longest alias first to avoid "name" stealing "account name"
    for fld, aliases in COLUMN_ALIASES.items():
        if fld in found:
            continue
        for alias in sorted(aliases, key=len, reverse=True):
            hit = next(
                (h for h, n in norm.items() if h not in used and re.search(rf"\b{re.escape(alias)}\b", n)),
                None,
            )
            if hit is not None:
                found[fld] = str(hit)
                used.add(hit)
                break
    return found


_NUM_CLEAN = re.compile(r"[,\s$€£¥₹]")


def parse_amount(v: object) -> float:
    """Parse accounting-formatted numbers. ``(1,200.50)`` -> -1200.5, ``1,000 CR`` -> -1000,
    ``-`` / blank -> 0. Raises ValueError for genuinely non-numeric text."""
    if v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return 0.0 if pd.isna(v) else float(v)
    s = str(v).strip()
    if s in ("", "-", "—", "–", "nan", "NaN", "None"):
        return 0.0
    sign = 1.0
    up = s.upper()
    if up.endswith("CR"):
        sign, s = -1.0, s[:-2]
    elif up.endswith("DR"):
        s = s[:-2]
    s = s.strip()
    if s.startswith("(") and s.endswith(")"):
        sign, s = -sign, s[1:-1]
    if s.endswith("-"):  # SAP-style trailing minus
        sign, s = -sign, s[:-1]
    s = _NUM_CLEAN.sub("", s)
    if s.endswith("%"):
        raise ValueError(f"percentage is not an amount: {v!r}")
    return sign * float(s)


def parse_period(v: object) -> str | None:
    """Best-effort conversion of a date-ish value to ``YYYY-MM``."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, (datetime, date, pd.Timestamp)):
        return f"{v.year:04d}-{v.month:02d}"
    s = str(v).strip().lower()
    if not s:
        return None
    m = re.search(r"(20\d{2}|19\d{2})[-/._ ]?(0[1-9]|1[0-2])(?!\d)", s)  # 2026-03, 202603, 2026/3? (2-digit)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    m = re.search(r"(?<!\d)(0?[1-9]|1[0-2])[-/._ ](20\d{2})(?!\d)", s)  # 03/2026
    if m:
        return f"{m.group(2)}-{int(m.group(1)):02d}"
    m = re.search(r"(20\d{2})[-/._ ]([1-9])(?!\d)", s)  # 2026-3
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    for m in re.finditer(r"(?<![a-z])([a-z]{3,9})\.?[-/._ ,']*(20\d{2})(?!\d)", s):  # Mar 2026
        if m.group(1) in MONTHS:
            return f"{m.group(2)}-{MONTHS[m.group(1)]:02d}"
    for m in re.finditer(r"(20\d{2})[-/._ ,]*([a-z]{3,9})(?![a-z])", s):  # 2026 Mar
        if m.group(2) in MONTHS:
            return f"{m.group(1)}-{MONTHS[m.group(2)]:02d}"
    if not re.search(r"(19|20)\d{2}", s):
        for m in re.finditer(r"(?<![a-z])([a-z]{3,9})\.?[-/._ ,']*(\d{2})(?!\d)", s):  # March-26
            if m.group(1) in MONTHS:
                return f"{2000 + int(m.group(2)):04d}-{MONTHS[m.group(1)]:02d}"
    try:
        ts = pd.to_datetime(s, errors="raise")
    except (ValueError, TypeError, OverflowError):
        return None
    return f"{ts.year:04d}-{ts.month:02d}" if 1900 <= ts.year <= 2200 else None


def clean_code(v: object) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    s = str(v).strip()
    return s[:-2] if re.fullmatch(r"\d+\.0", s) else s


def _text(s: pd.Series) -> pd.Series:
    """Text column with blanks as '' (pandas 3 keeps missing values as NaN in string dtype)."""
    return s.map(lambda v: "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()) \
        .replace({"nan": "", "None": "", "NaN": ""}).astype(object)


# --------------------------------------------------------------------------- reading


def _find_header_row(raw: pd.DataFrame, scan: int = 15) -> int:
    """Exports often have report titles above the header. Pick the first row
    within ``scan`` rows that looks like a header (>=2 known column names)."""
    best_row, best_hits = 0, -1
    for i in range(min(scan, len(raw))):
        cells = [c for c in raw.iloc[i].tolist() if isinstance(c, str) and c.strip()]
        hits = len(detect_columns(cells))
        if hits > best_hits:
            best_row, best_hits = i, hits
        if hits >= 3:
            return i
    return best_row


def _guess_delimiter(text: str) -> str:
    """Pick the delimiter whose per-line count is highest and most consistent.
    Robust to title rows above the header (where csv.Sniffer gives up)."""
    lines = [ln for ln in text.splitlines()[:200] if ln.strip()]
    best, best_score = ",", -1.0
    for d in (",", ";", "\t", "|"):
        counts = sorted(ln.count(d) for ln in lines)
        if not counts or counts[-1] == 0:
            continue
        median = counts[len(counts) // 2]
        score = median + 0.01 * counts[-1]
        if score > best_score:
            best, best_score = d, score
    return best


def read_table(content: bytes, filename: str) -> pd.DataFrame:
    """Read CSV/TSV/XLSX bytes into a raw DataFrame with detected header row."""
    name = filename.lower()
    if name.endswith((".xlsx", ".xlsm", ".xls")):
        try:
            raw = pd.read_excel(io.BytesIO(content), header=None, dtype=object)
        except Exception as exc:  # pragma: no cover - depends on file corruption mode
            raise IngestError(f"Could not read spreadsheet: {exc}") from exc
    else:
        text = content.decode("utf-8-sig", errors="replace")
        if not text.strip():
            raise IngestError("The file is empty.")
        sep = _guess_delimiter(text)
        rows = [r for r in csv.reader(io.StringIO(text), delimiter=sep)]
        width = max((len(r) for r in rows), default=0)
        rows = [r + [""] * (width - len(r)) for r in rows if any(c.strip() for c in r)]
        raw = pd.DataFrame(rows, dtype=object).replace({"": None})
    raw = raw.dropna(how="all")
    if raw.empty:
        raise IngestError("The file has no rows.")
    hdr = _find_header_row(raw)
    headers = [str(h).strip() if h is not None and str(h).strip() else f"col{j}"
               for j, h in enumerate(raw.iloc[hdr].tolist())]
    df = raw.iloc[hdr + 1:].copy()
    df.columns = headers
    return df.reset_index(drop=True)


# --------------------------------------------------------------------------- normalizing


def normalize(
    df: pd.DataFrame,
    *,
    period: str | None = None,
    filename: str | None = None,
    column_map: dict[str, str] | None = None,
) -> IngestResult:
    warnings: list[str] = []
    cmap = dict(column_map) if column_map else detect_columns(list(df.columns))
    cmap = {k: v for k, v in cmap.items() if v in df.columns}

    if "account_code" not in cmap and "account_name" not in cmap:
        raise IngestError("Could not find an account column. Expected a header like 'Account' or 'GL Code'.")
    has_dc = "debit" in cmap or "credit" in cmap
    if "amount" not in cmap and not has_dc:
        raise IngestError("Could not find an amount column. Expected 'Amount', 'Balance', or Debit/Credit.")

    out = pd.DataFrame(index=df.index)
    out["account_code"] = (df[cmap["account_code"]].map(clean_code) if "account_code" in cmap
                           else _text(df[cmap["account_name"]]))
    out["account_name"] = _text(df[cmap["account_name"]]) if "account_name" in cmap else out["account_code"]
    out["department"] = _text(df[cmap["department"]]) if "department" in cmap else ""

    bad_rows = 0

    def num(col: str) -> pd.Series:
        nonlocal bad_rows
        vals = []
        for v in df[col].tolist():
            try:
                vals.append(parse_amount(v))
            except ValueError:
                vals.append(float("nan"))
                bad_rows += 1
        return pd.Series(vals, index=df.index, dtype="float64")

    if "amount" in cmap:
        out["amount"] = num(cmap["amount"])
    else:
        dr = num(cmap["debit"]) if "debit" in cmap else 0.0
        cr = num(cmap["credit"]) if "credit" in cmap else 0.0
        out["amount"] = dr - (cr.abs() if isinstance(cr, pd.Series) else cr)
    out["budget"] = num(cmap["budget"]) if "budget" in cmap else float("nan")

    # period resolution: column > explicit arg > filename
    if "period" in cmap:
        out["period"] = df[cmap["period"]].map(parse_period)
        if period:
            out["period"] = out["period"].fillna(period)
    else:
        p = period or (parse_period(Path(filename).stem) if filename else None)
        if not p:
            raise IngestError(
                "Could not tell which month this file is for. Add a Period column, put the month in "
                "the filename (e.g. TB_2026-03.csv), or choose the period when uploading."
            )
        out["period"] = p
    missing_period = out["period"].isna()
    if missing_period.any():
        warnings.append(f"{int(missing_period.sum())} row(s) had an unreadable period and were skipped.")
        out = out[~missing_period]

    # drop blank / subtotal rows
    blank = (out["account_code"].isin(["", "nan", "None"])) & (out["account_name"].isin(["", "nan", "None"]))
    total_like = out["account_name"].str.lower().str.match(r"^\s*(grand\s+)?(sub)?totals?\b") | \
        out["account_code"].str.lower().str.match(r"^\s*(grand\s+)?(sub)?totals?\b")
    dropped_totals = int((total_like & ~blank).sum())
    if dropped_totals:
        warnings.append(f"Ignored {dropped_totals} subtotal/total row(s) so nothing is double counted.")
    out = out[~blank & ~total_like]

    nan_amt = out["amount"].isna()
    if bad_rows or nan_amt.any():
        warnings.append(f"{int(nan_amt.sum())} row(s) had non-numeric amounts and were skipped.")
        out = out[~nan_amt]

    if out.empty:
        raise IngestError("No usable ledger rows were found in the file.")

    keys = ["period", "account_code", "department"]
    dupes = int(out.duplicated(keys, keep=False).sum())
    if dupes:
        warnings.append(f"{dupes} rows shared the same account/department/period and were summed.")
        agg = out.groupby(keys, as_index=False, sort=False).agg(
            account_name=("account_name", "first"),
            amount=("amount", "sum"),
            budget=("budget", lambda s: s.sum(min_count=1)),
        )
        out = agg

    out = out[LINE_COLUMNS].reset_index(drop=True)
    out["amount"] = out["amount"].round(2)
    out["budget"] = out["budget"].astype("float64").round(2)
    return IngestResult(lines=out, column_map=cmap, warnings=warnings)


def ingest_bytes(content: bytes, filename: str, *, period: str | None = None,
                 column_map: dict[str, str] | None = None) -> IngestResult:
    return normalize(read_table(content, filename), period=period, filename=filename, column_map=column_map)


def ingest_path(path: str | Path, *, period: str | None = None) -> IngestResult:
    p = Path(path)
    return ingest_bytes(p.read_bytes(), p.name, period=period)
