"""Executive insights computed straight from the day's AR numbers.

This is the layer a static dashboard doesn't have: it *reads the book for you*.
Every sentence and figure traces to a number already in the report — deterministic,
auditable, and fully offline. Nothing is invented and no data leaves the machine.

Three products, all from the same inputs:
  * narrative  — a headline + plain-English bullets, each tagged good/bad/neutral;
  * movement   — the AR waterfall (opening → collections → net new billing → closing);
  * ratios     — past-due %, collections attainment, customer concentration, DSO-style cover;
  * risk       — what needs attention today: rising past due, off-target analysts, concentration.
"""

from __future__ import annotations

CURRENCY_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹", "JPY": "¥", "AUD": "A$", "CAD": "C$"}


def money(v: float | None, currency: str = "USD") -> str:
    """Compact money for prose: $6.46M, $841.5K, -$12,004. Mirrors the app's compact format."""
    if v is None:
        return "n/a"
    sym = CURRENCY_SYMBOLS.get(currency, "")
    sign = "-" if v < 0 else ""
    a = abs(v)
    if a < 1_000:
        body = f"{a:,.0f}"
    elif a < 1_000_000:
        body = f"{a / 1_000:,.1f}K".replace(".0K", "K")
    elif a < 1_000_000_000:
        body = f"{a / 1_000_000:,.2f}M"
    else:
        body = f"{a / 1_000_000_000:,.2f}B"
    return f"{sign}{sym}{body}" if sym else f"{sign}{body} {currency}"


def pct(v: float | None, signed: bool = False, digits: int = 1) -> str:
    if v is None:
        return "n/a"
    return f"{v:+.{digits}%}" if signed else f"{v:.{digits}%}"


def _bps(delta: float | None) -> str:
    if delta is None:
        return "n/a"
    return f"{delta * 10_000:+.0f} bps"


def movement(overall: dict, prior: dict | None) -> dict:
    """The AR waterfall. Reconciles exactly by construction:
        closing = opening − collections + (net new billing & adjustments).
    `net_new` is the residual — new invoicing, credit memos, FX, write-offs — so the bars
    always sum to the closing balance a controller can tie to SUM(amount)."""
    closing = float(overall.get("open") or 0.0)
    collected = float(overall.get("collected") or 0.0)
    resolved = float(overall.get("deductions_resolved") or 0.0)
    if not prior:
        return {"has_prior": False, "opening": None, "collected": collected, "resolved": resolved,
                "net_new": None, "closing": closing, "d_open": None, "d_open_pct": None,
                "d_past": None, "past_due": float(overall.get("past_due") or 0.0)}
    opening = float(prior.get("open") or 0.0)
    d_open = closing - opening
    net_new = closing - opening + collected          # residual that makes the bars reconcile
    d_past = float(overall.get("past_due") or 0.0) - float(prior.get("past_due") or 0.0)
    return {"has_prior": True, "opening": opening, "collected": collected, "resolved": resolved,
            "net_new": net_new, "closing": closing, "d_open": d_open,
            "d_open_pct": (d_open / opening if opening else None), "d_past": d_past,
            "past_due": float(overall.get("past_due") or 0.0)}


def _concentration(customers: list[dict], closing: float) -> dict:
    real = [c for c in (customers or []) if not c.get("_unassigned")]
    # customers come ranked by open desc already; keep positive balances for a share figure
    ranked = [c for c in real if (c.get("open") or 0) > 0]
    top5 = ranked[:5]
    top5_sum = sum(c["open"] for c in top5)
    top1 = ranked[0] if ranked else None
    return {"top5_pct": (top5_sum / closing if closing > 0 else None),
            "top5_names": [c["name"] for c in top5], "top5_sum": top5_sum,
            "top1_name": top1["name"] if top1 else None,
            "top1_pct": (top1["open"] / closing if top1 and closing > 0 else None),
            "n_customers": len(ranked)}


