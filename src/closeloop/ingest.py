"""Ingestion: turn whatever spreadsheet finance exported into clean ledger lines.

Real-world trial-balance exports are messy: title rows above the header,
``(1,234.00)`` negatives, ``1,000 CR`` suffixes, subtotal rows, debit/credit
split columns, a period hidden in the filename. This module absorbs all of it
and returns a normalized frame with a fixed schema::

    period | account_code | account_name | department | amount | budget

Layouts handled explicitly (see ``tests/fixtures/erp``):

* QuickBooks Online - unnamed account column, ``4000 Sales`` / ``Parent:Child``
  names, ``$`` amounts, ``TOTAL`` row, "Accrual Basis ..." footer.
* Xero - ``Account`` (name) + ``Account Code``, section heading rows, YTD columns.
* NetSuite - ``4000 - Product Revenue`` and ``Parent : Child`` account names.
* SAP / S4 - ``G/L Account`` columns, ``Posting Period`` + ``Fiscal Year``,
  ``1.234,56-`` European numbers.
* Sage - semicolon CSV with ``Nominal Code``.
* Multi-period pivots - one column per month, unpivoted to one line per period.
* Workbooks whose data is not on the first sheet (cover pages).

When no period column, explicit period or filename period exists, the period
is read from the report title rows (``As at 30 November 2026``, ``Period 11 2026``).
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
# Within a field, earlier aliases win when several headers match exactly, so the
# specific names ("account code") come before the generic ones ("account").
COLUMN_ALIASES: dict[str, list[str]] = {
    "account_code": [
        "account code", "account number", "account no", "acct no", "acct code", "account id",
        "gl account", "g l account", "gl acct", "g l acct", "gl code", "nominal code", "ledger account",
        "acct", "gl", "code", "account",
    ],
    "account_name": [
        "account name", "account description", "description", "name", "gl name", "acct name",
        "account title", "title", "gl description", "nominal name", "g l acct long text",
        "g l account long text", "gl acct long text", "long text", "g l acct short text", "short text",
        "g l account name",
    ],
    "department": ["department", "dept", "cost center", "cost centre", "cc", "division", "segment", "team"],
    "debit": ["debit", "debits", "dr", "debit amount", "debit balance", "period debit", "debit rept period"],
    "credit": ["credit", "credits", "cr", "credit amount", "credit balance", "period credit", "credit report per"],
    "amount": [
        "amount", "balance", "net", "net amount", "ending balance", "closing balance", "net balance",
        "value", "actual", "actuals", "total", "mtd", "period activity", "activity", "accumulated balance",
        "cumulative balance",
    ],
    "budget": ["budget", "plan", "budget amount", "planned", "target", "bud"],
    "period": ["period", "month", "posting period", "fiscal period", "date", "period end", "as of"],
    "fiscal_year": ["fiscal year", "fiscal yr", "fy", "year", "gjahr"],
}

# Fields matched only on an exact header (containment would grab "Prior Year" etc.).
EXACT_ONLY = {"fiscal_year"}
# Headers that name the account itself; used as account_name when a code column exists.
_NAME_FALLBACK = {"account", "accounts", "account title"}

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
_MONTH_RE = "|".join(sorted(MONTHS, key=len, reverse=True))


class IngestError(ValueError):
    """Raised when a file cannot be understood as ledger data."""


@dataclass
class IngestResult:
    lines: pd.DataFrame
    column_map: dict[str, str]
    warnings: list[str] = field(default_factory=list)
    # Informational notes (where the period came from, unpivoting, number format...).
    # Unlike warnings these do not mean the data was adjusted.
    notes: list[str] = field(default_factory=list)

    @property
    def periods(self) -> list[str]:
        return sorted(self.lines["period"].unique().tolist())


# --------------------------------------------------------------------------- helpers


def normalize_header(h: object) -> str:
    s = str(h).strip().lower()
    s = re.sub(r"[_\-./()#:]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def detect_columns(headers: list[object]) -> dict[str, str]:
    """Map canonical fields to the actual header names. Exact alias matches win
    (earlier aliases first), then word-boundary containment ("Account Code (GL)"
    -> account_code). A bare "Account" next to a code column is the account name."""
    norm = {h: normalize_header(h) for h in headers}
    found: dict[str, str] = {}
    used: set[object] = set()
    # pass 1: exact, alias priority order
    for fld, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            hit = next((h for h, n in norm.items() if h not in used and n == alias), None)
            if hit is not None:
                found[fld] = str(hit)
                used.add(hit)
                break
    if "account_name" not in found:
        hit = next((h for h, n in norm.items() if h not in used and n in _NAME_FALLBACK), None)
        if hit is not None:
            found["account_name"] = str(hit)
            used.add(hit)
    # pass 2: containment, longest alias first to avoid "name" stealing "account name"
    for fld, aliases in COLUMN_ALIASES.items():
        if fld in found or fld in EXACT_ONLY:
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


_NUM_CLEAN = re.compile(r"[\s$€£¥₹']")
_EU_VALUE = re.compile(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+,\d{1,2}")
_US_VALUE = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d{1,2}")


def _value_decimal(core: str) -> str:
    """Decimal separator implied by a single number, defaulting to '.'. Only
    unambiguous European forms (``1.234,56``, ``12,5``, ``1.234.567``) give ','."""
    core = core.lstrip("+-")
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d+|\d+,\d{1,2}|\d{1,3}(?:\.\d{3}){2,}", core):
        return ","
    return "."


def parse_amount(v: object, decimal: str | None = None) -> float:
    """Parse accounting-formatted numbers. ``(1,200.50)`` -> -1200.5, ``1,000 CR`` -> -1000,
    ``1.234,56-`` -> -1234.56, ``-`` / blank -> 0. Raises ValueError for non-numeric text.

    ``decimal`` forces the decimal separator ('.' or ','); ``None`` assumes '.' unless the
    value itself is unambiguously comma-decimal. ``normalize`` detects it once per file."""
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
    comma_decimal = (decimal or _value_decimal(s)) == ","
    s = s.replace(".", "").replace(",", ".") if comma_decimal else s.replace(",", "")
    return sign * float(s)


def detect_decimal(values: list[object]) -> str:
    """Per-file decimal separator: ',' when European-looking numbers (``1.234,56``)
    outnumber US-looking ones (``1,234.56``), else '.'."""
    eu = us = 0
    for v in values:
        if not isinstance(v, str):
            continue
        core = _NUM_CLEAN.sub("", v.strip().strip("()").rstrip("-").lstrip("+-"))
        core = re.sub(r"(?i)\s*(cr|dr)$", "", core)
        if _EU_VALUE.fullmatch(core):
            eu += 1
        elif _US_VALUE.fullmatch(core):
            us += 1
    return "," if eu > us else "."


def _month_day_year(s: str) -> str | None:
    """``30 november 2026`` / ``november 1-30, 2026`` / ``dec 31 2026`` -> YYYY-MM."""
    m = re.search(rf"(?<!\d)\d{{1,2}}(?:st|nd|rd|th)?\s+({_MONTH_RE})\b\.?,?\s+(\d{{4}})(?!\d)", s)
    if m:
        return f"{m.group(2)}-{MONTHS[m.group(1)]:02d}"
    m = re.search(rf"\b({_MONTH_RE})\b\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:\s*[-–]\s*\d{{1,2}})?,?\s+(\d{{4}})(?!\d)", s)
    if m:
        return f"{m.group(2)}-{MONTHS[m.group(1)]:02d}"
    return None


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
    mdy = _month_day_year(s)  # November 1-30, 2026 / 30 Nov 2026
    if mdy:
        return mdy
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


# Period phrases in report titles, each yielding (year, month) groups by name.
_TITLE_PATTERNS = [
    re.compile(rf"(?<!\d)\d{{1,2}}(?:st|nd|rd|th)?\s+(?P<mon>{_MONTH_RE})\b\.?,?\s+(?P<year>\d{{4}})(?!\d)"),
    re.compile(rf"\b(?P<mon>{_MONTH_RE})\b\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:\s*[-–]\s*\d{{1,2}})?,?\s+"
               rf"(?P<year>\d{{4}})(?!\d)"),
    re.compile(rf"\b(?P<mon>{_MONTH_RE})\b\.?[\s,'-]*(?P<year>\d{{4}})(?!\d)"),
    re.compile(r"(?<!\d)(?P<day>\d{1,2})[/.\-](?P<num>\d{1,2})[/.\-](?P<year>\d{4})(?!\d)"),
    re.compile(r"(?<!\d)(?P<year>\d{4})-(?P<num>\d{2})(?:-\d{2})?(?!\d)"),
    re.compile(r"\b(?:posting\s+)?(?:period|month|per)\.?\s*(?P<num>\d{1,3})\b(?:\D{0,25}?)(?P<year>\d{4})(?!\d)"),
    re.compile(r"\b(?:fiscal\s+year|fy)\s*(?P<year>\d{4})\D{0,30}?\bperiod\s*(?P<num>\d{1,3})\b"),
]
_TITLE_KEYWORDS = re.compile(r"\b(as\s+at|as\s+of|end\s+of|ending|ended|to|through|thru|period|month\s+of)\b")


def _title_candidates(line: str) -> list[tuple[int, str]]:
    """All (end position, YYYY-MM) period mentions in one lowercase title line."""
    out: list[tuple[int, str]] = []
    for pat in _TITLE_PATTERNS:
        for m in pat.finditer(line):
            year = int(m.group("year"))
            month = MONTHS[m.group("mon")] if "mon" in pat.groupindex else int(m.group("num"))
            if "day" in pat.groupindex and month > 12:  # US mm/dd/yyyy
                month = int(m.group("day"))
            if 1900 <= year <= 2200 and 1 <= month <= 16:
                out.append((m.end(), f"{year:04d}-{min(month, 12):02d}"))
    return out


def period_from_text(lines: list[str] | str) -> str | None:
    """Find the reporting period in report title text such as ``As at 30 November 2026``,
    ``November 1-30, 2026``, ``Period 11 2026`` or ``Fiscal Year 2026 Posting Period 011``.

    Lines with a keyword (as at / as of / to / period / ending) are preferred; within a
    line the last date wins, so ranges like ``January - November 2026`` give the end.
    Period numbers are read as calendar months (fiscal year = calendar year); special
    periods 13-16 map to month 12."""
    if isinstance(lines, str):
        lines = lines.splitlines()
    fallback = None
    for raw in lines:
        line = str(raw).strip().lower()
        cands = _title_candidates(line)
        if not cands:
            continue
        best = max(cands)[1]
        if _TITLE_KEYWORDS.search(line):
            return best
        fallback = fallback or best
    return fallback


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


def _is_blank(v: object) -> bool:
    return v is None or (isinstance(v, float) and pd.isna(v)) or (isinstance(v, str) and not v.strip())


_CODE_LIKE = re.compile(r"[A-Za-z]{0,4}\d[\w.\-/]*")
_CODE_NAME = re.compile(r"(?P<code>[A-Za-z]{0,4}\d[\w.\-/]*)(?:\s+[-–—:|]\s*|\s+)(?P<name>\S.*)")


def _leaf(s: str) -> str:
    """Last segment of a ``Parent : Child`` / ``Parent:Child`` account path. Colons
    between two digits (``10:15``) are not separators."""
    cuts = [m.end() for m in re.finditer(":", s)
            if not (s[m.start() - 1:m.start()].isdigit() and s[m.end():m.end() + 1].isdigit())]
    return s[cuts[-1]:].strip() if cuts else s


def split_code_name(v: str) -> tuple[str, str] | None:
    """``4000 - Product Revenue`` -> ("4000", "Product Revenue"); ``6000 Opex : 6100 Salaries``
    -> ("6100", "Salaries"). Returns None when the text does not start with a code."""
    m = _CODE_NAME.fullmatch(_leaf(v.strip()))
    if not m or not re.search(r"[A-Za-z]", m.group("name")):
        return None
    return m.group("code"), m.group("name").strip()


def _split_accounts(values: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Split a combined account column into (code, name). Applied only when at least
    half of the populated rows start with a code; other rows keep the text as both."""
    texts = values.map(clean_code).map(_leaf).astype(object)
    parts = texts.map(lambda t: split_code_name(t) if t else None)
    populated = int((texts != "").sum())
    if not populated or parts.notna().sum() * 2 < populated:
        return texts, texts
    codes = pd.Series([p[0] if p else t for p, t in zip(parts, texts, strict=True)], index=values.index, dtype=object)
    names = pd.Series([p[1] if p else t for p, t in zip(parts, texts, strict=True)], index=values.index, dtype=object)
    return codes, names


