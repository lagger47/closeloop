"""Synthetic demo data for CloseLoop AR.

Everything here is fabricated for a fictional company — no real customers, people or balances. It produces a
*global AR report* in the layout the real tool ingests (one row per open item, many dimensions) over a run
of daily snapshots, plus an *analyst mapping* file (customer -> credit/dispute analyst). The AR engine joins
the two and derives collections and deduction resolutions from the day-on-day drop in open balances.
"""

from __future__ import annotations

import random
from datetime import date as _date
from datetime import timedelta as _timedelta
from pathlib import Path

import pandas as pd

COMPANY = "Halcyon Cloud Software (demo)"
CURRENCY = "USD"

# The columns of the global AR report, in the HeadMap order (a representative subset of the full ~71).
AR_COLUMNS = [
    "ERP System", "Region", "Country", "Responsible AR Person", "BU Split", "Product Group",
    "Plant", "Company Code", "Account", "Name 1", "Customer Group (Global Level)",
    "Document Number", "Document Type", "Document Type Name", "Net Due Date",
    "Overdue / Current-Future", "Aging Bucket", "Amount in USD", "Debit/Credit Ind.",
    "Category of Deductions", "Teams Responsible for Action", "Portfolio Finance Leader",
    "Collection Status",
]

# Free-text collector statuses. The first group are promises to pay (PTP) the app detects; the
# rest are ordinary non-promise notes, so detection has to be more than "any status present".
_PTP_STATUSES = ["Set to Pay", "SET TO PAY", "Promise to pay", "PTP - following up",
                 "Customer committed to pay", "Payment arranged", "Will pay this week"]
_OTHER_STATUSES = ["", "", "", "Dunning letter sent", "Awaiting remittance advice",
                   "Disputed - with customer", "No response", "Escalated to manager"]

DOC_TYPE_NAME = {"DR": "Invoice", "RV": "Billing doc", "DB": "Debit memo",
                 "DG": "Credit memo", "DA": "Deduction / dispute", "DZ": "Payment"}

REGIONS = {
    "North America": ("USA", ["Dallas TX", "Columbus OH", "Fremont CA"], "Dana Whitfield"),
    "EMEA": ("Germany", ["Hamburg", "Rotterdam", "Milan"], "Henrik Sauer"),
    "LATAM": ("Mexico", ["Monterrey", "Sao Paulo"], "Lucia Ferreira"),
    "APAC": ("Singapore", ["Singapore", "Osaka", "Pune"], "Wei Tan"),
}
BUS = ["Cloud Platform", "Data Services", "Security", "Devices"]
PRODUCT_GROUPS = ["Subscriptions", "Professional Services", "Hardware", "Support"]
CUSTOMER_GROUPS = ["Enterprise", "Mid-market", "Public sector", "Channel"]

# name, region, scale, daily collection weights across the business days (the demo story).
_ANALYSTS = [
    ("Priya Natarajan", "APAC", 5200, [5, 5, 4, 5, 5, 4, 5, 5, 5, 6]),
    ("Marcus Webb", "North America", 6400, [1, 1, 2, 2, 3, 4, 5, 6, 7, 8]),
    ("Sofia Lindqvist", "EMEA", 4800, [3, 4, 3, 4, 3, 4, 3, 4, 4, 4]),
    ("Elena Duarte", "LATAM", 4600, [4, 3, 4, 3, 4, 3, 3, 4, 4, 5]),
    ("Tom Okafor", "North America", 6000, [6, 6, 5, 4, 3, 2, 1, 1, 0, 0]),
    ("Raj Malhotra", "EMEA", 3400, [2, 2, 2, 2, 2, 2, 2, 2, 2, 2]),
    ("Grace Kim", "APAC", 4400, [3, 3, 4, 4, 3, 3, 4, 4, 5, 5]),
    ("Diego Santos", "LATAM", 3800, [2, 3, 3, 3, 4, 4, 3, 3, 4, 4]),
]
_DISPUTE_ANALYSTS = ["Nadia Haddad", "Owen Price", "Mei Lin", "Carlos Vega"]