def ratios(overall: dict, prior: dict | None, customers: list[dict]) -> dict:
    closing = float(overall.get("open") or 0.0)
    past = float(overall.get("past_due") or 0.0)
    pd_pct = (past / closing) if closing > 0 else None
    pd_pct_prior = None
    if prior and (prior.get("open") or 0) > 0:
        pd_pct_prior = float(prior.get("past_due") or 0.0) / float(prior["open"])
    resolved = float(overall.get("deductions_resolved") or 0.0)
    deductions = float(overall.get("deductions") or 0.0)
    out = {
        "pastdue_pct": pd_pct,
        "pastdue_pct_delta": (pd_pct - pd_pct_prior) if (pd_pct is not None and pd_pct_prior is not None) else None,
        "attainment": overall.get("attainment"),
        "collected": float(overall.get("collected") or 0.0),
        "target": float(overall.get("target") or 0.0),
        "resolved_pct": (resolved / (resolved + deductions) if (resolved + deductions) > 0 else None),
        "deductions": deductions, "deductions_resolved": resolved,
        "accounts": overall.get("accounts"), "customers": overall.get("customers"),
        # promise to pay: what customers committed to, and how much of it is already past due
        "ptp": float(overall.get("ptp") or 0.0), "ptp_accounts": int(overall.get("ptp_accounts") or 0),
        "ptp_pastdue": overall.get("ptp_pastdue"), "ptp_current": overall.get("ptp_current"),
        "collected_mtd": overall.get("collected_mtd"), "collected_pastdue_mtd": overall.get("collected_pastdue_mtd"),
        "deductions_resolved_mtd": overall.get("deductions_resolved_mtd"),
    }
    out.update(_concentration(customers, closing))
    return out


def risk(movers: list[dict], customers: list[dict], ratio: dict, currency: str) -> dict:
    """What needs attention today. `movers` are per-credit-analyst rows carrying day-on-day deltas."""
    real = [m for m in movers if not m.get("_unassigned")]
    rising = sorted((m for m in real if (m.get("d_past") or 0) > 0.5),
                    key=lambda m: -(m["d_past"] or 0))[:5]
    rising_names = {m["name"] for m in rising}
    # off-target: a real target, attainment under half, ranked by the dollar gap — and not already
    # called out for rising past due, so a name is never listed twice.
    off = [m for m in real if (m.get("target") or 0) > 0 and (m.get("attainment") is not None)
           and m["attainment"] < 0.5 and m["name"] not in rising_names]
    off = sorted(off, key=lambda m: -((m.get("target") or 0) - (m.get("collected") or 0)))[:4]
    flags = []
    if ratio.get("top5_pct") and ratio["top5_pct"] >= 0.40:
        flags.append({"tone": "warn",
                      "text": f"Concentration: top 5 customers are {pct(ratio['top5_pct'])} of the book."})
    if ratio.get("pastdue_pct_delta") and ratio["pastdue_pct_delta"] > 0.005:
        flags.append({"tone": "warn", "text": f"Past-due ratio up {_bps(ratio['pastdue_pct_delta'])} day-on-day."})
    return {"rising_pastdue": rising, "off_target": off, "flags": flags}


