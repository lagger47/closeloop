"""Bank reconciliation: match a bank statement to the GL cash account.

Feed a bank statement and the GL detail for the cash account (any layout) and
get the reconciliation pack: line matches with the rule that made each one,
classified reconciling items (outstanding payments, deposits in transit, bank
fees and interest not yet booked), the bank-to-book reconciliation statement,
controls, a score and commentary.

Matching runs in passes, strongest evidence first; each line is used once:

1. ``exact``        same amount and same normalised reference (within ``REF_WINDOW_DAYS``)
2. ``amount_date``  same amount to the cent, dates within ``tolerance_days``, nearest date wins
3. ``many_to_one``  one bank line equals the sum of 2-4 GL lines (e.g. a batched deposit)
4. ``fuzzy``        same amount, similar description, dates within ``2 * tolerance_days``

Amounts are signed from the company's point of view: positive = money in.
"""

from __future__ import annotations

import bisect
import calendar
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from difflib import SequenceMatcher
from pathlib import Path

import pandas as pd

from .ingest import IngestError, _text, normalize_header, parse_amount, parse_period
from .subledger import _read_raw, _to_date

REF_WINDOW_DAYS = 31  # reference matches may clear late (cheques), so the window is wider
STALE_DAYS = 60
TRANSIT_DAYS = 5  # deposits recorded in the last N days of the period are "in transit"
FUZZY_MIN = 0.6
MAX_COMBO_CANDIDATES = 20  # nearest GL lines considered for a many-to-one match

RULE_LABELS = {
    "exact": "Amount + reference",
    "amount_date": "Amount + date",
    "many_to_one": "One bank line = several GL lines",
    "fuzzy": "Amount + similar description",
}

# canonical field -> header aliases (normalized). "dr"/"cr" are debit/credit columns whose meaning
# depends on the side (a bank debit is money out, a GL cash debit is money in); "in"/"out" are unambiguous.
BANK_ALIASES: dict[str, list[str]] = {
    "date": ["date", "transaction date", "posting date", "post date", "posted date", "value date", "txn date",
             "trans date", "booking date", "entry date", "effective date", "gl date", "document date", "doc date"],
    "description": ["description", "narrative", "narration", "memo", "details", "transaction details",
                    "transaction description", "particulars", "payee", "name", "line description", "remarks",
                    "text", "payee name", "counterparty"],
    "ref": ["reference", "ref", "ref no", "reference no", "reference number", "cheque no", "cheque number",
            "check no", "check number", "chq no", "cheque", "check", "chq", "document no", "doc no",
            "document number", "journal", "journal no", "je", "je ref", "je no", "entry no", "voucher",
            "voucher no", "transaction id", "txn id", "bank reference", "customer reference"],
    "amount": ["amount", "transaction amount", "net amount", "value", "amount usd", "signed amount", "net"],
    "in": ["money in", "paid in", "deposit", "deposits", "deposit amount", "receipts", "receipt", "in",
           "credit in", "inflow", "inflows"],
    "out": ["money out", "paid out", "withdrawal", "withdrawals", "withdrawal amount", "payments", "payment",
            "out", "outflow", "outflows"],
    "dr": ["debit", "debits", "dr", "debit amount", "debit amt"],
    "cr": ["credit", "credits", "cr", "credit amount", "credit amt"],
    "balance": ["balance", "running balance", "ledger balance", "closing balance", "available balance",
                "book balance", "running total", "bal"],
}
_CONTAINS_ORDER = ["in", "out", "dr", "cr", "balance", "date", "ref", "description", "amount"]

_OPENING_RE = re.compile(r"^\s*(opening|beginning|starting|start)\s+balance|^\s*balance\s+(b\s*/?\s*f|brought forward)"
                         r"|^\s*brought forward", re.I)
_CLOSING_RE = re.compile(r"^\s*(closing|ending|end)\s+balance|^\s*balance\s+(c\s*/?\s*f|carried forward)"
                         r"|^\s*carried forward", re.I)
_TOTAL_RE = re.compile(r"^\s*(grand\s+)?(sub)?totals?\b", re.I)
FEE_RE = re.compile(r"\b(fees?|charges?|service\s+charge|commission|maintenance|overdraft|chgs?|account\s+fee|"
                    r"wire\s+fee|bank\s+charges?)\b", re.I)
INTEREST_RE = re.compile(r"\b(interest|int\s+(paid|credit|earned)|credit\s+interest)\b", re.I)


@dataclass
class BankResult:
    """Normalised bank statement or GL cash detail.

    ``rows`` are dicts ``{id, date (ISO), amount (+ in / - out), description, ref, balance}`` in
    chronological order; ``balance`` is the running balance when the file has one, else None.
    """

    rows: list[dict]
    column_map: dict[str, str]
    side: str = "bank"
    opening_balance: float | None = None
    closing_balance: float | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def period(self) -> str | None:
        months = [r["date"][:7] for r in self.rows]
        return max(set(months), key=lambda m: (months.count(m), m)) if months else None


# --------------------------------------------------------------------------- ingestion