# --------------------------------------------------------------------------- reading


def _header_period(h: object) -> str | None:
    """Period for a pivot column header (``Jan 2026``, ``2026-01``, a date), else None.
    Strict: the header must contain nothing but month/year tokens."""
    if isinstance(h, (datetime, date, pd.Timestamp)):
        return parse_period(h)
    s = str(h).strip().lower()
    if not s or re.search(r"\b(total|ytd|budget|plan|var)", s):
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?: 00:00:00)?", s):
        return parse_period(s)
    has_month = re.search(rf"\b({_MONTH_RE})\b", s)
    rest = re.sub(rf"\b({_MONTH_RE})\b|\d+|[\s\-/._,']+|\bfy\b", "", s)
    if rest:
        return None
    if has_month or re.fullmatch(r"\d{4}[-/._ ]?\d{1,2}|\d{1,2}[-/._ ]\d{4}", s):
        return parse_period(s)
    return None


def _header_score(cells: list[object]) -> int:
    """How header-like a row is: known column names plus pivot period headers. Rows with
    fewer than two filled cells (report titles) score 0."""
    filled = [c for c in cells if not _is_blank(c)]
    if len(filled) < 2:
        return 0
    texts = [c for c in filled if isinstance(c, str)]
    return len(detect_columns(texts)) + sum(1 for c in filled if _header_period(c))


