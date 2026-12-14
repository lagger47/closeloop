"""Ask-your-data: questions in plain English, answers with numbers and charts.

The offline engine understands the common questions a CFO asks about a close
pack (what / why / top / trend / vs budget / risks / forecast / readiness) and
the AR/AP equivalents (who owes us, aging, DSO, duplicates, expected cash). It
always returns verified figures and a chart spec the UI can draw.

If a Hugging Face model is configured (see :mod:`closeloop.llm`) it rephrases
the verified answer conversationally; replies with numbers that cannot be
traced back to the data are rejected and the offline answer is shown instead.
"""

from __future__ import annotations

import json
import re

from .engine import METRIC_INFO, period_label
from .llm import LLMError, verify_numbers
from .narrative import money
from .template import METRIC_SYNONYMS

EXTRA_SYNONYMS = {
    "net_income": ["profit", "earnings", "bottom line", "net loss", "loss"],
    "gross_margin": ["margin", "gm"],
    "opex": ["expenses", "costs", "spend", "spending", "overhead"],
    "cash": ["burn", "runway", "bank balance"],
    "revenue": ["income", "top line", "bookings"],
}
_SYN = sorted([(s, k) for k, lst in METRIC_SYNONYMS.items() for s in lst if len(s) > 2] +
              [(s, k) for k, lst in EXTRA_SYNONYMS.items() for s in lst], key=lambda t: -len(t[0]))
MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}

LEDGER_SUGGESTIONS = ["Summarise this month", "Why did EBITDA change?", "Top 5 expenses", "Show revenue trend",
                      "How are we doing vs budget?", "Any red flags?", "What's the outlook for next month?",
                      "Is the close ready to publish?"]
SUB_SUGGESTIONS = {"ar": ["Who owes us the most?", "Show the aging", "Which customers are high risk?", "DSO trend",
                          "Expected collections next 4 weeks", "What allowance should we book?", "Summarise receivables"],
                   "ap": ["Which vendors do we owe the most?", "Show the aging", "Any duplicate bills?", "Payments due next 4 weeks",
                          "DPO trend", "Summarise payables"]}


def _has(q: str, *words: str) -> bool:
    return any(re.search(rf"\b{re.escape(w)}", q) for w in words)


def _find_metric(q: str) -> str | None:
    for syn, key in _SYN:
        if re.search(rf"(?<![a-z]){re.escape(syn)}(?![a-z])", q):
            return key
    return None


def _find_account(q: str, accounts: list[dict]) -> dict | None:
    for a in accounts:
        if re.search(rf"\b{re.escape(a['code'])}\b", q):
            return a
    best, best_n = None, 0
    for a in accounts:
        toks = [t for t in re.findall(r"[a-z]+", a["name"].lower()) if len(t) > 2 and t not in ("and", "the", "fees", "expense")]
        hit = sum(1 for t in toks if re.search(rf"\b{t}", q))
        if toks and hit == len(toks) and hit > best_n:
            best, best_n = a, hit
        elif toks and hit >= 1 and len(toks) == 1 and best_n == 0:
            best = a
    return best