def _match_headers(headers: list[str]) -> dict[str, str]:
    norm = {h: normalize_header(h) for h in headers}
    found: dict[str, str] = {}
    used: set[str] = set()
    for fld, aliases in BANK_ALIASES.items():  # exact
        hit = next((h for h, n in norm.items() if h not in used and n in aliases), None)
        if hit is not None:
            found[fld] = hit
            used.add(hit)
    for fld in _CONTAINS_ORDER:  # word-boundary containment, longest alias first, no tiny aliases
        if fld in found:
            continue
        for alias in sorted((a for a in BANK_ALIASES[fld] if len(a) >= 4), key=len, reverse=True):
            hit = next((h for h, n in norm.items() if h not in used and re.search(rf"\b{re.escape(alias)}\b", n)), None)
            if hit is not None:
                found[fld] = hit
                used.add(hit)
                break
    return found


def _header_row(raw: pd.DataFrame, scan: int = 15) -> int:
    best, best_hits = 0, -1
    for i in range(min(scan, len(raw))):
        cells = [str(c) for c in raw.iloc[i].tolist() if isinstance(c, str) and c.strip()]
        m = _match_headers(cells)
        hits = len(m) + (2 if "date" in m and ({"amount", "in", "out", "dr", "cr"} & set(m)) else 0)
        if hits > best_hits:
            best, best_hits = i, hits
        if hits >= 5:
            return i
    return best


def _as_date(v) -> date | None:
    """Fast path for ISO strings and date objects; anything else goes through the tolerant parser."""
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, str) and len(v.strip()) >= 10:
        try:
            return date.fromisoformat(v.strip()[:10])
        except ValueError:
            pass
    return _to_date(v)


_DMY = re.compile(r"^\s*(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})\s*$")


def _parse_dates(values: list) -> list[date | None]:
    """Parse a date column, deciding day-first vs month-first once for the whole column."""
    dayfirst = None
    for v in values:
        if isinstance(v, str) and (m := _DMY.match(v)):
            a, b = int(m.group(1)), int(m.group(2))
            if a > 12 >= b:
                dayfirst = True
                break
            if b > 12 >= a:
                dayfirst = False
                break

    def parse(first: bool) -> list[date | None]:
        out: list[date | None] = []
        for v in values:
            if isinstance(v, str) and (m := _DMY.match(v)):
                a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
                y = y + 2000 if y < 100 else y
                d, mo = (a, b) if first else (b, a)
                try:
                    out.append(date(y, mo, d))
                except ValueError:
                    out.append(None)
            else:
                out.append(_as_date(v))
        return out

    if dayfirst is not None:
        return parse(dayfirst)
    # every date is ambiguous (e.g. 05/11 and 06/11): a statement covers a short span, so pick the
    # reading whose dates sit closest together; month-first on a tie
    us, eu = parse(False), parse(True)

    def span(ds: list[date | None]) -> int:
        ok = [d for d in ds if d]
        return (max(ok) - min(ok)).days if ok else 0

    return eu if span(eu) < span(us) else us


def _num(v: object, side: str) -> float | None:
    try:
        x = parse_amount(v)
    except ValueError:
        return None
    if side == "bank" and isinstance(v, str) and v.strip().upper().endswith(("CR", "DR")):
        x = -x  # on a statement "CR" is money in for the account holder, "DR" money out
    return x