def _find_header_row(raw: pd.DataFrame, scan: int = 15) -> int:
    """Exports often have report titles above the header. Pick the first row
    within ``scan`` rows that looks like a header (>=3 known column names),
    else the best-scoring row."""
    best_row, best_hits = 0, -1
    for i in range(min(scan, len(raw))):
        hits = _header_score(raw.iloc[i].tolist())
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


def _read_sheets(content: bytes, filename: str) -> dict[str, pd.DataFrame]:
    """Raw cell grids (no header) for every sheet of a workbook, or the single CSV table."""
    if filename.lower().endswith((".xlsx", ".xlsm", ".xls")):
        try:
            sheets = pd.read_excel(io.BytesIO(content), header=None, dtype=object, sheet_name=None)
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
        sheets = {"": pd.DataFrame(rows, dtype=object).replace({"": None})}
    return {name: raw.dropna(how="all") for name, raw in sheets.items()}


def _row_texts(raw: pd.DataFrame) -> list[str]:
    """Each row's non-blank cells joined by spaces (dates as ISO) - for title parsing."""
    out = []
    for row in raw.itertuples(index=False):
        cells = [v.strftime("%Y-%m-%d") if isinstance(v, (datetime, date)) else str(v).strip()
                 for v in row if not _is_blank(v)]
        if cells:
            out.append(" ".join(cells))
    return out