_CUSTOMERS = [
    "Brightwater Logistics", "Quarry Stone Ltd", "Orchid Hospitality", "Granite Peak Mining",
    "Silverline Rail", "Summit Outdoor", "Hollow Pine Furniture", "Foxglove Cosmetics",
    "Redwood Media", "Jadeport Shipping", "Vantage Telecom", "Juniper Health Partners",
    "Opal Dental Group", "Thistle Textiles", "Ember Robotics", "Cobalt Health Partners",
    "Larkspur Hotels", "Northwind Retail Group", "Atlas Manufacturing", "Upland Wineries",
    "Cedar Point Foods", "Marigold Pharma", "Ironwood Energy", "Bluepeak Software",
]
_DEDUCTION_REASONS = ["Pricing discrepancy", "Short shipment", "Damaged goods", "Promotional allowance",
                      "Duplicate billing", "Tax dispute"]


def _profiles(seed: int) -> dict[str, dict]:
    """Stable per-customer attributes (region, plant, BU, analysts, …)."""
    rng = random.Random(seed * 31 + 7)
    region_names = list(REGIONS)
    region_seen: dict[str, int] = {}
    out: dict[str, dict] = {}
    for i, name in enumerate(_CUSTOMERS):
        cust_no = str(19_000_000 + (i + 1) * 137)
        region = region_names[i % len(region_names)]
        country, plants, leader = REGIONS[region]
        # spread customers across the credit analysts who own this region (round-robin within the region)
        in_region = [a for a in _ANALYSTS if a[1] == region] or _ANALYSTS
        seen = region_seen.get(region, 0)
        region_seen[region] = seen + 1
        analyst = in_region[seen % len(in_region)]
        out[cust_no] = {
            "customer_no": cust_no, "customer": name, "region": region, "country": country,
            "plant": rng.choice(plants), "bu": rng.choice(BUS), "product_group": rng.choice(PRODUCT_GROUPS),
            "customer_group": rng.choice(CUSTOMER_GROUPS), "leader": leader,
            "credit_analyst": analyst[0], "dispute_analyst": _DISPUTE_ANALYSTS[i % len(_DISPUTE_ANALYSTS)],
            "team": f"{region} Collections", "scale": analyst[2], "weights": analyst[3],
        }
    return out


def _business_days(end: _date, n: int) -> list[_date]:
    days: list[_date] = []
    d = end
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= _timedelta(days=1)
    return list(reversed(days))


