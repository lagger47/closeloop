"""Executive commentary written from the numbers.

Deterministic and auditable on purpose: every sentence traces to a figure in
the report, nothing is invented, and no data leaves the machine. The output is
a draft the controller edits, not a final word.
"""

from __future__ import annotations

CURRENCY_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹", "JPY": "¥", "AUD": "A$", "CAD": "C$"}


def money(v: float | None, currency: str = "USD", precise: bool = False) -> str:
    if v is None:
        return "n/a"
    sym = CURRENCY_SYMBOLS.get(currency, "")
    sign = "-" if v < 0 else ""
    a = abs(v)
    if precise or a < 10_000:
        body = f"{a:,.0f}"
    elif a < 1_000_000:
        body = f"{a / 1_000:,.1f}K".replace(".0K", "K")
    elif a < 1_000_000_000:
        body = f"{a / 1_000_000:,.2f}M"
    else:
        body = f"{a / 1_000_000_000:,.2f}B"
    return f"{sign}{sym}{body}" if sym else f"{sign}{body} {currency}"


def pct(v: float | None, signed: bool = True) -> str:
    if v is None:
        return "n/a"
    return f"{v:+.1%}" if signed else f"{v:.1%}"


def bps(v: float | None) -> str:
    if v is None:
        return "n/a"
    return f"{v * 10_000:+.0f} bps"


def _dir(v: float | None, up: str = "up", down: str = "down") -> str:
    if v is None or abs(v) < 1e-9:
        return "flat"
    return up if v > 0 else down


def generate(report: dict) -> dict:
    cur_ = report["workspace"]["currency"]
    m = report["metrics"]
    c, p, b = m["current"], m["prior"] or {}, m["budget"] or {}
    label = report["period_label"]
    bullets: list[dict] = []

    def add(tone: str, text: str, topic: str) -> None:
        bullets.append({"tone": tone, "text": text, "topic": topic})

    # Revenue
    rev, rev_p, rev_b = c.get("revenue"), p.get("revenue"), b.get("revenue")
    if rev is not None:
        parts = [f"Revenue was {money(rev, cur_)}"]
        tone = "neutral"
        if rev_p:
            ch = (rev - rev_p) / abs(rev_p)
            parts.append(f"{_dir(ch)} {abs(ch):.1%} on {report['comparatives']['prior_label']}")
            tone = "good" if ch > 0.005 else "bad" if ch < -0.005 else "neutral"
        if rev_b:
            vb = (rev - rev_b) / abs(rev_b)
            parts.append(f"{abs(vb):.1%} {'ahead of' if vb >= 0 else 'behind'} budget")
            tone = "good" if vb >= 0 else "bad"
        add(tone, ", ".join(parts) + ".", "revenue")

    # Gross margin
    gm, gm_p = c.get("gross_margin"), p.get("gross_margin")
    if gm is not None and gm_p is not None:
        d = gm - gm_p
        if abs(d) >= 0.0005:
            add("good" if d > 0 else "bad",
                f"Gross margin {'expanded' if d > 0 else 'compressed'} {abs(d) * 10_000:.0f} bps to {gm:.1%}.", "margin")
        else:
            add("neutral", f"Gross margin held steady at {gm:.1%}.", "margin")

    # OpEx drivers
    opex, opex_p = c.get("opex"), p.get("opex")
    if opex is not None and opex_p:
        ch = (opex - opex_p) / abs(opex_p)
        drivers = sorted(
            ((r["label"], (r["current"] or 0) - (r["prior"] or 0)) for r in report["opex_breakdown"] if r["prior"] is not None),
            key=lambda t: abs(t[1]), reverse=True,
        )[:2]
        drv = " and ".join(f"{lbl.lower()} ({'+' if d >= 0 else '-'}{money(abs(d), cur_)})" for lbl, d in drivers if abs(d) >= 1)
        txt = f"Operating expenses {_dir(ch, 'rose', 'fell')} {abs(ch):.1%} to {money(opex, cur_)}"
        txt += f", driven by {drv}." if drv else "."
        add("bad" if ch > 0.02 else "good" if ch < -0.02 else "neutral", txt, "opex")

    # EBITDA
    e, e_p, e_b = c.get("ebitda"), p.get("ebitda"), b.get("ebitda")
    if e is not None:
        txt = f"EBITDA of {money(e, cur_)} ({pct(c.get('ebitda_margin'), signed=False)} margin)"
        tone = "good" if e >= 0 else "bad"
        if e_p is not None:
            txt += f" versus {money(e_p, cur_)} last month"
            tone = "good" if e >= e_p else "bad"
        if e_b is not None:
            txt += f"; {money(abs(e - e_b), cur_)} {'better' if e >= e_b else 'worse'} than plan"
        add(tone, txt + ".", "ebitda")

    # Net income
    ni = c.get("net_income")
    if ni is not None:
        add("good" if ni >= 0 else "bad",
            f"Net {'income' if ni >= 0 else 'loss'} of {money(abs(ni), cur_)} ({pct(c.get('net_margin'), signed=False)} of revenue).",
            "net_income")

    # Cash & runway
    fc = report.get("forecast", {}).get("cash")
    if c.get("cash") is not None:
        txt = f"Cash closed at {money(c['cash'], cur_)}"
        if p.get("cash") is not None:
            d = c["cash"] - p["cash"]
            txt += f" ({'+' if d >= 0 else '-'}{money(abs(d), cur_)} in the month)"
        tone = "neutral"
        if fc and fc.get("runway_months"):
            rw = fc["runway_months"]
            txt += f"; at the recent burn rate that is roughly {rw:.0f} months of runway"
            tone = "bad" if rw < 12 else "neutral"
        add(tone, txt + ".", "cash")

    # Flux & anomalies
    flux = report["flux"]
    if flux["total"]:
        pl_items = [i for i in flux["items"] if i["statement"] == "PL"]
        top = (pl_items or flux["items"])[0]
        add("neutral",
            f"{flux['total']} account(s) moved beyond the {money(flux['threshold_abs'], cur_)} / "
            f"{flux['threshold_pct']:.0%} materiality threshold; largest P&L move is {top['name']} "
            f"({'+' if (top['var'] or top['bud_var'] or 0) >= 0 else ''}{money(top['var'] if top['var'] is not None else top['bud_var'], cur_)}). "
            f"{flux['explained']} of {flux['total']} explained so far.",
            "flux")
    if report["anomalies"]:
        a = report["anomalies"][0]
        add("bad", f"{len(report['anomalies'])} anomal{'y' if len(report['anomalies']) == 1 else 'ies'} detected - "
                   f"most notable: {a['name']} - {a['anomaly']['message']}", "anomalies")

    failing = [x for x in report["checks"] if x["status"] == "fail"]
    if failing:
        add("bad", "Data checks need attention before publishing: " + "; ".join(x["label"].lower() for x in failing) + ".",
            "checks")

    # Headline
    if rev is not None and e is not None:
        if rev_p and e_p is not None:
            headline = (f"{label}: revenue {_dir(rev - rev_p)} {abs((rev - rev_p) / abs(rev_p)):.1%} to {money(rev, cur_)}, "
                        f"EBITDA {money(e, cur_)}.")
        else:
            headline = f"{label}: revenue {money(rev, cur_)}, EBITDA {money(e, cur_)}."
    else:
        headline = f"{label} close summary."
    md = f"**{headline}**\n\n" + "\n".join(f"- {x['text']}" for x in bullets)
    return {"headline": headline, "bullets": bullets, "markdown": md}