def read_table(content: bytes, filename: str) -> pd.DataFrame:
    """Read CSV/TSV/XLSX bytes into a raw DataFrame with detected header row.

    For workbooks the sheet that looks most like ledger data is used (so a cover page
    first is fine). Title rows above the header are kept in ``df.attrs["preamble"]``
    and other sheets' leading text in ``df.attrs["context"]`` for period detection."""
    sheets = {k: v for k, v in _read_sheets(content, filename).items() if not v.empty}
    if not sheets:
        raise IngestError("The file has no rows.")
    scored = []
    for name, raw in sheets.items():
        hdr = _find_header_row(raw)
        scored.append((_header_score(raw.iloc[hdr].tolist()), len(raw), name, hdr))
    _, _, sheet, hdr = max(scored, key=lambda t: (t[0], t[1]))
    raw = sheets[sheet]
    headers = [str(h).strip() if not _is_blank(h) else f"col{j}"
               for j, h in enumerate(raw.iloc[hdr].tolist())]
    df = raw.iloc[hdr + 1:].copy()
    df.columns = headers
    df = df.reset_index(drop=True)
    df.attrs["preamble"] = _row_texts(raw.iloc[:hdr])
    df.attrs["context"] = [t for name, other in sheets.items() if name != sheet for t in _row_texts(other.head(20))]
    df.attrs["sheet"] = str(sheet)
    return df


# --------------------------------------------------------------------------- normalizing

PIVOT_PERIOD_COL = "(period columns)"
PIVOT_AMOUNT_COL = "(amount)"
SOURCE_ROW_COL = "__source_row__"  # original row of an unpivoted line, for counting dropped rows