def generate_ar(seed: int = 5, days: int = 10, end: str = "2026-12-11") -> list[tuple[str, pd.DataFrame]]:
    """Daily global-AR-report snapshots. Forward-simulated so the engine can diff day-on-day."""
    rng = random.Random(seed)
    profiles = _profiles(seed)
    by_customer = list(profiles.values())
    biz = _business_days(_date.fromisoformat(end), days)
    doc = [50_000_001]
    book: list[dict] = []

    def aging_bucket(due: _date, as_of: _date) -> tuple[str, str]:
        delta = (as_of - due).days
        if delta < 0:
            return "Current", "Current-Future"
        for lo, hi, label in ((0, 30, "1-30"), (31, 60, "31-60"), (61, 90, "61-90"), (91, 120, "91-120")):
            if lo <= delta <= hi:
                return label, "Overdue"
        return "120+", "Overdue"

    def bill(p: dict, as_of: _date, past: bool | None = None, doc_type: str = "DR",
             amount: float | None = None, reason: str | None = None) -> None:
        if past is None:
            past = rng.random() < 0.5
        if amount is None:
            amount = round(rng.uniform(3_000, 48_000), 2)
        due = as_of - _timedelta(days=rng.randint(5, 115)) if past else as_of + _timedelta(days=rng.randint(6, 45))
        # A collector note: overdue invoices often carry a promise to pay (and a few not-yet-due ones,
        # where the customer has already committed a pay date); disputes read "Disputed".
        if doc_type == "DA":
            status = "Disputed - with customer"
        elif doc_type in ("DR", "RV", "DB") and rng.random() < (0.38 if past else 0.10):
            status = rng.choice(_PTP_STATUSES)
        else:
            status = rng.choice(_OTHER_STATUSES)
        book.append({
            "ERP System": "SAP S/4", "Region": p["region"], "Country": p["country"],
            "Responsible AR Person": p["credit_analyst"], "BU Split": p["bu"],
            "Product Group": p["product_group"], "Plant": p["plant"], "Company Code": "1000",
            "Account": p["customer_no"], "Name 1": p["customer"],
            "Customer Group (Global Level)": p["customer_group"], "Document Number": str(doc[0]),
            "Document Type": doc_type, "Document Type Name": DOC_TYPE_NAME.get(doc_type, doc_type),
            "_due": due, "Amount in USD": amount, "Debit/Credit Ind.": "H" if amount < 0 else "S",
            "Category of Deductions": reason or "", "Teams Responsible for Action": p["team"],
            "Portfolio Finance Leader": p["leader"], "_status": status, "_cust": p["customer_no"],
            "_scale": p["scale"], "_weights": p["weights"],
        })
        doc[0] += 1

    # Opening book.
    for p in by_customer:
        for _ in range(rng.randint(8, 13)):
            bill(p, biz[0], doc_type=rng.choice(["DR", "DR", "RV"]))
        if rng.random() < 0.6:
            bill(p, biz[0], past=False, doc_type="DG", amount=-round(rng.uniform(1_500, 9_000), 2))
        if rng.random() < 0.7:
            bill(p, biz[0], past=True, doc_type="DA", amount=-round(rng.uniform(800, 6_000), 2),
                 reason=rng.choice(_DEDUCTION_REASONS))

    def collect(p: dict, target: float, day: _date) -> None:
        if target <= 0:
            return
        mine = [v for v in book if v["_cust"] == p["customer_no"] and v["Document Type"] in ("DR", "RV", "DB")]
        overdue = [v for v in mine if v["_due"] < day]
        current = [v for v in mine if v["_due"] >= day]
        rng.shuffle(overdue)
        rng.shuffle(current)
        got = 0.0
        for bucket, share in ((overdue, 0.6), (current, 1.0)):
            cap = target * share
            for v in bucket:
                if got >= cap:
                    break
                book.remove(v)
                got += v["Amount in USD"]

    def resolve_deduction(p: dict) -> None:
        mine = [v for v in book if v["_cust"] == p["customer_no"] and v["Document Type"] == "DA"]
        if mine:
            book.remove(rng.choice(mine))

    snapshots: list[tuple[str, pd.DataFrame]] = []
    for i, day in enumerate(biz):
        if i > 0:
            for p in by_customer:
                collect(p, p["scale"] * p["weights"][i % len(p["weights"])], day)
                if rng.random() < 0.4:
                    resolve_deduction(p)
            for p in by_customer:
                for _ in range(rng.randint(1, 2)):
                    bill(p, day, past=rng.random() < 0.3, doc_type=rng.choice(["DR", "RV"]))
                if rng.random() < 0.25:
                    bill(p, day, past=True, doc_type="DA", amount=-round(rng.uniform(800, 6_000), 2),
                         reason=rng.choice(_DEDUCTION_REASONS))
        rows = []
        for v in book:
            bucket, flag = aging_bucket(v["_due"], day)
            rows.append({**{k: v[k] for k in v if not k.startswith("_")},
                         "Net Due Date": v["_due"].isoformat(), "Collection Status": v["_status"],
                         "Overdue / Current-Future": flag, "Aging Bucket": bucket})
        df = pd.DataFrame(rows, columns=AR_COLUMNS)
        snapshots.append((day.isoformat(), df))
    return snapshots


def generate_analyst_map(seed: int = 5) -> pd.DataFrame:
    """The customer -> analyst mapping file the user maintains (like HeadMap's analyst-mapping section)."""
    profiles = _profiles(seed)
    rows = []
    for p in profiles.values():
        first = p["credit_analyst"].split()[0].lower()
        rows.append({
            "Customer": p["customer_no"], "Customer Name": p["customer"], "Business Area": p["bu"],
            "Credit Analyst": p["credit_analyst"], "Dispute Analyst": p["dispute_analyst"],
            "Analyst Email": f"{first}@halcyon-demo.example",
        })
    return pd.DataFrame(rows, columns=["Customer", "Customer Name", "Business Area",
                                       "Credit Analyst", "Dispute Analyst", "Analyst Email"])


def write_ar_samples(out_dir: str | Path, **kw) -> list[Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for day, df in generate_ar(**kw):
        p = out / f"Global_AR_Report_{day}.csv"
        df.to_csv(p, index=False)
        paths.append(p)
    amap = out / "Analyst_Mapping.csv"
    generate_analyst_map(kw.get("seed", 5)).to_csv(amap, index=False)
    paths.append(amap)
    return paths


def write_all_samples(out_dir: str | Path) -> list[Path]:
    """Write every bundled sample file (daily global AR reports + the analyst mapping) into ``out_dir``."""
    return write_ar_samples(out_dir)
