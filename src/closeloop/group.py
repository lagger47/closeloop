"""Group snapshot: roll every workspace up into one view per currency.

Combines ledger metrics (revenue, EBITDA, cash) with the receivables and payables
forecasts into a four-week net cash outlook - the question a CFO asks first.
"""
from __future__ import annotations

from .narrative import money


def _metric(report: dict, key: str):
    return (report.get("metrics") or {}).get("current", {}).get(key)


def build_group(reports: list[dict]) -> list[dict]:
    """One block per currency. `reports` are full report dicts (ledger, ar or ap)."""
    by_cur: dict[str, dict] = {}
    for r in reports:
        if r.get("kind", "ledger") not in ("ledger", "ar", "ap"):
            continue  # report-builder outputs have no common measures to add up
        cur = r["workspace"]["currency"]
        g = by_cur.setdefault(cur, {
            "currency": cur, "entities": [], "revenue": 0.0, "ebitda": 0.0, "cash": 0.0, "has_ledger": False,
            "receivables": None, "receivables_overdue": None, "payables": None, "payables_overdue": None,
            "weeks": [{"label": f"Week {i + 1}", "start": None, "inflow": 0.0, "outflow": 0.0} for i in range(4)],
            "has_ar": False, "has_ap": False, "periods": set(),
        })
        g["entities"].append({"name": r["workspace"]["name"], "kind": r.get("kind", "ledger"), "period": r["period"],
                              "score": r["score"]["value"]})
        g["periods"].add(r["period"])
        kind = r.get("kind", "ledger")
        if kind == "ledger":
            g["has_ledger"] = True
            for k in ("revenue", "ebitda", "cash"):
                g[k] += _metric(r, k) or 0.0
            continue
        side = "receivables" if kind == "ar" else "payables"
        g["has_" + kind] = True
        g[side] = (g[side] or 0.0) + r["totals"]["open"]
        g[side + "_overdue"] = (g[side + "_overdue"] or 0.0) + r["totals"]["overdue"]
        for i, w in enumerate(r["forecast"]["weeks"][:4]):
            g["weeks"][i]["start"] = g["weeks"][i]["start"] or w["start"]
            g["weeks"][i]["inflow" if kind == "ar" else "outflow"] += w["amount"]

    out = []
    for g in by_cur.values():
        net = 0.0
        for w in g["weeks"]:
            w["net"] = w["inflow"] - w["outflow"]
            net += w["net"]
            w["cumulative"] = net
        g["net_4w"] = net if (g["has_ar"] or g["has_ap"]) else None
        g["ending_cash_4w"] = g["cash"] + net if g["has_ledger"] and g["net_4w"] is not None else None
        g["periods"] = sorted(g["periods"])
        g["headline"] = _headline(g)
        out.append(g)
    return sorted(out, key=lambda g: -len(g["entities"]))


def _headline(g: dict) -> str:
    cur, parts = g["currency"], []
    if g["has_ledger"]:
        parts.append(f"revenue {money(g['revenue'], cur)}, EBITDA {money(g['ebitda'], cur)}, cash {money(g['cash'], cur)}")
    if g["net_4w"] is not None:
        direction = "inflow" if g["net_4w"] >= 0 else "outflow"
        parts.append(f"net {direction} of {money(abs(g['net_4w']), cur)} expected over four weeks")
    if g["ending_cash_4w"] is not None:
        parts.append(f"cash heading to {money(g['ending_cash_4w'], cur)}")
    return ("Group: " + "; ".join(parts) + ".") if parts else "Group: no data yet."