def _unpivot_periods(df: pd.DataFrame, cmap: dict[str, str]) -> tuple[pd.DataFrame, dict[str, str], int]:
    """If two or more headers are months (``Jan 2026`` ... or ``2026-01`` ...), melt them into
    one row per (account, period). Total/amount columns of the pivot are ignored.
    Returns (frame, column map, number of period columns)."""
    account_cols = {cmap.get(k) for k in ("account_code", "account_name", "department")}
    pcols = [c for c in df.columns if c not in account_cols and _header_period(c)]
    if len(pcols) < 2:
        return df, cmap, 0
    ids = [c for c in df.columns if c in account_cols]
    long = df[ids + pcols].melt(id_vars=ids, value_vars=pcols, var_name=PIVOT_PERIOD_COL,
                                value_name=PIVOT_AMOUNT_COL, ignore_index=False)
    long[SOURCE_ROW_COL] = long.index
    long = long.reset_index(drop=True)
    long[PIVOT_PERIOD_COL] = long[PIVOT_PERIOD_COL].map(_header_period)
    long.attrs = dict(df.attrs)
    new_map = {k: v for k, v in cmap.items() if k in ("account_code", "account_name", "department")}
    new_map.update(period=PIVOT_PERIOD_COL, amount=PIVOT_AMOUNT_COL)
    return long, new_map, len(pcols)


def _guess_account_column(df: pd.DataFrame, cmap: dict[str, str]) -> str | None:
    """QuickBooks leaves the account column header blank. Use the first unnamed column
    whose values are mostly text."""
    used = set(cmap.values())
    for c in df.columns:
        if c in used or not re.fullmatch(r"col\d+", str(c)):
            continue
        vals = [v for v in df[c].tolist() if not _is_blank(v)]
        texty = sum(1 for v in vals if isinstance(v, str) and re.search(r"[A-Za-z]", v))
        if vals and texty * 2 > len(vals):
            return str(c)
    return None


def _account_fields(df: pd.DataFrame, cmap: dict[str, str]) -> tuple[pd.Series, pd.Series]:
    """(account_code, account_name). A single combined column is split into code and name;
    a blank code falls back to the name."""
    if "account_code" in cmap and "account_name" in cmap:
        codes = df[cmap["account_code"]].map(clean_code).astype(object)
        names = _text(df[cmap["account_name"]])
        codes = codes.where(codes != "", names)
        return codes, names
    col = cmap.get("account_code") or cmap["account_name"]
    if "account_code" in cmap:
        cleaned = df[col].map(clean_code)
        if not cleaned.map(lambda t: bool(t) and not _CODE_LIKE.fullmatch(t)).any():
            return cleaned.astype(object), cleaned.astype(object)
    return _split_accounts(df[col])


def _numeric_period(v: object, year: int | None) -> str | None:
    """SAP-style ``011`` with a known fiscal year -> ``YYYY-11`` (13-16 -> 12)."""
    if year is None or _is_blank(v):
        return None
    s = clean_code(v)
    if not re.fullmatch(r"\d{1,3}", s) or not 1 <= int(s) <= 16:
        return None
    return f"{year:04d}-{min(int(s), 12):02d}"


def _year_of(v: object) -> int | None:
    m = re.search(r"(?<!\d)(19|20|21)\d{2}(?!\d)", clean_code(v))
    return int(m.group(0)) if m else None


def _context_year(df: pd.DataFrame, filename: str | None) -> int | None:
    """A bare year in the filename or title rows (``GL_FY2026.csv``), for period numbers."""
    for text in [Path(filename).stem if filename else "", *(df.attrs.get("preamble") or [])]:
        m = re.search(r"(?<!\d)20\d{2}(?!\d)", str(text))
        if m:
            return int(m.group(0))
    return None


def _period_column(df: pd.DataFrame, cmap: dict[str, str], hint: int | None) -> pd.Series:
    """Per-row periods from the period column, combining bare period numbers with the
    Fiscal Year column (or the ``hint`` year found in the title/filename)."""
    col = df[cmap["period"]]
    years = df[cmap["fiscal_year"]].map(_year_of) if "fiscal_year" in cmap else pd.Series(hint, index=df.index)
    out = []
    for v, y in zip(col.tolist(), years.tolist(), strict=True):
        y = None if y is None or pd.isna(y) else int(y)
        out.append(_numeric_period(v, y or hint) or parse_period(v))
    return pd.Series(out, index=df.index, dtype=object)


def _context_period(df: pd.DataFrame, filename: str | None) -> tuple[str | None, str]:
    """Period from the filename, else the title rows, else other sheets. Returns (period, source)."""
    if filename:
        p = parse_period(Path(filename).stem)
        if p:
            return p, "filename"
    p = period_from_text(df.attrs.get("preamble") or [])
    if p:
        return p, "report title"
    p = period_from_text(df.attrs.get("context") or [])
    return (p, "workbook cover sheet") if p else (None, "")


def _amount_columns(cmap: dict[str, str]) -> list[str]:
    return [cmap[k] for k in ("amount", "debit", "credit", "budget") if k in cmap]


