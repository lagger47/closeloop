"""Collections contest: a daily analyst leaderboard built from consecutive SAP open-AR dumps.

Management uploads the open-receivables dump each day (one row per invoice or per customer, with the
collections analyst mapped). We never need a payments feed: collections are derived as the drop in each
account's open balance versus the previous day's dump, attributed to the analyst who owned it and split
into "from current" and "from past due" by that account's prior aging. Analysts are then ranked into a
leaderboard with day-over-day rank movement, week-on-week momentum, a daily team trend and commentary.

The engine is pure: it takes already-parsed snapshots (date, DataFrame) and a column mapping, and returns
a report dict. Ingest, storage and the date navigator live in the API/UI layers.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd

from .builder import _dates, _key_text, _num, bucket_range, match_column

# Roles the user maps on the setup screen. analyst + a way to value the book are the only essentials.
ROLES = [
    {"key": "analyst", "label": "Collections analyst", "hint": "Who is credited — the contest is grouped by this"},
    {"key": "amount", "label": "Open / outstanding amount", "hint": "Balance still open per row"},
    {"key": "customer", "label": "Customer", "hint": "Customer name or code"},
    {"key": "invoice", "label": "Invoice / document no.", "hint": "Match key across days (optional)"},
    {"key": "due_date", "label": "Due date", "hint": "Used to split current vs past due"},
    {"key": "days", "label": "Days past due", "hint": "Alternative to a due date"},
    {"key": "bucket", "label": "Aging bucket column", "hint": "Current, 1-30, 31-60, ... (can be several)"},
    {"key": "as_of", "label": "As-of / snapshot date", "hint": "Defaults to the filename or upload date"},
]
_SINGLE = ("analyst", "amount", "customer", "invoice", "due_date", "days", "as_of")


def suggest_mapping(profile: list[dict], info: dict | None = None) -> dict:
    """Best-guess column mapping from a profiled SAP dump."""
    names = [p["name"] for p in profile]
    buckets = [p["name"] for p in profile if bucket_range(p["name"])]
    m: dict = {"buckets": buckets}
    for role, phrases in {
        "analyst": ["collector", "collections analyst", "analyst", "owner", "responsible", "ar analyst", "dca"],
        "customer": ["customer", "customer name", "account name", "payer", "sold to", "bp name"],
        "invoice": ["invoice", "invoice no", "document", "document no", "billing doc", "reference"],
        "amount": ["open amount", "outstanding", "balance", "amount in local", "open", "amount", "net due"],
        "due_date": ["due date", "net due date", "baseline date due", "due"],
        "days": ["days past due", "days overdue", "arrears days", "dpd", "age"],
        "as_of": ["as of", "key date", "snapshot date", "report date"],
    }.items():
        for ph in phrases:
            hit = match_column(ph, profile)
            if hit and hit not in m.values() and not (role != "bucket" and hit in buckets):
                m[role] = hit
                break
    # If no explicit amount but we have buckets, the book is valued by the buckets.
    if "amount" not in m and not buckets:
        for p in profile:
            if p.get("role") == "amount" or p["type"] == "money":
                m["amount"] = p["name"]
                break
    # Fall back: the first text column is the analyst if nothing matched.
    if "analyst" not in m:
        for p in profile:
            if p["type"] in ("text", "category") and p["name"] not in (m.get("customer"),):
                m["analyst"] = p["name"]
                break
    _ = names
    return m


def _as_of_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def _parse_snapshot(df: pd.DataFrame, mapping: dict, as_of: str) -> tuple[pd.DataFrame, list[str]]:
    """One snapshot -> rows of (key, analyst, customer, open, cur, past), grouped by key."""
    notes: list[str] = []
    n = len(df)
    analyst = _key_text(df[mapping["analyst"]]) if mapping.get("analyst") in df.columns else pd.Series(
        ["(unassigned)"] * n, index=df.index)
    analyst = analyst.replace("(blank)", "(unassigned)")
    customer = _key_text(df[mapping["customer"]]) if mapping.get("customer") in df.columns else analyst
    key = _key_text(df[mapping["invoice"]]) if mapping.get("invoice") in df.columns else customer

    buckets = [b for b in mapping.get("buckets", []) if b in df.columns]
    if buckets:
        bmat = pd.DataFrame({b: _num(df[b]).fillna(0.0) for b in buckets}, index=df.index)
        open_amt = _num(df[mapping["amount"]]) if mapping.get("amount") in df.columns else bmat.sum(axis=1)
        # A bucket is past due when its lower edge is at least 1 day (Current / 0-N stay current).
        overdue_cols = [b for b in buckets if (br := bucket_range(b)) and (br[0] or 0) >= 1]
        past = bmat[overdue_cols].sum(axis=1) if overdue_cols else pd.Series(0.0, index=df.index)
        cur = (open_amt - past).clip(lower=0.0)
    elif mapping.get("amount") in df.columns:
        open_amt = _num(df[mapping["amount"]]).fillna(0.0)
        overdue = _overdue_mask(df, mapping, as_of, notes)
        past = open_amt.where(overdue, 0.0)
        cur = open_amt.where(~overdue, 0.0)
    else:
        raise ValueError("Map an open-amount column or the aging bucket columns so the app can value the book.")

    out = pd.DataFrame(
        {"key": key, "analyst": analyst, "customer": customer,
         "open": open_amt.fillna(0.0), "cur": cur.fillna(0.0), "past": past.fillna(0.0)}
    )
    out = out[out["open"].abs() > 0.004]
    grouped = out.groupby("key", sort=False).agg(
        analyst=("analyst", "first"), customer=("customer", "first"),
        open=("open", "sum"), cur=("cur", "sum"), past=("past", "sum"))
    return grouped, notes


def _overdue_mask(df: pd.DataFrame, mapping: dict, as_of: str, notes: list[str]) -> pd.Series:
    aod = _as_of_date(as_of)
    if mapping.get("days") in df.columns:
        return _num(df[mapping["days"]]).fillna(0) > 0
    if mapping.get("due_date") in df.columns and aod:
        due = _dates(df[mapping["due_date"]])
        return due.notna() & (due.dt.date < aod)
    notes.append("No aging column mapped — treating the whole book as current. Map a due date, days past due "
                 "or bucket columns to split current vs past due.")
    return pd.Series(False, index=df.index)


def _collected(prior: pd.DataFrame, cur: pd.DataFrame) -> pd.DataFrame:
    """Per-analyst collections between two snapshots: the drop in each prior balance, split cur/past."""
    j = prior[["analyst", "open", "cur", "past"]].join(cur["open"].rename("now"), how="left")
    j["now"] = j["now"].fillna(0.0)
    j["collected"] = (j["open"] - j["now"]).clip(lower=0.0)
    frac_past = (j["past"] / j["open"]).where(j["open"] > 0, 0.0).clip(0.0, 1.0)
    j["c_past"] = j["collected"] * frac_past
    j["c_cur"] = j["collected"] - j["c_past"]
    g = j.groupby("analyst").agg(total=("collected", "sum"), cur=("c_cur", "sum"), past=("c_past", "sum"))
    return g[g["total"] > 0.004]


def _book(parsed: pd.DataFrame) -> pd.DataFrame:
    return parsed.groupby("analyst").agg(open=("open", "sum"), past=("past", "sum"), accounts=("open", "size"))


def _rank_map(series: pd.Series) -> dict[str, int]:
    ordered = series.sort_values(ascending=False, kind="stable")
    return {name: i + 1 for i, name in enumerate(ordered.index)}


def run(snapshots: list[tuple[str, pd.DataFrame]], mapping: dict, as_of: str | None = None) -> dict:
    """Build the contest report for one day (default: the latest snapshot)."""
    if not mapping.get("analyst"):
        raise ValueError("Map the analyst column first so the app knows who to credit.")
    snaps = sorted(snapshots, key=lambda x: x[0])
    dates = [d for d, _ in snaps]
    as_of = as_of or dates[-1]
    if as_of not in dates:
        raise ValueError(f"No snapshot for {as_of}.")
    idx = dates.index(as_of)

    parsed: dict[str, pd.DataFrame] = {}
    notes: list[str] = []
    for d, df in snaps:
        parsed[d], n = _parse_snapshot(df, mapping, d)
        for msg in n:
            if msg not in notes:
                notes.append(msg)

    # Collections for every day that has a prior snapshot.
    daily: dict[str, pd.DataFrame] = {}
    for i in range(1, len(snaps)):
        daily[dates[i]] = _collected(parsed[dates[i - 1]], parsed[dates[i]])

    cur_book = _book(parsed[as_of])
    today = daily.get(as_of, pd.DataFrame(columns=["total", "cur", "past"]).set_index(pd.Index([], name="analyst")))
    prev_day = dates[idx - 1] if idx > 0 else None
    prev_coll = daily.get(prev_day) if prev_day else None
    prior_book = _book(parsed[prev_day]) if prev_day else None

    today_rank = _rank_map(today["total"]) if len(today) else {}
    prev_rank = _rank_map(prev_coll["total"]) if prev_coll is not None and len(prev_coll) else {}

    analysts = sorted(set(cur_book.index) | set(today.index))
    leaderboard = []
    for a in analysts:
        tot = float(today["total"].get(a, 0.0)) if len(today) else 0.0
        cur_c = float(today["cur"].get(a, 0.0)) if len(today) else 0.0
        past_c = float(today["past"].get(a, 0.0)) if len(today) else 0.0
        open_a = float(cur_book["open"].get(a, 0.0)) if a in cur_book.index else 0.0
        past_a = float(cur_book["past"].get(a, 0.0)) if a in cur_book.index else 0.0
        accts = int(cur_book["accounts"].get(a, 0)) if a in cur_book.index else 0
        prior_open = float(prior_book["open"].get(a, 0.0)) if prior_book is not None and a in prior_book.index else 0.0
        rate = tot / prior_open if prior_open > 0 else None
        rank = today_rank.get(a)
        prev_r = prev_rank.get(a)
        leaderboard.append({
            "analyst": a, "collected": tot, "collected_current": cur_c, "collected_pastdue": past_c,
            "open": open_a, "open_pastdue": past_a, "accounts": accts, "collection_rate": rate,
            "rank": rank, "prev_rank": prev_r,
            "rank_delta": (prev_r - rank) if (rank and prev_r) else None,
            "is_new": prev_r is None and rank is not None,
        })
    leaderboard.sort(key=lambda r: (r["rank"] is None, r["rank"] if r["rank"] else 0, -r["collected"]))
    for i, row in enumerate(leaderboard):
        if row["rank"] is None:
            row["rank"] = i + 1

    wow = _week_on_week(daily, dates, as_of)
    trend = _trend(daily, dates, as_of)
    team = _team(today, cur_book, prev_coll)
    kpis = _kpis(team)
    score = _score(team)
    narrative = _narrative(leaderboard, wow, team, as_of, bool(prev_day))

    return {
        "kind": "collections", "as_of": as_of,
        "leaderboard": leaderboard, "wow": wow, "trend": trend, "team": team,
        "kpis": kpis, "score": score, "narrative": narrative, "notes": notes,
        "has_prior": bool(prev_day), "analyst_count": len(analysts),
    }


def _window(dates: list[str], as_of: str, back: int) -> list[str]:
    end = _as_of_date(as_of)
    lo = end - timedelta(days=back - 1)
    return [d for d in dates if lo <= _as_of_date(d) <= end]


def _week_on_week(daily: dict[str, pd.DataFrame], dates: list[str], as_of: str) -> list[dict]:
    this_days = _window(dates, as_of, 7)
    end = _as_of_date(as_of)
    prev_end = (end - timedelta(days=7)).isoformat()
    last_days = _window(dates, prev_end, 7)

    def total(days: list[str]) -> pd.Series:
        frames = [daily[d] for d in days if d in daily]
        if not frames:
            return pd.Series(dtype=float)
        return pd.concat(frames).groupby("analyst")["total"].sum()

    tw, lw = total(this_days), total(last_days)
    rt, rl = _rank_map(tw) if len(tw) else {}, _rank_map(lw) if len(lw) else {}
    rows = []
    for a in sorted(set(tw.index) | set(lw.index)):
        tv, lv = float(tw.get(a, 0.0)), float(lw.get(a, 0.0))
        rows.append({
            "analyst": a, "this_week": tv, "last_week": lv, "delta": tv - lv,
            "delta_pct": (tv - lv) / lv if lv > 0 else None,
            "rank": rt.get(a), "prev_rank": rl.get(a),
            "rank_delta": (rl.get(a) - rt.get(a)) if (rt.get(a) and rl.get(a)) else None,
        })
    rows.sort(key=lambda r: (r["rank"] is None, r["rank"] or 0))
    return rows


def _trend(daily: dict[str, pd.DataFrame], dates: list[str], as_of: str) -> dict:
    days = _window(dates, as_of, 21)
    pts = []
    for d in days:
        g = daily.get(d)
        pts.append({
            "date": d,
            "total": float(g["total"].sum()) if g is not None and len(g) else 0.0,
            "pastdue": float(g["past"].sum()) if g is not None and len(g) else 0.0,
        })
    return {"id": "trend", "title": "Collections per day", "points": pts}


def _team(today: pd.DataFrame, cur_book: pd.DataFrame, prev_coll: pd.DataFrame | None) -> dict:
    collected = float(today["total"].sum()) if len(today) else 0.0
    collected_past = float(today["past"].sum()) if len(today) else 0.0
    prev_total = float(prev_coll["total"].sum()) if prev_coll is not None and len(prev_coll) else None
    leader = today["total"].idxmax() if len(today) and today["total"].max() > 0 else None
    return {
        "collected": collected, "collected_pastdue": collected_past,
        "collected_current": collected - collected_past,
        "prev_collected": prev_total,
        "open": float(cur_book["open"].sum()) if len(cur_book) else 0.0,
        "open_pastdue": float(cur_book["past"].sum()) if len(cur_book) else 0.0,
        "analysts": int(len(cur_book)),
        "active": int((today["total"] > 0).sum()) if len(today) else 0,
        "leader": leader, "leader_amount": float(today["total"].get(leader, 0.0)) if leader else 0.0,
    }


def _kpis(team: dict) -> list[dict]:
    prev = team["prev_collected"]
    delta = (team["collected"] - prev) if prev is not None else None
    share = (team["collected_pastdue"] / team["collected"]) if team["collected"] > 0 else None
    overdue_share = (team["open_pastdue"] / team["open"]) if team["open"] > 0 else None
    return [
        {"key": "collected", "label": "Collected today", "format": "money", "value": team["collected"],
         "prior": prev, "delta": delta, "delta_pct": (delta / prev if prev else None), "polarity": 1},
        {"key": "collected_pastdue", "label": "From past due", "format": "money",
         "value": team["collected_pastdue"], "prior": None, "delta": None, "delta_pct": None, "polarity": 1},
        {"key": "pastdue_share", "label": "Past-due share of collections", "format": "pct", "value": share,
         "prior": None, "delta": None, "delta_pct": None, "polarity": 1},
        {"key": "open", "label": "Open book", "format": "money", "value": team["open"],
         "prior": None, "delta": None, "delta_pct": None, "polarity": 0},
        {"key": "open_pastdue", "label": "Overdue book", "format": "money", "value": team["open_pastdue"],
         "prior": None, "delta": None, "delta_pct": None, "polarity": -1},
        {"key": "overdue_share", "label": "Overdue % of book", "format": "pct", "value": overdue_share,
         "prior": None, "delta": None, "delta_pct": None, "polarity": -1},
    ]


def _score(team: dict) -> dict:
    # "Momentum": how much of the overdue book was cleared today (capped), a simple daily health gauge.
    base = team["open_pastdue"] + team["collected_pastdue"]
    val = round(100 * team["collected_pastdue"] / base) if base > 0 else 0
    val = max(0, min(100, val))
    grade = "On fire" if val >= 15 else "Steady" if val >= 5 else "Slow day" if val > 0 else "No collections yet"
    return {"value": val, "grade": grade,
            "components": [{"key": "pastdue", "label": "Overdue cleared today", "weight": 100, "score": val / 100}]}


def _money(v: float) -> str:
    a = abs(v)
    s = "-" if v < 0 else ""
    if a >= 1e6:
        return f"{s}{a / 1e6:.2f}M"
    if a >= 1e3:
        return f"{s}{a / 1e3:.1f}K"
    return f"{s}{a:,.0f}"


def _narrative(leaderboard: list[dict], wow: list[dict], team: dict, as_of: str, has_prior: bool) -> dict:
    nice = _as_of_date(as_of)
    label = nice.strftime("%d %b %Y") if nice else as_of
    if not has_prior:
        head = f"{label}: first upload — collections start showing from the next daily dump."
        bullets = [{"tone": "info", "text": f"{team['analysts']} analysts and {_money(team['open'])} open, "
                                             f"{_money(team['open_pastdue'])} of it past due."}]
        return {"headline": head, "bullets": bullets, "markdown": f"**{head}**"}
    top = leaderboard[0] if leaderboard else None
    head = (f"{label}: team collected {_money(team['collected'])} "
            f"({_money(team['collected_pastdue'])} from past due).")
    bullets = []
    if top and top["collected"] > 0:
        bullets.append({"tone": "good", "text": f"🏆 {top['analyst']} leads with {_money(top['collected'])} "
                        f"collected ({_money(top['collected_pastdue'])} overdue)."})
    movers = [w for w in wow if w.get("rank_delta")]
    climber = max(movers, key=lambda w: w["rank_delta"], default=None)
    if climber and climber["rank_delta"] > 0:
        bullets.append({"tone": "good", "text": f"📈 Biggest climber week-on-week: {climber['analyst']} "
                        f"(up {climber['rank_delta']} place{'s' if climber['rank_delta'] > 1 else ''})."})
    if team["prev_collected"] is not None:
        d = team["collected"] - team["prev_collected"]
        tone = "good" if d >= 0 else "bad"
        word = "up" if d >= 0 else "down"
        bullets.append({"tone": tone, "text": f"Team is {word} {_money(abs(d))} versus the previous day."})
    idle = [r["analyst"] for r in leaderboard if r["collected"] <= 0]
    if idle:
        shown = ", ".join(idle[:4]) + (f" +{len(idle) - 4} more" if len(idle) > 4 else "")
        bullets.append({"tone": "warn", "text": f"No collections logged today: {shown}."})
    md = f"**{head}**\n\n" + "\n".join(f"- {b['text']}" for b in bullets)
    return {"headline": head, "bullets": bullets, "markdown": md}