def _find_period(q: str, report: dict) -> str | None:
    labels = report.get("trend", {}).get("periods", [])
    if _has(q, "last month", "prior month", "previous month"):
        return report["comparatives"].get("prior")
    rx = (r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
          r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?\s*(\d{4}|\d{2})?\b")
    for m in re.finditer(rx, q):
        mon = MONTHS[m.group(1)[:3]]
        cands = [p for p in labels if int(p[5:]) == mon]
        if m.group(2):
            yr = m.group(2) if len(m.group(2)) == 4 else "20" + m.group(2)
            cands = [p for p in cands if p.startswith(yr)]
        if cands:
            return cands[-1]
    return None


def _fmt(key: str, v, cur: str) -> str:
    if v is None:
        return "n/a"
    f = METRIC_INFO.get(key, ("", "money", 1))[1]
    if f == "pct":
        return f"{v:.1%}"
    if f == "ratio":
        return f"{v:.2f}"
    return money(v, cur)


def _series(report: dict, key: str) -> list:
    tr = report["trend"]["series"]
    if key in tr:
        return tr[key]
    accts = report["accounts"]
    n = len(report["trend"]["periods"])

    def cat_sum(pred):
        vals = [0.0] * n
        for a in accts:
            if pred(a):
                for i, v in enumerate(a["spark"][-n:]):
                    vals[i] += v or 0
        return vals

    if key.startswith("opex_"):
        return cat_sum(lambda a: a["category"] == "opex" and a["subcategory"] == key[5:])
    if key in ("cogs", "depreciation", "tax", "interest", "other_income", "other_expense", "receivables", "payables"):
        return cat_sum(lambda a, k=key: a["category"] == k)
    if key in ("gross_margin", "ebitda_margin", "net_margin"):
        num = {"gross_margin": "gross_profit", "ebitda_margin": "ebitda", "net_margin": "net_income"}[key]
        return [(a / b) if a is not None and b else None for a, b in zip(tr[num], tr["revenue"], strict=True)]
    return []


def _resp(text, intent, chart=None, table=None, suggestions=None) -> dict:
    return {"answer": text, "intent": intent, "chart": chart, "table": table,
            "suggestions": suggestions or [], "source": "closeloop-offline"}


# --------------------------------------------------------------------------- ledger


def _ledger(q: str, r: dict) -> dict:
    cur = r["workspace"]["currency"]
    m = r["metrics"]
    c, p, b = m["current"], m["prior"] or {}, m["budget"] or {}
    labels = r["trend"]["labels"]
    metric = _find_metric(q)
    acct = _find_account(q, r["accounts"]) if not metric or _has(q, "account", "acct") else None
    if metric and not acct:
        a2 = _find_account(q, r["accounts"])
        if a2 and len(a2["name"]) > 6 and a2["name"].lower() in q:
            acct = a2

    if _has(q, "summar", "overview", "highlight", "how did we do", "how are we doing", "recap", "tl;dr", "brief") and not _has(q, "budget"):
        rows = [[k["label"], _fmt(k["key"], k["value"], cur), _fmt(k["key"], k["prior"], cur)] for k in r["kpis"]]
        return _resp(r["narrative"]["headline"] + "\n\n" + "\n".join("• " + x["text"] for x in r["narrative"]["bullets"][:6]),
                     "summary", table={"columns": ["Metric", r["period_label"], r["comparatives"]["prior_label"] or "Prior"], "rows": rows},
                     suggestions=["Why did EBITDA change?", "Any red flags?"])

    if _has(q, "ready", "publish", "score", "confidence", "close status", "checklist", "controls", "checks"):
        sc = r["score"]
        failing = [x for x in r["checks"] if x["status"] in ("fail", "warn")]
        todo = [x["label"] for x in r["checklist"] if not x["done"]]
        text = (f"Close confidence is {sc['value']}/100 ({sc['grade']}). "
                f"{r['flux']['explained']} of {r['flux']['total']} material variances are explained. "
                + (f"Checks needing attention: {', '.join(x['label'].lower() for x in failing)}. " if failing else "All data checks pass. ")
                + (f"{len(todo)} checklist item(s) open." if todo else "Checklist complete."))
        chart = {"type": "bar", "title": "Score components", "labels": [x["label"] for x in sc["components"]],
                 "series": [{"label": "Complete", "values": [x["score"] for x in sc["components"]]}], "format": "pct"}
        return _resp(text, "readiness", chart=chart, suggestions=["Which variances need explaining?", "Any red flags?"])

    if _has(q, "anomal", "unusual", "red flag", "risk", "issue", "wrong", "concern", "odd", "strange", "suspicious", "explain") \
            and not _has(q, "why"):
        an = r["anomalies"][:6]
        flux_open = [a for a in r["flux"]["items"] if not a["note"].get("text")][:6]
        lines = [f"• {a['name']} ({a['code']}): {a['anomaly']['message']}" for a in an]
        text = (f"I found {len(r['anomalies'])} anomal{'y' if len(r['anomalies']) == 1 else 'ies'} and "
                f"{len(flux_open)} unexplained material variance(s).\n" + "\n".join(lines))
        table = {"columns": ["Account", "Actual", "vs prior", "Why flagged"],
                 "rows": [[f"{a['code']} {a['name']}", money(a["current"], cur), money(a["var"], cur) if a["var"] is not None else "n/a",
                           ", ".join(a["flux_reasons"]) or (a["anomaly"] or {}).get("type", "")] for a in flux_open]}
        return _resp(text, "risks", table=table, suggestions=["Why did EBITDA change?", "Is the close ready to publish?"])

    if _has(q, "why", "driver", "drove", "cause", "reason", "what happened", "bridge", "walk"):
        key = metric or "ebitda"
        if key in ("ebitda", "net_income", "ebit", "gross_profit") and r["bridge"]:
            steps = [s for s in r["bridge"] if s["kind"] == "delta"]
            steps.sort(key=lambda s: abs(s["value"]), reverse=True)
            top = steps[:3]
            text = (f"{METRIC_INFO['ebitda'][0]} moved from {money(r['bridge'][0]['value'], cur)} to {money(r['bridge'][-1]['value'], cur)}. "
                    "Biggest drivers: " + "; ".join(f"{s['label']} {'+' if s['value'] >= 0 else '-'}{money(abs(s['value']), cur)}"
                                                    for s in top) + ".")
            flux_pl = [a for a in r["flux"]["items"] if a["statement"] == "PL"][:3]
            if flux_pl:
                text += " At account level: " + "; ".join(f"{a['name']} ({'+' if (a['var'] or 0) >= 0 else '-'}{money(abs(a['var'] or 0), cur)})"
                                                          for a in flux_pl) + "."
            chart = {"type": "bar", "title": "EBITDA bridge drivers (impact on EBITDA)", "labels": [s["label"] for s in steps],
                     "series": [{"label": "Impact", "values": [s["value"] for s in steps]}], "format": "money", "diverging": True}
            return _resp(text, "why", chart=chart, suggestions=["Show the anomalies", "Top 5 expenses"])
        # category drivers
        cat = key if key in ("revenue", "cogs", "opex") else None
        sub = key[5:] if key.startswith("opex_") else None
        accts = [a for a in r["accounts"] if a["statement"] == "PL" and a["var"] is not None and
                 ((cat and a["category"] == cat) or (sub and a["subcategory"] == sub))]
        accts.sort(key=lambda a: abs(a["var"]), reverse=True)
        if accts:
            total_v = (c.get(key) or 0) - (p.get(key) or 0)
            text = (f"{METRIC_INFO[key][0]} changed {'+' if total_v >= 0 else '-'}{money(abs(total_v), cur)} versus "
                    f"{r['comparatives']['prior_label']}. Largest movers: " +
                    "; ".join(f"{a['name']} {'+' if a['var'] >= 0 else '-'}{money(abs(a['var']), cur)}" for a in accts[:4]) + ".")
            chart = {"type": "bar", "title": f"{METRIC_INFO[key][0]}: change by account", "labels": [a["name"] for a in accts[:8]],
                     "series": [{"label": "Change", "values": [a["var"] for a in accts[:8]]}], "format": "money", "diverging": True}
            return _resp(text, "why", chart=chart)

    if _has(q, "top", "largest", "biggest", "highest", "most expensive", "main"):
        nm = re.search(r"\b(\d{1,2})\b", q)
        n = int(nm.group(1)) if nm else 5
        if _has(q, "variance", "mover", "change", "swing"):
            items = sorted([a for a in r["accounts"] if a["var"] is not None and a["statement"] == "PL"],
                           key=lambda a: abs(a["var"]), reverse=True)[:n]
            vals, title = [a["var"] for a in items], f"Top {n} movers vs prior month"
        elif _has(q, "revenue", "income", "sales"):
            items = sorted([a for a in r["accounts"] if a["category"] == "revenue"], key=lambda a: -a["current"])[:n]
            vals, title = [a["current"] for a in items], f"Top {n} revenue lines"
        else:
            items = sorted([a for a in r["accounts"] if a["category"] in ("opex", "cogs")], key=lambda a: -a["current"])[:n]
            vals, title = [a["current"] for a in items], f"Top {n} expenses · {r['period_label']}"
        text = f"{title}: " + "; ".join(f"{a['name']} {money(v, cur)}" for a, v in zip(items, vals, strict=True)) + "."
        return _resp(text, "top", chart={"type": "bar", "title": title, "labels": [a["name"] for a in items],
                                         "series": [{"label": "Amount", "values": vals}], "format": "money",
                                         "diverging": _has(q, "variance", "mover", "change")})

    if _has(q, "forecast", "next month", "outlook", "projection", "predict", "runway"):
        fc = r["forecast"]
        if not fc["lines"]:
            return _resp(fc.get("note", "Not enough history to forecast."), "forecast")
        text = f"Outlook for {fc['period_label']} (linear trend over {fc['basis_months']} months): " + "; ".join(
            f"{x['label']} {money(x['trend'], cur)}" for x in fc["lines"]) + "."
        if fc.get("cash") and fc["cash"].get("runway_months"):
            text += f" Cash runway is about {fc['cash']['runway_months']:.0f} months at the recent burn."
        rev = _series(r, "revenue")
        chart = {"type": "line", "title": "Revenue with next-month projection", "labels": labels + [fc["period_label"][:3] + " (f)"],
                 "series": [{"label": "Revenue", "values": rev + [None]},
                            {"label": "Projection", "values": [None] * (len(rev) - 1) + [rev[-1], fc["lines"][0]["trend"]]}],
                 "format": "money"}
        return _resp(text, "forecast", chart=chart)

    if _has(q, "budget", "plan", "target") and not acct:
        key = metric
        if key and key in b:
            v, bv = c.get(key), b.get(key)
            diff = None if v is None or bv is None else v - bv
            text = f"{METRIC_INFO[key][0]}: {_fmt(key, v, cur)} actual vs {_fmt(key, bv, cur)} budget"
            text += f" ({'+' if (diff or 0) >= 0 else '-'}{_fmt(key, abs(diff), cur)})." if diff is not None else "."
            return _resp(text, "budget")
        rows = [[row["label"], _fmt(row["key"], row["current"], cur), _fmt(row["key"], row["budget"], cur),
                 _fmt(row["key"], row["bud_var"], cur) if row.get("bud_var") is not None else "n/a"]
                for row in r["pnl"] if row["kind"] in ("line", "total", "subtotal", "grand") and row.get("budget") is not None]
        if not rows:
            return _resp("No budget is loaded for this month. Add a Budget column to your upload.", "budget")
        e, eb = c.get("ebitda"), b.get("ebitda")
        text = (f"Revenue is {_fmt('revenue', c['revenue'], cur)} vs {_fmt('revenue', b.get('revenue'), cur)} budget; "
                f"EBITDA {_fmt('ebitda', e, cur)} vs {_fmt('ebitda', eb, cur)}.")
        return _resp(text, "budget", table={"columns": ["Line", "Actual", "Budget", "Variance"], "rows": rows})

    target = acct or metric
    if target:
        if acct:
            name, vals, now, prev, bud = acct["name"], acct["spark"], acct["current"], acct["prior"], acct["budget"]
            fmt_key = "revenue"
        else:
            name, vals = METRIC_INFO[metric][0], _series(r, metric)
            now, prev, bud, fmt_key = c.get(metric), p.get(metric), b.get(metric), metric
        per = _find_period(q, r)
        if per and per != r["period"] and per in r["trend"]["periods"]:
            i = r["trend"]["periods"].index(per)
            v = vals[i] if i < len(vals) else None
            return _resp(f"{name} in {period_label(per)} was {_fmt(fmt_key, v, cur)}.", "lookup",
                         chart={"type": "line", "title": f"{name} · last {len(vals)} months", "labels": labels,
                                "series": [{"label": name, "values": vals}], "format": "pct" if METRIC_INFO.get(fmt_key, ('', 'money'))[1] == "pct" else "money",
                                "highlight": i})
        text = f"{name} was {_fmt(fmt_key, now, cur)} in {r['period_label']}"
        if prev is not None:
            text += f", versus {_fmt(fmt_key, prev, cur)} in {r['comparatives']['prior_label']}"
        if bud is not None:
            text += f" and {_fmt(fmt_key, bud, cur)} budget"
        text += "."
        chart = None
        if vals and any(v is not None for v in vals):
            chart = {"type": "line", "title": f"{name} · last {len(vals)} months", "labels": labels[-len(vals):],
                     "series": [{"label": name, "values": vals}],
                     "format": "pct" if METRIC_INFO.get(fmt_key, ("", "money"))[1] == "pct" else "money"}
        return _resp(text, "lookup", chart=chart, suggestions=[f"Why did {name.lower()} change?", "Top 5 expenses"])

    return _resp("I can answer questions about this month's numbers. Try one of these:", "help", suggestions=LEDGER_SUGGESTIONS)


# --------------------------------------------------------------------------- AR / AP


def _subledger(q: str, r: dict) -> dict:
    cur, v, t = r["workspace"]["currency"], r["vocab"], r["totals"]
    parties = r["counterparties"]
    sugg = SUB_SUGGESTIONS[r["kind"]]
    named = next((p for p in parties if p["name"].lower() in q or
                  all(w in q for w in re.findall(r"[a-z]{4,}", p["name"].lower())[:2])), None)
    if named:
        b = named["buckets"]
        text = (f"{named['name']} has {money(named['open'], cur)} open across {named['items']} item(s); "
                f"{money(named['overdue'], cur)} overdue, oldest {max(named['max_days'], 0)} days past due. Risk score {named['risk']} ({named['risk_level']})."
                + (f" Historically pays {named['avg_days_late']:.0f} days {'late' if named['avg_days_late'] > 0 else 'early'}." if named["avg_days_late"] is not None else ""))
        chart = {"type": "bar", "title": f"{named['name']} · aging", "labels": [a["label"] for a in r["aging"]],
                 "series": [{"label": "Open", "values": [b[a["key"]] for a in r["aging"]]}], "format": "money"}
        return _resp(text, "party", chart=chart, suggestions=sugg[:3])
    if _has(q, "summar", "overview", "how are we", "recap", "highlight"):
        return _resp(r["narrative"]["headline"] + "\n\n" + "\n".join("• " + x["text"] for x in r["narrative"]["bullets"]), "summary",
                     suggestions=sugg[:3])
    if _has(q, "duplicate", "double"):
        d = r["duplicates"]
        if not d:
            return _resp("No potential duplicate bills found.", "duplicates")
        return _resp(f"{len(d)} potential duplicate pair(s): " + "; ".join(f"{x['counterparty']} {' / '.join(x['docs'])} ({money(x['amount'], cur)}, {x['reason'].lower()})" for x in d) + ".",
                     "duplicates", table={"columns": [v["party"], "Documents", "Amount", "Reason"],
                                          "rows": [[x["counterparty"], ", ".join(x["docs"]), money(x["amount"], cur), x["reason"]] for x in d]})
    if _has(q, "allowance", "reserve", "bad debt", "write off", "write-off", "provision") and r.get("allowance"):
        al = r["allowance"]
        return _resp(f"Suggested allowance for doubtful accounts: {money(al['total'], cur)} ({(al['pct_of_ar'] or 0):.1%} of receivables).",
                     "allowance", table={"columns": ["Bucket", "Balance", "Rate", "Reserve"],
                                         "rows": [[x["label"], money(x["balance"], cur), f"{x['rate']:.0%}", money(x["reserve"], cur)] for x in al["rows"]]})
    if _has(q, "dso", "dpo", "days sales", "days payable", "days outstanding", "trend"):
        s = r["trend"]["series"]["days"]
        return _resp(f"{v['days_long']} is {t['days']:.0f} days." if t["days"] is not None else "Not enough billing history to compute.", "days",
                     chart={"type": "line", "title": f"{v['days']} by month", "labels": r["trend"]["labels"],
                            "series": [{"label": v["days"], "values": s}], "format": "days"})
    if _has(q, "forecast", "expect", "collect", "due next", "next week", "upcoming", "cash", "pay next", "payment run"):
        w = r["forecast"]["weeks"]
        return _resp(f"Expected {v['flow']}: " + "; ".join(f"{x['label']} {money(x['amount'], cur)}" for x in w) +
                     f"; later {money(r['forecast']['later'], cur)}. Based on {r['forecast']['basis']}.", "forecast",
                     chart={"type": "bar", "title": f"Expected {v['flow']} by week", "labels": [x["label"] for x in w] + ["Later"],
                            "series": [{"label": "Amount", "values": [x["amount"] for x in w] + [r["forecast"]["later"]]}], "format": "money"})
    if _has(q, "risk", "worry", "concern", "red flag", "problem", "bad"):
        hr = [p for p in parties if p["risk_level"] != "low"][:8]
        return _resp(f"{sum(1 for p in parties if p['risk_level'] == 'high')} high-risk and "
                     f"{sum(1 for p in parties if p['risk_level'] == 'medium')} medium-risk {v['parties'].lower()}.", "risk",
                     table={"columns": [v["party"], "Open", "Overdue", "Risk"],
                            "rows": [[p["name"], money(p["open"], cur), money(p["overdue"], cur), f"{p['risk']} ({p['risk_level']})"] for p in hr]})
    if _has(q, "top", "owe", "most", "largest", "biggest", "who"):
        nm = re.search(r"\b(\d{1,2})\b", q)
        n = int(nm.group(1)) if nm else 8
        top = parties[:n]
        return _resp("Largest open balances: " + "; ".join(f"{p['name']} {money(p['open'], cur)}" for p in top[:5]) + ".", "top",
                     chart={"type": "bar", "title": f"Top {len(top)} {v['parties'].lower()} by open balance", "labels": [p["name"] for p in top],
                            "series": [{"label": "Open", "values": [p["open"] for p in top]}], "format": "money"})
    if _has(q, "aging", "ageing", "overdue", "past due", "bucket", "old"):
        return _resp(f"{money(t['overdue'], cur)} of {money(t['open'], cur)} is overdue. " +
                     "; ".join(f"{a['label']}: {money(a['amount'], cur)}" for a in r["aging"]) + ".", "aging",
                     chart={"type": "bar", "title": "Aging", "labels": [a["label"] for a in r["aging"]],
                            "series": [{"label": "Open", "values": [a["amount"] for a in r["aging"]]}], "format": "money"})
    if _has(q, "total", "balance", "how much"):
        return _resp(f"{v['total']}: {money(t['open'], cur)} across {t['parties']} {v['parties'].lower()}.", "total")
    return _resp("Here are some things you can ask about this register:", "help", suggestions=sugg)


# --------------------------------------------------------------------------- public API


CUSTOM_SUGGESTIONS = ["Summarise this report", "Show the top 10", "What changed vs last time?", "What needs action?",
                      "Show the aging"]


def _custom(q: str, r: dict) -> dict:
    """Answers for Report Builder output: summary, top N, aging, comparison, exceptions, lookup."""
    cur = r["workspace"]["currency"]
    bds = r.get("breakdowns") or []
    sugg = CUSTOM_SUGGESTIONS
    m = re.search(r"\btop\s+(\d{1,3})\b", q)
    n = int(m.group(1)) if m else 10
    if _has(q, "summar", "overview", "headline", "tell me", "how are", "how is"):
        return _resp(" ".join([r["narrative"]["headline"], *[b["text"] for b in r["narrative"]["bullets"][:4]]]),
                     "summary", table={"columns": ["Measure", "Value"],
                                       "rows": [[k["label"], _kpi_text(k, cur)] for k in r["kpis"]]}, suggestions=sugg[1:4])
    if _has(q, "aging", "ageing", "bucket", "overdue", "past due", "90") and r.get("aging"):
        ag = r["aging"]
        text = (f"{money(ag['overdue'], cur)} ({ag['overdue_pct']:.0%}) is overdue. "
                + "; ".join(f"{b['label']}: {money(b['amount'], cur)}" for b in ag["buckets"]) + ".")
        return _resp(text, "aging", chart={"type": "bar", "title": "Aging", "labels": [b["label"] for b in ag["buckets"]],
                                           "series": [{"label": "Amount", "values": [b["amount"] for b in ag["buckets"]]}],
                                           "format": "money"}, suggestions=["What needs action?", "Show the top 10"])
    if _has(q, "change", "compar", "last month", "previous", "vs", "movers", "increase", "decrease", "new ", "gone"):
        c = r.get("comparison")
        if not c:
            return _resp("There is no earlier file to compare with yet. Upload last month's file to this workspace "
                         "and I'll show what changed.", "compare", suggestions=sugg[:2])
        mv = c["movers"][:n]
        text = (f"Total moved from {money(c['total_prior'], cur)} to {money(c['total_current'], cur)} versus {c['label']}. "
                + (f"New: {', '.join(c['new'][:5])}. " if c["new"] else "")
                + (f"No longer present: {', '.join(c['gone'][:5])}. " if c["gone"] else "")
                + ("Largest moves: " + "; ".join(f"{x['key']} {money(x['delta'], cur)}" for x in mv[:5]) + "." if mv else ""))
        return _resp(text.strip(), "compare", chart={"type": "bar", "title": f"Largest changes vs {c['label']}",
                                                     "labels": [x["key"] for x in mv],
                                                     "series": [{"label": "Change", "values": [x["delta"] for x in mv]}],
                                                     "format": "money", "diverging": True}, suggestions=sugg[3:])
    if _has(q, "action", "exception", "flag", "risk", "problem", "issue", "breach", "red flag", "attention"):
        ex = r.get("exceptions") or []
        if not ex:
            return _resp("Nothing breaches your rules in this file.", "exceptions", suggestions=sugg[:3])
        return _resp(f"{len(ex)} item(s) need action, led by {ex[0]['key']} ({ex[0]['reason']}).", "exceptions",
                     table={"columns": ["Item", "Reason", "Amount"],
                            "rows": [[x["key"], x["reason"], money(x["amount"], cur)] for x in ex[:15]]}, suggestions=sugg[:3])
    if bds and _has(q, "top", "largest", "biggest", "most", "who", "which", "rank", "show", "by "):
        b = next((b for b in bds if b["label"].lower() in q or b["dimension"].lower() in q), bds[0])
        rows = b["rows"][:n]
        text = f"Top {len(rows)} by {b['label']}: " + "; ".join(f"{x['key']} {money(x['amount'], cur)} ({x['share']:.0%})" for x in rows[:5]) + "."
        return _resp(text, "top", chart={"type": "bar", "title": f"Top {len(rows)} by {b['label']}",
                                         "labels": [x["key"] for x in rows],
                                         "series": [{"label": r.get("measure_label") or "Amount", "values": [x["amount"] for x in rows]}],
                                         "format": "money"}, suggestions=sugg[2:])
    for b in bds:
        for x in b["rows"]:
            if len(x["key"]) > 2 and x["key"].lower() in q:
                parts = [f"{x['key']}: {money(x['amount'], cur)} ({x['share']:.0%} of total, {x['count']} rows)"]
                if x.get("prior") is not None:
                    parts.append(f"was {money(x['prior'], cur)} last time")
                if x.get("flags"):
                    parts.append("flags: " + ", ".join(x["flags"]))
                chart = None
                if x.get("buckets"):
                    labels = {a["key"]: a["label"] for a in (r.get("aging") or {}).get("buckets", [])}
                    chart = {"type": "bar", "title": f"{x['key']} by bucket", "labels": [labels.get(k, k) for k in x["buckets"]],
                             "series": [{"label": "Amount", "values": list(x["buckets"].values())}], "format": "money"}
                return _resp("; ".join(parts) + ".", "lookup", chart=chart, suggestions=sugg[:3])
    return _resp("I can summarise this report, rank the top items, show the aging, compare with the previous file or "
                 "list what needs action. Try one of these:", "help", suggestions=sugg)


REC_SUGGESTIONS = ["Summarise the reconciliation", "What makes up the difference?", "Show outstanding payments",
                   "What is in the bank but not the GL?", "How were lines matched?"]


def _rec(q: str, r: dict) -> dict:
    """Answers for a bank reconciliation."""
    cur = r["workspace"]["currency"]
    if r.get("missing"):
        return _resp(r["narrative"]["headline"] + " Upload it to reconcile.", "help", suggestions=[])
    st, ub, ug = r["statement"], r["unmatched_bank"], r["unmatched_gl"]
    sugg = REC_SUGGESTIONS

    def items_table(items):
        return {"columns": ["Date", "Description", "Amount", "Category"],
                "rows": [[x["date"], x["description"], money(x["amount"], cur), x["category"]] for x in items[:20]]}

    if _has(q, "difference", "unexplained", "doesn't tie", "not tie", "off by", "transpos", "why"):
        tp = [x for x in ub + ug if x["category_key"] == "transposition"]
        text = f"The unexplained difference is {money(st['difference'] or 0, cur)}."
        if tp:
            text += " It looks like a transposition: " + "; ".join(f"{x['id']} {x['description']} ({x['note']})" for x in tp) + "."
        inv = [x for x in ug if x["category_key"] == "investigate"]
        if inv:
            text += f" Also investigate {len(inv)} GL item(s) with no bank match."
        return _resp(text, "difference", table=items_table(tp + inv) if tp or inv else None, suggestions=sugg[2:])
    if _has(q, "outstanding", "cheque", "check", "uncleared", "not cleared"):
        op = [x for x in ug if x["category_key"] == "outstanding_payment"]
        return _resp(f"{len(op)} outstanding payment(s) totalling {money(st['less_outstanding_payments'], cur)}.",
                     "outstanding", table=items_table(op), suggestions=sugg[:2])
    if _has(q, "transit", "deposit"):
        dt = [x for x in ug if x["category_key"] == "deposit_in_transit"]
        return _resp(f"{len(dt)} deposit(s) in transit totalling {money(st['add_deposits_in_transit'], cur)}.",
                     "transit", table=items_table(dt), suggestions=sugg[:2])
    if _has(q, "bank but not", "not in the gl", "not in gl", "fee", "charge", "interest", "unrecorded", "book"):
        return _resp(f"{len(ub)} bank line(s) are not in the GL: {money(st['add_bank_credits_not_in_gl'], cur)} of credits "
                     f"and {money(st['less_bank_charges_not_in_gl'], cur)} of charges to book.", "bank_only",
                     table=items_table(ub), suggestions=sugg[:2])
    if _has(q, "match", "rule", "how"):
        k = r["rec_kpis"]
        labels = {"exact": "Amount + reference", "amount_date": "Amount + date", "many_to_one": "Batched deposits",
                  "fuzzy": "Description"}
        by = k["by_rule"]
        return _resp(f"{k['matched_count']} lines matched automatically ({k['match_rate']:.0%}). "
                     + "; ".join(f"{labels.get(a, a)}: {n}" for a, n in by.items()) + ".", "matching",
                     chart={"type": "bar", "title": "Matches by rule", "labels": [labels.get(a, a) for a in by],
                            "series": [{"label": "Matches", "values": list(by.values())}], "format": "count"},
                     suggestions=sugg[:2])
    if _has(q, "summar", "overview", "status", "ready", "tell me", "how are", "how is"):
        return _resp(" ".join([r["narrative"]["headline"], *[b["text"] for b in r["narrative"]["bullets"][:4]]]),
                     "summary", suggestions=sugg[1:4])
    return _resp("I can explain the difference, list outstanding payments, deposits in transit, bank items not in the "
                 "GL, or how lines were matched.", "help", suggestions=sugg)


def _kpi_text(k: dict, cur: str) -> str:
    v, f = k.get("value"), k.get("format")
    if v is None:
        return "–"
    if f == "pct":
        return f"{v:.1%}"
    if f in ("count", "number"):
        return f"{v:,.0f}"
    if f == "days":
        return f"{v:,.0f} days"
    return money(v, cur)


def answer_offline(question: str, report: dict) -> dict:
    q = " ".join(question.lower().split())
    if not q:
        return _resp("Ask me anything about this report.", "help",
                     suggestions=SUB_SUGGESTIONS.get(report.get("kind"), LEDGER_SUGGESTIONS))
    kind = report.get("kind")
    if kind == "custom":
        out = _custom(q, report)
    elif kind == "bank_rec":
        out = _rec(q, report)
    else:
        out = _subledger(q, report) if kind in ("ar", "ap") else _ledger(q, report)
    if not out["suggestions"]:
        out["suggestions"] = (SUB_SUGGESTIONS.get(report.get("kind")) or LEDGER_SUGGESTIONS)[:3]
    return out


def _facts(report: dict) -> dict:
    keep = {"period": report["period_label"], "headline": report["narrative"]["headline"],
            "commentary": [b["text"] for b in report["narrative"]["bullets"]],
            "kpis": {k["label"]: k["value"] for k in report["kpis"]}, "kpi_prior": {k["label"]: k.get("prior") for k in report["kpis"]}}
    if report.get("kind") == "bank_rec":
        keep["statement"] = report.get("statement")
        keep["unmatched"] = [{x["description"]: x["amount"]} for x in (report.get("unmatched_bank") or [])
                             + (report.get("unmatched_gl") or [])][:20]
    elif report.get("kind") == "custom":
        keep["breakdowns"] = {b["label"]: {x["key"]: x["amount"] for x in b["rows"][:10]} for b in report.get("breakdowns") or []}
        if report.get("aging"):
            keep["aging"] = {a["label"]: a["amount"] for a in report["aging"]["buckets"]}
        keep["exceptions"] = [{x["key"]: x["amount"]} for x in (report.get("exceptions") or [])[:10]]
    elif report.get("kind") not in ("ar", "ap"):
        keep["flux"] = [{"account": a["name"], "actual": a["current"], "change": a["var"], "vs_budget": a["bud_var"]}
                        for a in report["flux"]["items"][:8]]
        keep["bridge"] = [{s["label"]: s["value"]} for s in report["bridge"]]
    else:
        keep["aging"] = {a["label"]: a["amount"] for a in report["aging"]}
        keep["top"] = [{p["name"]: p["open"]} for p in report["counterparties"][:8]]
    return keep


SYSTEM = ("You are CloseLoop, a finance analyst assistant for a month-end close team. Answer in 2-5 short sentences, "
          "plain business English, no headings. Use ONLY the numbers given in FACTS and VERIFIED_ANSWER; never estimate, "
          "round differently or invent figures. If the facts do not answer the question, say so.")


def ask(question: str, report: dict, provider=None) -> dict:
    base = answer_offline(question, report)
    if provider is None or base["intent"] == "help":
        return base
    facts = _facts(report)
    grounding = {"facts": facts, "verified": base["answer"], "table": base["table"], "chart": base["chart"]}
    msgs = [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"QUESTION: {question}\n\nVERIFIED_ANSWER: {base['answer']}\n\nFACTS: {json.dumps(facts, default=str)[:6000]}"}]
    try:
        text = provider.complete(msgs, max_tokens=350)
    except LLMError as exc:
        return {**base, "llm_error": str(exc)}
    bad = verify_numbers(text, grounding)
    if bad or not text:
        return {**base, "llm_error": f"AI draft contained figures not found in the data ({', '.join(bad[:3])}); showing the verified answer."}
    return {**base, "answer": text, "source": provider.name, "verified": True}