def _ingest(content: bytes, filename: str, side: str) -> BankResult:
    raw = _read_raw(content, filename)
    hdr = _header_row(raw)
    headers = [str(h).strip() if h is not None and str(h).strip() else f"col{j}"
               for j, h in enumerate(raw.iloc[hdr].tolist())]
    df = raw.iloc[hdr + 1:].copy()
    df.columns = headers
    df = df.loc[:, ~pd.Index(headers).duplicated()]
    cmap = _match_headers(list(df.columns))
    what = "bank statement" if side == "bank" else "GL cash account detail"
    if "date" not in cmap:
        raise IngestError(f"Could not find a date column in the {what}. Expected a header like 'Date', "
                          f"'Transaction Date' or 'Posting Date'. Found: {', '.join(map(str, df.columns))}.")
    if not ({"amount", "in", "out", "dr", "cr"} & set(cmap)):
        raise IngestError(f"Could not find an amount column in the {what}. Expected 'Amount', Debit/Credit, "
                          f"Withdrawal/Deposit or Money in/Money out. Found: {', '.join(map(str, df.columns))}.")

    warnings: list[str] = []
    n = len(df)
    desc = _text(df[cmap["description"]]).tolist() if "description" in cmap else [""] * n
    ref = _text(df[cmap["ref"]]).tolist() if "ref" in cmap else [""] * n
    dates = _parse_dates(df[cmap["date"]].tolist())
    date_txt = _text(df[cmap["date"]]).tolist()

    def col(fld: str) -> list[float | None]:
        return [_num(v, side) for v in df[cmap[fld]].tolist()] if fld in cmap else [None] * n

    bal = col("balance")
    split = {"in", "out", "dr", "cr"} & set(cmap)
    if split:
        # money in / out columns; debit/credit meaning flips between a bank statement and the GL
        inflow = ["in"] + (["cr"] if side == "bank" else ["dr"])
        outflow = ["out"] + (["dr"] if side == "bank" else ["cr"])
        cols = {f: col(f) for f in split}
        amounts: list[float | None] = []
        bad = [False] * n
        for i in range(n):
            vals = {f: cols[f][i] for f in split}
            if any(v is None for v in vals.values()):
                bad[i] = True
            amt = sum(abs(vals.get(f) or 0.0) for f in inflow) - sum(abs(vals.get(f) or 0.0) for f in outflow)
            amounts.append(amt)
        amounts = [None if b else a for a, b in zip(amounts, bad, strict=True)]
    else:
        amounts = col("amount")

    opening = closing = None
    rows: list[dict] = []
    skipped_date = skipped_amt = totals = 0
    for i in range(n):
        label = desc[i] or date_txt[i] or ref[i]
        if _OPENING_RE.search(desc[i]) or _OPENING_RE.search(date_txt[i]):
            opening = bal[i] if bal[i] is not None else amounts[i]
            continue
        if _CLOSING_RE.search(desc[i]) or _CLOSING_RE.search(date_txt[i]):
            closing = bal[i] if bal[i] is not None else amounts[i]
            continue
        if _TOTAL_RE.search(desc[i]) or _TOTAL_RE.search(date_txt[i]):
            totals += 1
            continue
        if not label and not amounts[i]:
            continue  # blank row
        if dates[i] is None:
            skipped_date += 1
            continue
        if amounts[i] is None:
            skipped_amt += 1
            continue
        if abs(amounts[i]) < 0.005 and bal[i] is None:
            continue
        rows.append({"date": dates[i], "amount": round(float(amounts[i]), 2), "description": desc[i],
                     "ref": ref[i], "balance": None if bal[i] is None else round(float(bal[i]), 2), "_pos": i})
    if totals:
        warnings.append(f"Ignored {totals} total row(s).")
    if skipped_date:
        warnings.append(f"{skipped_date} row(s) had no readable date and were skipped.")
    if skipped_amt:
        warnings.append(f"{skipped_amt} row(s) had non-numeric amounts and were skipped.")
    if not rows:
        raise IngestError(f"No usable transactions were found in the {what}.")

    # statements are often newest-first: put them in date order, keeping same-day file order
    descending = rows[0]["date"] > rows[-1]["date"]
    if descending:
        rows.reverse()
    rows.sort(key=lambda r: r["date"])

    with_bal = [r for r in rows if r["balance"] is not None]
    if with_bal and opening is None:
        first = with_bal[0]
        opening = round(first["balance"] - first["amount"], 2)
    if with_bal and closing is None:
        closing = with_bal[-1]["balance"]
    if len(with_bal) == len(rows) and len(rows) > 1:
        rolls = sum(1 for a, b in zip(rows, rows[1:], strict=False)
                    if abs(a["balance"] + b["amount"] - b["balance"]) < 0.01)
        if rolls < 0.8 * (len(rows) - 1):
            warnings.append("The running balance does not roll forward line by line; check the statement order.")

    prefix = "B" if side == "bank" else "G"
    out = [{"id": f"{prefix}{k + 1}", "date": r["date"].isoformat(), "amount": r["amount"],
            "description": r["description"], "ref": r["ref"], "balance": r["balance"]} for k, r in enumerate(rows)]
    return BankResult(rows=out, column_map=cmap, side=side, opening_balance=opening, closing_balance=closing,
                      warnings=warnings)


def ingest_bank(content: bytes, filename: str) -> BankResult:
    """Read a bank statement export (CSV/XLSX). Amounts come back positive = money in."""
    return _ingest(content, filename, "bank")


def ingest_cash_gl(content: bytes, filename: str) -> BankResult:
    """Read GL detail for the cash account (CSV/XLSX). A GL debit is money in."""
    return _ingest(content, filename, "gl")


# --------------------------------------------------------------------------- matching helpers


def norm_ref(s: object) -> str:
    """``INV-1042`` == ``inv1042``; ``CHQ 004501`` keeps its digits so ``004501`` == ``4501``."""
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower()).lstrip("0")


def _tokens(s: str) -> str:
    return " ".join(sorted(re.findall(r"[a-z0-9]+", s.lower())))