def narrative(period_label: str, overall: dict, prior: dict | None, mv: dict, ratio: dict,
              rsk: dict, currency: str) -> dict:
    cur = currency
    bullets: list[dict] = []

    def add(tone: str, text: str) -> None:
        bullets.append({"tone": tone, "text": text})

    closing = float(overall.get("open") or 0.0)
    # 1 — Total AR headline + day move
    if mv.get("has_prior") and mv.get("opening"):
        dr = mv["d_open"]
        tone = "neutral" if abs(mv.get("d_open_pct") or 0) < 0.01 else ("bad" if dr > 0 else "good")
        add(tone, f"Total AR is {money(closing, cur)}, {('up' if dr > 0 else 'down' if dr < 0 else 'flat')} "
                  f"{money(abs(dr), cur)} ({pct(mv.get('d_open_pct'), signed=True)}) on the prior day.")
    else:
        add("neutral", f"Total AR is {money(closing, cur)} across {overall.get('customers') or 0} customers.")

    # 2 — Past due level + direction
    pdp = ratio.get("pastdue_pct")
    if pdp is not None:
        d = ratio.get("pastdue_pct_delta")
        tail = f", {_bps(d)} vs the prior day" if d is not None and abs(d) >= 0.0005 else ""
        tone = "good" if pdp < 0.08 else "bad" if pdp > 0.18 else "neutral"
        if d is not None and d > 0.01:
            tone = "bad"
        add(tone, f"Past due is {money(mv.get('past_due'), cur)} — {pct(pdp)} of the book{tail}.")

    # 3 — Collections vs target
    att = ratio.get("attainment")
    if ratio.get("collected"):
        if att is not None and ratio.get("target"):
            tone = "good" if att >= 1 else "bad" if att < 0.6 else "neutral"
            add(tone, f"Collected {money(ratio['collected'], cur)} against a {money(ratio['target'], cur)} "
                      f"target — {pct(att)} of plan.")
        else:
            add("neutral", f"Collected {money(ratio['collected'], cur)} day-on-day.")

    # 4 — Biggest past-due riser (the action)
    if rsk.get("rising_pastdue"):
        m = rsk["rising_pastdue"][0]
        add("bad", f"Watch {m['name']}: past due rose {money(m['d_past'], cur)} to "
                   f"{money(m.get('past_due'), cur)} — the biggest increase today.")
    elif mv.get("has_prior") and (mv.get("d_past") or 0) < 0:
        add("good", f"Past due fell {money(abs(mv['d_past']), cur)} across the book.")

    # 5 — Concentration
    if ratio.get("top5_pct") is not None and ratio.get("top5_names"):
        tone = "warn" if ratio["top5_pct"] >= 0.4 else "neutral"
        add(tone if tone != "warn" else "bad",
            f"Top 5 customers hold {pct(ratio['top5_pct'])} of AR ({money(ratio.get('top5_sum'), cur)}), "
            f"led by {ratio.get('top1_name')} at {pct(ratio.get('top1_pct'))}.")

    # 6 — Deductions resolved
    if ratio.get("deductions_resolved"):
        rp = ratio.get("resolved_pct")
        add("good", f"Resolved {money(ratio['deductions_resolved'], cur)} of open deductions"
                    + (f" ({pct(rp)} of the deduction book)" if rp is not None else "") + ".")

    # 7 — Promise to pay: how much is committed, and how much of it is already late
    if ratio.get("ptp"):
        late = ratio.get("ptp_pastdue")
        n = ratio.get("ptp_accounts") or 0
        tail = ""
        if isinstance(late, (int, float)):
            not_due = ratio["ptp"] - late
            if late <= 0.5:
                tail = " — none of it past due yet"
            elif not_due <= 0.5:
                tail = " — all of it already past due, so it should be collected now"
            else:
                tail = f" — {money(late, cur)} of it already past due, {money(not_due, cur)} not yet due"
        add("neutral", f"Customers have promised to pay {money(ratio['ptp'], cur)} across {n} open "
                       f"item{'s' if n != 1 else ''}{tail}.")

    # Headline
    if mv.get("has_prior") and mv.get("opening"):
        headline = (f"{period_label}: Total AR {money(closing, cur)} "
                    f"({pct(mv.get('d_open_pct'), signed=True)} d/d), past due {pct(pdp)} of the book.")
    else:
        headline = f"{period_label}: Total AR {money(closing, cur)}, past due {pct(pdp)} of the book."
    md = f"**{headline}**\n\n" + "\n".join(f"- {b['text']}" for b in bullets)
    return {"headline": headline, "bullets": bullets, "markdown": md}


def build(period_label: str, overall: dict, prior: dict | None, movers: list[dict],
          customers: list[dict], currency: str = "USD") -> dict:
    """Assemble the whole insights block from report ingredients."""
    mv = movement(overall, prior)
    ratio = ratios(overall, prior, customers)
    rsk = risk(movers, customers, ratio, currency)
    narr = narrative(period_label, overall, prior, mv, ratio, rsk, currency)
    return {"narrative": narr, "movement": mv, "ratios": ratio, "risk": rsk}