# --------------------------------------------------------------------------- long-form memo


def _memo_custom(r: dict) -> str:
    cur = r["workspace"]["currency"]
    out = [f"# {r.get('title') or r['workspace']['name']} — {r['period_label']}", "", f"**{r['narrative']['headline']}**", "",
           "## Key figures", "| Measure | Value |", "|---|---:|", *[f"| {k['label']} | {_kpi_text(k, cur)} |" for k in r["kpis"]],
           "", "## Insights", *[f"- {b['text']}" for b in r["narrative"]["bullets"]]]
    for b in (r.get("breakdowns") or [])[:2]:
        out += ["", f"## By {b['label']}", f"| {b['label']} | Amount | Share |", "|---|---:|---:|",
                *[f"| {x['key']} | {money(x['amount'], cur)} | {x['share']:.0%} |" for x in b["rows"][:10]]]
    ex = r.get("exceptions") or []
    if ex:
        out += ["", "## Needs action", *[f"{i + 1}. **{x['key']}**: {x['reason']} ({money(x['amount'], cur)})"
                                         for i, x in enumerate(ex[:10])]]
    q = [c for c in r.get("checks", []) if c["status"] in ("warn", "fail")]
    if q:
        out += ["", "## Data checks", *[f"- {c['label']}: {c['detail']}" for c in q]]
    return "\n".join(out)