def normalize(
    df: pd.DataFrame,
    *,
    period: str | None = None,
    filename: str | None = None,
    column_map: dict[str, str] | None = None,
    decimal: str | None = None,
) -> IngestResult:
    """Map, clean and validate a raw table into ``LINE_COLUMNS``.

    ``decimal`` forces the number format ('.' or ','); by default it is detected per
    file. Period resolution: period column > ``period`` arg > filename > title rows."""
    warnings: list[str] = []
    notes: list[str] = []
    cmap = dict(column_map) if column_map else detect_columns(list(df.columns))
    cmap = {k: v for k, v in cmap.items() if v in df.columns}

    if not column_map:
        df, cmap, n_pivot = _unpivot_periods(df, cmap)
        if n_pivot:
            notes.append(f"Unpivoted {n_pivot} monthly columns into one line per account and period.")
    if "account_code" not in cmap and "account_name" not in cmap:
        guess = _guess_account_column(df, cmap)
        if guess:
            cmap["account_name"] = guess
    if "account_code" not in cmap and "account_name" not in cmap:
        raise IngestError("Could not find an account column. Expected a header like 'Account' or 'GL Code'.")
    has_dc = "debit" in cmap or "credit" in cmap
    if "amount" not in cmap and not has_dc:
        raise IngestError("Could not find an amount column. Expected 'Amount', 'Balance', or Debit/Credit.")

    out = pd.DataFrame(index=df.index)
    out["account_code"], out["account_name"] = _account_fields(df, cmap)
    out["department"] = _text(df[cmap["department"]]) if "department" in cmap else ""

    amount_cols = _amount_columns(cmap)
    if decimal is None:
        decimal = detect_decimal([v for c in amount_cols for v in df[c].tolist()])
        if decimal == ",":
            notes.append("Numbers use comma decimals (1.234,56) and were read accordingly.")
    no_amounts = df[[c for c in amount_cols if c != cmap.get("budget")]].map(_is_blank).all(axis=1)
    bad_rows = 0

    def num(col: str) -> pd.Series:
        nonlocal bad_rows
        vals = []
        for v in df[col].tolist():
            try:
                vals.append(parse_amount(v, decimal))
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

    # section headings ("Revenue"), report footers ("Accrual Basis ...") carry no amounts
    heading = no_amounts & ~out["account_code"].map(lambda t: bool(_CODE_LIKE.fullmatch(str(t))))
    out = out[~heading]

    # period resolution: column > explicit arg > filename > title rows
    if "period" in cmap:
        known = period or _context_period(df, filename)[0]
        hint = int(known[:4]) if known else _context_year(df, filename)
        out["period"] = _period_column(df.loc[out.index], cmap, hint)
        if period:
            out["period"] = out["period"].fillna(period)
    else:
        p, source = (period, "") if period else _context_period(df, filename)
        if not p:
            raise IngestError(
                "Could not tell which month this file is for. Add a Period column, put the month in "
                "the filename (e.g. TB_2026-03.csv), or choose the period when uploading."
            )
        if source and source != "filename":
            notes.append(f"Took the period {p} from the {source}.")
        out["period"] = p
    missing_period = out["period"].isna()
    if missing_period.any():
        warnings.append(f"{int(missing_period.sum())} row(s) had an unreadable period and were skipped.")
        out = out[~missing_period]

    # drop blank / subtotal rows
    blank = (out["account_code"].isin(["", "nan", "None"])) & (out["account_name"].isin(["", "nan", "None"]))
    total_like = out["account_name"].str.lower().str.match(r"^\s*(grand\s+)?(sub)?totals?\b") | \
        out["account_code"].str.lower().str.match(r"^\s*(grand\s+)?(sub)?totals?\b")
    src_rows = df[SOURCE_ROW_COL] if SOURCE_ROW_COL in df.columns else pd.Series(df.index, index=df.index)
    dropped_totals = int(src_rows.loc[out.index[total_like & ~blank]].nunique())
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
    return IngestResult(lines=out, column_map=cmap, warnings=warnings, notes=notes)


def ingest_bytes(content: bytes, filename: str, *, period: str | None = None,
                 column_map: dict[str, str] | None = None) -> IngestResult:
    return normalize(read_table(content, filename), period=period, filename=filename, column_map=column_map)


def ingest_path(path: str | Path, *, period: str | None = None) -> IngestResult:
    p = Path(path)
    return ingest_bytes(p.read_bytes(), p.name, period=period)