def similarity(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return SequenceMatcher(None, ta, tb).ratio()


def _prep_rows(rows, prefix: str) -> list[dict]:
    out = []
    for k, r in enumerate(rows or []):
        d = _as_date(r.get("date"))
        try:
            amt = float(r.get("amount"))
        except (TypeError, ValueError):
            continue
        if d is None or amt != amt:  # NaN
            continue
        b = r.get("balance")
        out.append({"id": str(r.get("id") or f"{prefix}{k + 1}"), "date": d, "amount": round(amt, 2),
                    "cents": int(round(amt * 100)), "description": str(r.get("description") or ""),
                    "ref": str(r.get("ref") or ""), "refn": norm_ref(r.get("ref")),
                    "balance": None if b is None or b != b else float(b), "pos": k})
    return out


def _pub(r: dict) -> dict:
    return {"id": r["id"], "date": r["date"].isoformat(), "amount": r["amount"], "description": r["description"],
            "ref": r["ref"]}


def _combo(target: int, cands: list[tuple[int, int]]) -> list[int] | None:
    """Smallest set of 2-4 candidates (cents, idx) whose cents sum to ``target``. Uses pair-sum
    lookups so the work is O(n^2) in the (capped) candidate count rather than O(n^4)."""
    n = len(cands)
    pairs: dict[int, list[tuple[int, int]]] = {}
    for i in range(n):
        for j in range(i + 1, n):
            s = cands[i][0] + cands[j][0]
            pairs.setdefault(s, []).append((i, j))
    if target in pairs:
        i, j = pairs[target][0]
        return [cands[i][1], cands[j][1]]
    for k in range(n):
        for i, j in pairs.get(target - cands[k][0], ()):
            if k != i and k != j:
                return [cands[x][1] for x in (i, j, k)]
    for s, lst in pairs.items():
        for i, j in lst:
            for a, b in pairs.get(target - s, ()):
                if len({i, j, a, b}) == 4:
                    return [cands[x][1] for x in (i, j, a, b)]
    return None


def _is_transposition(a: int, b: int) -> bool:
    if a == b or (a > 0) != (b > 0) or min(abs(a), abs(b)) < 1000:
        return False
    sa, sb = str(abs(a)), str(abs(b))
    return len(sa) == len(sb) and sorted(sa) == sorted(sb) and (abs(a - b) % 9 == 0)


# --------------------------------------------------------------------------- reconcile


def period_end(period: str) -> date:
    y, m = map(int, period.split("-"))
    return date(y, m, calendar.monthrange(y, m)[1])


def reconcile(bank_rows, gl_rows, period: str | None, opening_bank: float | None = None,
              closing_bank: float | None = None, gl_closing: float | None = None, tolerance_days: int = 5,
              *, opening_gl: float | None = None, currency: str = "USD", company_name: str = "") -> dict:
    """Match bank lines to GL cash lines and build the reconciliation pack.

    ``bank_rows`` / ``gl_rows`` are lists of row dicts (or the :class:`BankResult` from ingestion,
    whose opening/closing balances and warnings are then used when not given explicitly).
    """
    from .engine import _clean, period_label

    ingest_warnings: list[str] = []
    bank_close_src = "given" if closing_bank is not None else None
    gl_close_src = "given" if gl_closing is not None else None
    if isinstance(bank_rows, BankResult):
        ingest_warnings += [f"Bank: {w}" for w in bank_rows.warnings]
        opening_bank = bank_rows.opening_balance if opening_bank is None else opening_bank
        if closing_bank is None and bank_rows.closing_balance is not None:
            closing_bank, bank_close_src = bank_rows.closing_balance, "statement balance"
        bank_rows = bank_rows.rows
    if isinstance(gl_rows, BankResult):
        ingest_warnings += [f"GL: {w}" for w in gl_rows.warnings]
        opening_gl = gl_rows.opening_balance if opening_gl is None else opening_gl
        if gl_closing is None and gl_rows.closing_balance is not None:
            gl_closing, gl_close_src = gl_rows.closing_balance, "GL running balance"
        gl_rows = gl_rows.rows
    B = _prep_rows(bank_rows, "B")
    G = _prep_rows(gl_rows, "G")
    if not period:
        months = [r["date"].strftime("%Y-%m") for r in B or G]
        period = max(set(months), key=lambda m: (months.count(m), m)) if months else date.today().strftime("%Y-%m")
    else:
        period = parse_period(period) or period
    end = period_end(period)
    tol = max(0, int(tolerance_days))

    late_b = [r for r in B if r["date"] > end]
    late_g = [r for r in G if r["date"] > end]
    # a file balance that includes lines after the period end is not the period's closing balance
    if late_b and bank_close_src == "statement balance":
        closing_bank = bank_close_src = None
    if late_g and gl_close_src == "GL running balance":
        gl_closing = gl_close_src = None
    B = [r for r in B if r["date"] <= end]
    G = [r for r in G if r["date"] <= end]
    B.sort(key=lambda r: (r["date"], r["pos"]))
    G.sort(key=lambda r: (r["date"], r["pos"]))

    bm: dict[int, int] = {}  # bank idx -> match idx
    gm: dict[int, int] = {}
    matches: list[dict] = []

    def add(rule: str, bis: list[int], gis: list[int], confidence: float, extra: dict | None = None) -> None:
        mid = len(matches)
        for i in bis:
            bm[i] = mid
        for g in gis:
            gm[g] = mid
        bd, gd = B[bis[0]]["date"], [G[g]["date"] for g in gis]
        matches.append({
            "id": f"M{mid + 1}", "rule": rule, "rule_label": RULE_LABELS[rule], "confidence": round(confidence, 2),
            "amount": round(sum(B[i]["amount"] for i in bis), 2),
            "days_apart": max(abs((bd - d).days) for d in gd),
            "bank": [_pub(B[i]) for i in bis], "gl": [_pub(G[g]) for g in gis], **(extra or {}),
        })

    g_by_cents: dict[int, list[int]] = {}
    g_by_key: dict[tuple[int, str], list[int]] = {}
    for gi, g in enumerate(G):
        g_by_cents.setdefault(g["cents"], []).append(gi)
        if g["refn"]:
            g_by_key.setdefault((g["cents"], g["refn"]), []).append(gi)

    # pass a: amount + normalised reference
    for bi, b in enumerate(B):
        if not b["refn"]:
            continue
        cands = [gi for gi in g_by_key.get((b["cents"], b["refn"]), ()) if gi not in gm
                 and abs((G[gi]["date"] - b["date"]).days) <= REF_WINDOW_DAYS]
        if cands:
            gi = min(cands, key=lambda g: (abs((G[g]["date"] - b["date"]).days), g))
            add("exact", [bi], [gi], 1.0)

    # pass b: amount + date, nearest date wins, globally one-to-one
    pairs = []
    for bi, b in enumerate(B):
        if bi in bm:
            continue
        for gi in g_by_cents.get(b["cents"], ()):
            if gi not in gm:
                dd = abs((G[gi]["date"] - b["date"]).days)
                if dd <= tol:
                    pairs.append((dd, bi, gi))
    pairs.sort()
    for dd, bi, gi in pairs:
        if bi not in bm and gi not in gm:
            add("amount_date", [bi], [gi], 0.95 - 0.02 * dd)

    # pass c: one bank line = sum of 2-4 GL lines, same direction, within the window
    open_g = sorted((gi for gi in range(len(G)) if gi not in gm), key=lambda g: G[g]["date"].toordinal())
    ords = [G[g]["date"].toordinal() for g in open_g]
    for bi, b in enumerate(B):
        if bi in bm or b["cents"] == 0:
            continue
        o = b["date"].toordinal()
        lo, hi = bisect.bisect_left(ords, o - tol), bisect.bisect_right(ords, o + tol)
        sign = 1 if b["cents"] > 0 else -1
        cands = [(abs(ords[k] - o), open_g[k]) for k in range(lo, hi) if open_g[k] not in gm
                 and 0 < G[open_g[k]]["cents"] * sign < b["cents"] * sign]
        if len(cands) < 2:
            continue
        cands.sort()
        pick = _combo(b["cents"], [(G[g]["cents"], g) for _, g in cands[:MAX_COMBO_CANDIDATES]])
        if pick:
            add("many_to_one", [bi], sorted(pick, key=lambda g: G[g]["date"]), 0.85 - 0.05 * (len(pick) - 2))

    # pass d: same amount, similar description, wider window
    fz = []
    for bi, b in enumerate(B):
        if bi in bm:
            continue
        for gi in g_by_cents.get(b["cents"], ()):
            if gi in gm or abs((G[gi]["date"] - b["date"]).days) > 2 * tol:
                continue
            s = similarity(b["description"], G[gi]["description"])
            if s >= FUZZY_MIN:
                fz.append((-s, bi, gi))
    fz.sort()
    for s, bi, gi in fz:
        if bi not in bm and gi not in gm:
            add("fuzzy", [bi], [gi], 0.5 + 0.4 * -s, {"similarity": round(-s, 3)})

    # ----------------------------------------------------------------- reconciling items
    ub = [bi for bi in range(len(B)) if bi not in bm]
    ug = [gi for gi in range(len(G)) if gi not in gm]
    trans_b: dict[int, int] = {}
    trans_g: dict[int, int] = {}
    by_digits: dict[tuple[int, str], list[int]] = {}
    for bi in ub:
        c = B[bi]["cents"]
        by_digits.setdefault((1 if c > 0 else -1, "".join(sorted(str(abs(c))))), []).append(bi)
    for gi in ug:
        c = G[gi]["cents"]
        cands = [bi for bi in by_digits.get((1 if c > 0 else -1, "".join(sorted(str(abs(c))))), ())
                 if bi not in trans_b and _is_transposition(B[bi]["cents"], c)
                 and abs((B[bi]["date"] - G[gi]["date"]).days) <= REF_WINDOW_DAYS]
        if cands:
            bi = min(cands, key=lambda x: abs((B[x]["date"] - G[gi]["date"]).days))
            trans_b[bi], trans_g[gi] = gi, bi

    unmatched_bank = []
    for bi in ub:
        r = B[bi]
        if bi in trans_b:
            key, label = "transposition", "possible transposition"
            note = f"GL {G[trans_b[bi]]['id']} shows {G[trans_b[bi]]['amount']:,.2f}"
        elif FEE_RE.search(r["description"]) and r["amount"] < 0:
            key, label, note = "bank_fee", "bank fee", "Book in the GL"
        elif INTEREST_RE.search(r["description"]):
            key, label, note = "interest", "interest", "Book in the GL"
        else:
            key, label, note = "unrecorded", "unrecorded in GL", "Find the source and book it, or query the bank"
        unmatched_bank.append({**_pub(r), "category": label, "category_key": key,
                               "age_days": (end - r["date"]).days, "note": note})
    unmatched_gl = []
    for gi in ug:
        r = G[gi]
        age = (end - r["date"]).days
        if gi in trans_g:
            key, label = "transposition", "possible transposition"
            note = f"Bank {B[trans_g[gi]]['id']} shows {B[trans_g[gi]]['amount']:,.2f}"
        elif r["amount"] < 0:
            key, label, note = "outstanding_payment", "outstanding cheque/payment", "Should clear the bank next month"
        elif age < TRANSIT_DAYS:
            key, label, note = "deposit_in_transit", "deposit in transit", "Should reach the bank in the first days of next month"
        else:
            key, label, note = "investigate", "investigate", "Recorded in the GL but never reached the bank"
        unmatched_gl.append({**_pub(r), "category": label, "category_key": key, "age_days": age,
                             "stale": age > STALE_DAYS, "note": note})

    def tot(items, keys, sign=None) -> float:
        return round(sum(x["amount"] for x in items if x["category_key"] in keys
                         and (sign is None or (x["amount"] > 0) == (sign > 0))), 2)

    dit = tot(unmatched_gl, {"deposit_in_transit"})
    osp = -tot(unmatched_gl, {"outstanding_payment"})
    bank_credits = tot(unmatched_bank, {"interest", "unrecorded", "bank_fee"}, +1)
    bank_charges = -tot(unmatched_bank, {"interest", "unrecorded", "bank_fee"}, -1)

    # ----------------------------------------------------------------- balances
    notes: list[str] = []
    bank_sum = round(sum(r["amount"] for r in B), 2)
    gl_sum = round(sum(r["amount"] for r in G), 2)
    if closing_bank is not None:
        pass  # given, or taken from the ingested file
    elif any(r["balance"] is not None for r in B):
        closing_bank = [r for r in B if r["balance"] is not None][-1]["balance"]
        bank_close_src = "last running balance"
    elif opening_bank is not None:
        closing_bank, bank_close_src = round(opening_bank + bank_sum, 2), "opening + activity"
    else:
        bank_close_src = None
        notes.append("Bank closing balance unknown: provide it, the opening balance, or a statement with a running "
                     "Balance column.")
    if gl_closing is not None:
        pass  # given, or taken from the ingested file
    elif any(r["balance"] is not None for r in G):
        gl_closing = [r for r in G if r["balance"] is not None][-1]["balance"]
        gl_close_src = "GL running balance"
    elif opening_gl is not None:
        gl_closing, gl_close_src = round(opening_gl + gl_sum, 2), "opening + activity"
    else:
        gl_close_src = None
        notes.append("GL closing balance not provided and cannot be derived (no opening balance or running balance "
                     "in the GL detail), so the adjusted GL balance and difference are not computed.")
    adjusted_bank = None if closing_bank is None else round(closing_bank + dit - osp, 2)
    adjusted_gl = None if gl_closing is None else round(gl_closing + bank_credits - bank_charges, 2)
    difference = None if adjusted_bank is None or adjusted_gl is None else round(adjusted_bank - adjusted_gl, 2)
    trans_gap = round(sum(B[bi]["amount"] - G[gi]["amount"] for bi, gi in trans_b.items()), 2)
    roll = None
    if opening_bank is not None and closing_bank is not None:
        roll = round(opening_bank + bank_sum - closing_bank, 2)
    statement = {
        "bank_closing": closing_bank, "add_deposits_in_transit": dit, "less_outstanding_payments": osp,
        "adjusted_bank": adjusted_bank, "gl_closing": gl_closing, "add_bank_credits_not_in_gl": bank_credits,
        "less_bank_charges_not_in_gl": bank_charges, "adjusted_gl": adjusted_gl, "difference": difference,
        "bank_opening": opening_bank, "gl_opening": opening_gl,
        "bank_closing_source": bank_close_src, "gl_closing_source": gl_close_src,
        "unexplained_items_total": trans_gap if trans_b else 0.0, "notes": notes,
    }

    # ----------------------------------------------------------------- kpis, checks, score
    mb, mg = len(bm), len(gm)
    total_lines = len(B) + len(G)
    by_rule = {k: sum(1 for m in matches if m["rule"] == k) for k in RULE_LABELS}
    kpis = {
        "match_rate": (mb + mg) / total_lines if total_lines else None,
        "bank_match_rate": mb / len(B) if B else None,
        "matched_count": len(matches), "matched_bank_count": mb, "matched_gl_count": mg,
        "bank_count": len(B), "gl_count": len(G), "by_rule": by_rule,
        "unmatched_bank_count": len(unmatched_bank),
        "unmatched_bank_amount": round(sum(x["amount"] for x in unmatched_bank), 2),
        "unmatched_gl_count": len(unmatched_gl),
        "unmatched_gl_amount": round(sum(x["amount"] for x in unmatched_gl), 2),
        "difference": difference,
    }
    checks = _checks(statement, unmatched_bank, unmatched_gl, trans_b, B, G, roll, late_b, late_g, ingest_warnings,
                     currency)
    pts = {"pass": 1.0, "info": 1.0, "warn": 0.5, "fail": 0.0}
    rate = kpis["match_rate"] if kpis["match_rate"] is not None else 0.0
    diff_s = 0.5 if difference is None else 1.0 if abs(difference) < 0.005 else 0.0
    comps = [{"key": "matching", "label": "Lines matched automatically", "weight": 40, "score": rate},
             {"key": "difference", "label": "Reconciles with no unexplained difference", "weight": 35, "score": diff_s},
             {"key": "data", "label": "Reconciliation checks", "weight": 25,
              "score": sum(pts[c["status"]] for c in checks) / len(checks)}]
    value = round(sum(c["weight"] * c["score"] for c in comps))
    grade = ("Ready to sign off" if value >= 90 else "Nearly there" if value >= 75
             else "In progress" if value >= 50 else "Getting started")

    result = {
        "kind": "bank_rec", "company_name": company_name, "currency": currency,
        "period": period, "period_label": period_label(period), "as_of": end.isoformat(),
        "tolerance_days": tol, "matches": matches, "unmatched_bank": unmatched_bank, "unmatched_gl": unmatched_gl,
        "statement": statement, "kpis": kpis, "checks": checks,
        "score": {"value": value, "grade": grade, "components": comps},
        "warnings": ingest_warnings,
    }
    result["narrative"] = _narrative(result)
    return _clean(result)


def _m(v: float | None, cur: str) -> str:
    from .narrative import CURRENCY_SYMBOLS

    if v is None:
        return "n/a"
    sym = CURRENCY_SYMBOLS.get(cur, "")
    body = f"{abs(v):,.2f}"
    return f"{'-' if v < 0 else ''}{sym}{body}" if sym else f"{'-' if v < 0 else ''}{body} {cur}"


def _checks(st, ub, ug, trans, B, G, roll, late_b, late_g, ingest_warnings, cur) -> list[dict]:
    from .checks import _chk

    out = []
    diff = st["difference"]
    if diff is None:
        out.append(_chk("difference", "Adjusted bank agrees to adjusted GL", "info",
                        "Not computed: " + " ".join(st["notes"])))
    elif abs(diff) < 0.005:
        out.append(_chk("difference", "Adjusted bank agrees to adjusted GL", "pass", "No unexplained difference."))
    else:
        out.append(_chk("difference", "Adjusted bank agrees to adjusted GL", "fail",
                        f"Unexplained difference of {_m(diff, cur)} (adjusted bank minus adjusted GL)."))
    if trans:
        items = [f"Bank {B[bi]['id']} {B[bi]['amount']:,.2f} vs GL {G[gi]['id']} {G[gi]['amount']:,.2f} "
                 f"({B[bi]['description'] or G[gi]['description']})" for bi, gi in trans.items()]
        gap = sum(B[bi]["amount"] - G[gi]["amount"] for bi, gi in trans.items())
        explains = diff is not None and abs(diff - gap) < 0.005
        out.append(_chk("transposition", "No transposition errors", "fail",
                        f"{len(trans)} likely transposed amount(s), gap {_m(gap, cur)}"
                        + (" - this explains the whole difference." if explains else "."), items))
    else:
        out.append(_chk("transposition", "No transposition errors", "pass", "None detected."))
    stale = [x for x in ug if x["stale"]]
    out.append(_chk("stale", f"No GL items older than {STALE_DAYS} days", "warn" if stale else "pass",
                    (f"{len(stale)} unmatched GL item(s) totalling {_m(sum(x['amount'] for x in stale), cur)} are over "
                     f"{STALE_DAYS} days old - void, reissue or write back." if stale else "Nothing stale."),
                    [f"{x['id']} {x['date']} {x['description']} ({x['amount']:,.2f})" for x in stale][:30]))
    book = [x for x in ub if x["category_key"] in ("bank_fee", "interest", "unrecorded")]
    out.append(_chk("bank_only", "Bank-only items booked in the GL", "warn" if book else "pass",
                    (f"{len(book)} bank item(s) totalling {_m(sum(x['amount'] for x in book), cur)} are not in the GL - "
                     "book adjusting journals." if book else "Every bank line is in the GL."),
                    [f"{x['id']} {x['date']} {x['description']} ({x['amount']:,.2f}) - {x['category']}" for x in book][:30]))
    inv = [x for x in ug if x["category_key"] == "investigate"]
    out.append(_chk("investigate", "GL receipts reached the bank", "warn" if inv else "pass",
                    (f"{len(inv)} GL receipt(s) dated before the last {TRANSIT_DAYS} days have not reached the bank."
                     if inv else "All receipts cleared or are in transit."),
                    [f"{x['id']} {x['date']} {x['description']} ({x['amount']:,.2f})" for x in inv][:30]))
    if roll is None:
        out.append(_chk("rollforward", "Statement rolls forward", "info",
                        "Opening and closing bank balances not both known; roll-forward not tested."))
    else:
        out.append(_chk("rollforward", "Statement rolls forward", "pass" if abs(roll) < 0.005 else "fail",
                        "Opening + transactions = closing balance." if abs(roll) < 0.005 else
                        f"Opening + transactions differs from the closing balance by {_m(roll, cur)} - lines may be missing."))
    if late_b or late_g or ingest_warnings:
        items = list(ingest_warnings)
        if late_b or late_g:
            items.append(f"{len(late_b)} bank and {len(late_g)} GL line(s) dated after the period end were excluded.")
        out.append(_chk("ingest", "Files imported cleanly", "info", "Import notes", items))
    else:
        out.append(_chk("ingest", "Files imported cleanly", "pass", "No adjustments needed."))
    return out


def _narrative(r: dict) -> dict:
    cur, k, st = r["currency"], r["kpis"], r["statement"]
    b = []
    rate = k["match_rate"]
    if rate is None:
        b.append({"tone": "neutral", "text": "No transactions to reconcile.", "topic": "matching"})
    else:
        short = {"exact": "amount + reference", "amount_date": "amount + date", "many_to_one": "batched (many-to-one)",
                 "fuzzy": "description"}
        rules = ", ".join(f"{n} by {short[key]}" for key, n in k["by_rule"].items() if n)
        b.append({"tone": "good" if rate >= 0.95 else "neutral" if rate >= 0.8 else "bad",
                  "text": f"{k['matched_bank_count']} of {k['bank_count']} bank lines and {k['matched_gl_count']} of "
                          f"{k['gl_count']} GL lines matched ({rate:.0%})" + (f": {rules}." if rules else "."),
                  "topic": "matching"})
    diff = st["difference"]
    if diff is None:
        b.append({"tone": "neutral", "text": "Difference not computed: " + " ".join(st["notes"]), "topic": "difference"})
    elif abs(diff) < 0.005:
        b.append({"tone": "good", "text": f"Adjusted bank and adjusted GL agree at {_m(st['adjusted_bank'], cur)}.",
                  "topic": "difference"})
    else:
        b.append({"tone": "bad", "text": f"Unexplained difference of {_m(diff, cur)}: adjusted bank "
                                         f"{_m(st['adjusted_bank'], cur)} vs adjusted GL {_m(st['adjusted_gl'], cur)}.",
                  "topic": "difference"})
    tr = [x for x in r["unmatched_bank"] if x["category_key"] == "transposition"]
    if tr:
        b.append({"tone": "bad", "text": f"{len(tr)} likely transposition error(s), e.g. bank {_m(tr[0]['amount'], cur)} "
                                         f"({tr[0]['description']}) where {tr[0]['note']}.", "topic": "transposition"})
    os_ = [x for x in r["unmatched_gl"] if x["category_key"] == "outstanding_payment"]
    if os_:
        b.append({"tone": "neutral", "text": f"{len(os_)} outstanding cheque(s)/payment(s) totalling "
                                             f"{_m(st['less_outstanding_payments'], cur)} have not cleared the bank.",
                  "topic": "outstanding"})
    dit = [x for x in r["unmatched_gl"] if x["category_key"] == "deposit_in_transit"]
    if dit:
        b.append({"tone": "neutral", "text": f"{len(dit)} deposit(s) in transit totalling "
                                             f"{_m(st['add_deposits_in_transit'], cur)}.", "topic": "in_transit"})
    bo = [x for x in r["unmatched_bank"] if x["category_key"] in ("bank_fee", "interest", "unrecorded")]
    if bo:
        parts = []
        for key, lbl in (("bank_fee", "fees"), ("interest", "interest"), ("unrecorded", "other")):
            s = sum(x["amount"] for x in bo if x["category_key"] == key)
            if any(x["category_key"] == key for x in bo):
                parts.append(f"{lbl} {_m(s, cur)}")
        b.append({"tone": "bad" if any(x["category_key"] == "unrecorded" for x in bo) else "neutral",
                  "text": f"{len(bo)} bank item(s) not yet in the GL ({', '.join(parts)}) - book adjusting journals.",
                  "topic": "bank_only"})
    stale = [x for x in r["unmatched_gl"] if x["stale"]]
    if stale:
        b.append({"tone": "bad", "text": f"{len(stale)} GL item(s) are over {STALE_DAYS} days old and still unmatched.",
                  "topic": "stale"})
    inv = [x for x in r["unmatched_gl"] if x["category_key"] == "investigate"]
    if inv:
        b.append({"tone": "bad", "text": f"{len(inv)} GL receipt(s) never reached the bank - investigate.",
                  "topic": "investigate"})
    if diff is None:
        headline = f"{r['period_label']} bank reconciliation: {rate or 0:.0%} matched, difference not computed."
    elif abs(diff) < 0.005:
        headline = f"{r['period_label']} bank reconciliation: {rate or 0:.0%} matched and fully reconciled."
    else:
        headline = (f"{r['period_label']} bank reconciliation: {rate or 0:.0%} matched, "
                    f"{_m(diff, cur)} unexplained difference.")
    return {"headline": headline, "bullets": b,
            "markdown": f"**{headline}**\n\n" + "\n".join(f"- {x['text']}" for x in b)}


def reconcile_files(bank: tuple[bytes, str], gl: tuple[bytes, str], period: str | None = None, **kw) -> dict:
    """Convenience: ingest both files and reconcile. ``period`` defaults to the bank file's month
    (filename first, then the most common transaction month)."""
    b = ingest_bank(*bank)
    g = ingest_cash_gl(*gl)
    period = period or parse_period(Path(bank[1]).stem) or b.period
    return reconcile(b, g, period, **kw)