def _memo_rec(r: dict) -> str:
    cur = r["workspace"]["currency"]
    if r.get("missing"):
        return f"# {r['workspace']['company_name']} — {r['period_label']} bank reconciliation\n\n{r['narrative']['headline']}"
    st = r["statement"]

    def m(v):
        return "n/a" if v is None else money(v, cur)

    out = [f"# {r['workspace']['company_name']} — {r['period_label']} bank reconciliation", "",
           f"**{r['narrative']['headline']}**", "", "## Reconciliation", "| | Amount |", "|---|---:|",
           f"| Balance per bank statement | {m(st['bank_closing'])} |", f"| Add: deposits in transit | {m(st['add_deposits_in_transit'])} |",
           f"| Less: outstanding payments | {m(st['less_outstanding_payments'])} |", f"| **Adjusted bank balance** | **{m(st['adjusted_bank'])}** |",
           f"| Balance per general ledger | {m(st['gl_closing'])} |", f"| Add: bank credits not in GL | {m(st['add_bank_credits_not_in_gl'])} |",
           f"| Less: bank charges not in GL | {m(st['less_bank_charges_not_in_gl'])} |", f"| **Adjusted GL balance** | **{m(st['adjusted_gl'])}** |",
           f"| **Unexplained difference** | **{m(st['difference'])}** |", "", "## Commentary",
           *[f"- {b['text']}" for b in r["narrative"]["bullets"]]]
    items = r["unmatched_bank"] + r["unmatched_gl"]
    if items:
        out += ["", "## Reconciling items", "| Date | Description | Amount | Category |", "|---|---|---:|---|",
                *[f"| {x['date']} | {x['description']} | {money(x['amount'], cur)} | {x['category']} |" for x in items]]
    return "\n".join(out)


def _memo_collections(r: dict) -> str:
    cur = r["workspace"]["currency"]
    co = r["workspace"]["company_name"]
    has_cd = any(w.get("credits") or w.get("deductions") for w in r.get("leaderboard", []))
    out = [f"# {co} — collections contest, {r['period_label']}", "",
           f"**{r['narrative']['headline']}**", "",
           *[f"- {b['text']}" for b in r["narrative"]["bullets"]], "",
           "## Leaderboard", "| Rank | Analyst | Collected | From current | From past due |"
           + (" | Credits | Deductions |" if has_cd else " |"),
           "|---:|---|---:|---:|---:|" + ("---:|---:|" if has_cd else "")]
    for w in r.get("leaderboard", []):
        row = (f"| {w['rank']} | {w['analyst']} | {money(w['collected'], cur)} | "
               f"{money(w['collected_current'], cur)} | {money(w['collected_pastdue'], cur)} |")
        if has_cd:
            row += f" {money(w.get('credits', 0.0), cur)} | {money(w.get('deductions', 0.0), cur)} |"
        out.append(row)
    wow = [w for w in r.get("wow", []) if w.get("this_week") or w.get("last_week")]
    if wow:
        out += ["", "## Week on week", "| Analyst | This week | Last week | Change |", "|---|---:|---:|---:|",
                *[f"| {w['analyst']} | {money(w['this_week'], cur)} | {money(w['last_week'], cur)} | "
                  f"{money(w['delta'], cur)} |" for w in wow]]
    return "\n".join(out)


def memo_offline(r: dict) -> str:
    if r.get("kind") == "custom":
        return _memo_custom(r)
    if r.get("kind") == "bank_rec":
        return _memo_rec(r)
    if r.get("kind") == "collections":
        return _memo_collections(r)
    cur = r["workspace"]["currency"]
    co = r["workspace"]["company_name"]
    out = [f"# {co} — {r['period_label']} {'month-end report' if r.get('kind') not in ('ar', 'ap') else r['vocab']['title'].lower() + ' review'}",
           "", f"**{r['narrative']['headline']}**", ""]
    actions: list[str] = []
    if r.get("kind") in ("ar", "ap"):
        v, t = r["vocab"], r["totals"]
        out += ["## Position", *[f"- {b['text']}" for b in r["narrative"]["bullets"]], "", "## Aging",
                *[f"- {a['label']}: {money(a['amount'], cur)} ({a['count']} items)" for a in r["aging"]], "",
                f"## {v['parties']} to watch"]
        for p in [p for p in r["counterparties"] if p["risk_level"] != "low"][:8]:
            out.append(f"- **{p['name']}** — {money(p['open'], cur)} open, {money(p['overdue'], cur)} overdue, risk {p['risk']}"
                       + (f". Note: {p['note']['text']}" if p["note"].get("text") else ""))
            if p["risk_level"] == "high" and not p["note"].get("text"):
                actions.append(f"Agree an action for {p['name']} ({money(p['overdue'], cur)} overdue)" if r["kind"] == "ar"
                               else f"Confirm payment plan with {p['name']}")
        if r["kind"] == "ar" and r.get("allowance"):
            actions.append(f"Review the suggested bad-debt allowance of {money(r['allowance']['total'], cur)}")
        if r["duplicates"]:
            actions.append(f"Hold {len(r['duplicates'])} potential duplicate bill(s) from the next payment run")
        if t["overdue"] and r["kind"] == "ar":
            actions.append("Send reminders for all items more than 30 days overdue")
    else:
        m = r["metrics"]["current"]
        out += ["## Performance", *[f"- {b['text']}" for b in r["narrative"]["bullets"] if b["topic"] in ("revenue", "margin", "opex", "ebitda", "net_income")], ""]
        out += ["## Key P&L lines", "| Line | Actual | Prior | Budget |", "|---|---:|---:|---:|"]
        for row in r["pnl"]:
            if row["kind"] in ("line", "total", "grand", "subtotal") and row["level"] == 0:
                out.append(f"| {row['label']} | {_fmt(row['key'], row['current'], cur)} | {_fmt(row['key'], row['prior'], cur)} | "
                           f"{_fmt(row['key'], row['budget'], cur)} |")
        out += ["", "## Variances requiring attention"]
        for a in r["flux"]["items"][:8]:
            note = a["note"].get("text")
            out.append(f"- **{a['name']}** ({a['code']}): {money(a['current'], cur)}, "
                       f"{'+' if (a['var'] or 0) >= 0 else '-'}{money(abs(a['var'] or 0), cur)} vs prior. "
                       + (f"_{note}_" if note else "**Explanation outstanding.**"))
        open_flux = [a for a in r["flux"]["items"] if not a["note"].get("text")]
        if open_flux:
            actions.append(f"Obtain explanations for {len(open_flux)} material variance(s) from budget owners")
        if r["anomalies"]:
            out += ["", "## Anomalies"]
            for a in r["anomalies"][:6]:
                out.append(f"- {a['name']}: {a['anomaly']['message']}")
                if a["anomaly"]["type"] == "dropped":
                    actions.append(f"Confirm whether an accrual is missing for {a['name']}")
        fc = r["forecast"]
        if fc["lines"]:
            out += ["", "## Outlook", *[f"- {x['label']} for {fc['period_label']}: {money(x['trend'], cur)} on trend" for x in fc["lines"][:3]]]
            if fc.get("cash") and fc["cash"].get("runway_months"):
                out.append(f"- Cash {money(m.get('cash'), cur)}; about {fc['cash']['runway_months']:.0f} months of runway at recent burn")
        failing = [c for c in r["checks"] if c["status"] == "fail"]
        for c in failing:
            actions.append(f"Resolve failing check: {c['label']}")
    sc = r["score"]
    out += ["", "## Close status", f"Close confidence **{sc['value']}/100** — {sc['grade']}.",
            *[f"- {c['label']}: {round(c['score'] * 100)}%" for c in sc["components"]]]
    todo = [c["label"] for c in r["checklist"] if not c["done"]]
    actions += [f"Complete checklist: {t}" for t in todo[:3]]
    if actions:
        out += ["", "## Recommended actions", *[f"{i + 1}. {a}" for i, a in enumerate(actions)]]
    return "\n".join(out)


def memo(report: dict, provider=None) -> dict:
    base = memo_offline(report)
    if provider is None:
        return {"markdown": base, "source": "closeloop-offline"}
    msgs = [{"role": "system", "content": "You are a finance director writing a month-end memo for the leadership team. "
                                          "Rewrite the DRAFT into a crisp, well-structured memo in Markdown with the same sections. "
                                          "Keep every figure exactly as written; add no new numbers."},
            {"role": "user", "content": f"DRAFT:\n{base}"}]
    try:
        text = provider.complete(msgs, max_tokens=1200)
    except LLMError as exc:
        return {"markdown": base, "source": "closeloop-offline", "llm_error": str(exc)}
    bad = verify_numbers(text, {"draft": base, "facts": _facts(report)})
    if bad:
        return {"markdown": base, "source": "closeloop-offline",
                "llm_error": f"AI rewrite introduced unverified figures ({', '.join(bad[:3])}); showing the verified memo."}
    return {"markdown": text, "source": provider.name, "verified": True}
