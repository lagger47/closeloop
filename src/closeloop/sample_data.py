"""Synthetic but realistic demo ledger for a fictional B2B SaaS company.

13 months of balanced trial balances with budget, seasonality, steady growth
and a few planted issues in the latest month (legal spike, event spend, a
missing accrual) so every feature of the report has something to show.
"""

from __future__ import annotations

import random
from datetime import date as _date
from datetime import timedelta as _timedelta
from pathlib import Path

import pandas as pd

from .engine import shift_period

COMPANY = "Halcyon Cloud Software (demo)"
START = "2025-11"
MONTHS = 13

# code, name, department, category-ish, base monthly (positive natural), growth, noise
PL_ACCOUNTS = [
    ("4000", "Subscription Revenue", "", "rev", 420_000, 0.030, 0.010),
    ("4100", "Professional Services Revenue", "", "rev", 38_000, 0.010, 0.120),
    ("5000", "Hosting & Infrastructure", "Engineering", "exp", 52_000, 0.028, 0.040),
    ("5100", "Customer Support Salaries", "Customer Success", "exp", 41_000, 0.015, 0.010),
    ("5200", "Payment Processing Fees", "G&A", "exp", 12_500, 0.030, 0.030),
    ("6000", "Salaries & Wages", "Engineering", "exp", 158_000, 0.012, 0.008),
    ("6001", "Salaries & Wages - Sales", "Sales & Marketing", "exp", 64_000, 0.015, 0.010),
    ("6010", "Employer Payroll Taxes", "G&A", "exp", 17_500, 0.012, 0.020),
    ("6020", "Employee Benefits", "G&A", "exp", 21_000, 0.010, 0.020),
    ("6030", "Sales Commissions", "Sales & Marketing", "exp", 23_000, 0.030, 0.090),
    ("6100", "Advertising & Paid Search", "Sales & Marketing", "exp", 36_000, 0.020, 0.080),
    ("6110", "Events & Sponsorships", "Sales & Marketing", "exp", 9_000, 0.000, 0.250),
    ("6200", "Software Subscriptions", "Engineering", "exp", 14_200, 0.010, 0.020),
    ("6300", "Office Rent", "G&A", "exp", 22_000, 0.000, 0.000),
    ("6310", "Utilities", "G&A", "exp", 2_100, 0.000, 0.100),
    ("6400", "Legal Fees", "G&A", "exp", 7_500, 0.000, 0.150),
    ("6410", "Audit & Accounting Fees", "G&A", "exp", 5_000, 0.000, 0.050),
    ("6500", "Travel & Meals", "Sales & Marketing", "exp", 8_800, 0.010, 0.180),
    ("6600", "Insurance", "G&A", "exp", 3_400, 0.000, 0.000),
    ("6700", "Depreciation Expense", "G&A", "exp", 6_200, 0.005, 0.000),
    ("8000", "Interest Income", "", "rev", 1_900, 0.000, 0.050),
    ("8100", "Interest Expense", "", "exp", 2_600, -0.005, 0.000),
    ("9000", "Income Tax Expense", "", "tax", 0, 0, 0),
]

BS_ACCOUNTS = [
    ("1000", "Operating Bank Account"), ("1010", "Savings - Money Market"), ("1100", "Accounts Receivable"),
    ("1200", "Prepaid Expenses"), ("1600", "Computer Equipment"), ("1610", "Accumulated Depreciation"),
    ("2000", "Accounts Payable"), ("2100", "Accrued Expenses"), ("2200", "Deferred Revenue"),
    ("2600", "Term Loan"), ("3000", "Common Stock"), ("3100", "Retained Earnings"),
]


def generate(seed: int = 7, start: str = START, months: int = MONTHS) -> pd.DataFrame:
    rng = random.Random(seed)
    rows = []
    cash, savings = 1_450_000.0, 2_000_000.0
    equipment, accum_dep = 410_000.0, -96_000.0
    loan = 350_000.0
    common = 4_200_000.0
    last = shift_period(start, months - 1)
    for i in range(months):
        p = shift_period(start, i)
        season = 1.0 + (0.04 if p.endswith(("-12", "-06")) else 0.0)
        pl_natural: dict[str, float] = {}
        pl_budget: dict[str, float] = {}
        for code, _name, _dept, kind, base, growth, noise in PL_ACCOUNTS:
            if kind == "tax":
                continue
            trend = base * (1 + growth) ** i
            val = trend * (1 + rng.gauss(0, noise)) * (season if kind == "rev" and code == "4000" else 1)
            plan_growth = growth + (0.004 if kind == "rev" else 0.0)
            budget = base * (1 + plan_growth) ** i * (1.02 if code in ("6100", "6110") else 1)
            if p == last:  # planted month-end stories
                if code == "6400":
                    val = 46_850.0  # litigation spike -> anomaly + flux
                if code == "6110":
                    val = 31_000.0  # annual conference
                if code == "5000":
                    val *= 1.12  # infra migration overlap
                if code == "6410":
                    val = 0.0  # audit accrual forgotten -> dropped-account anomaly
            pl_natural[code] = round(val, 2)
            pl_budget[code] = round(budget, -2)
        rev = sum(v for k, v in pl_natural.items() if _kind(k) == "rev")
        exp = sum(v for k, v in pl_natural.items() if _kind(k) == "exp")
        pretax = rev - exp
        tax = round(max(0.0, pretax) * 0.21, 2)
        pl_natural["9000"] = tax
        pl_budget["9000"] = round(max(0.0, sum(v for k, v in pl_budget.items() if _kind(k) == "rev")
                                       - sum(v for k, v in pl_budget.items() if _kind(k) == "exp")) * 0.21, -2)
        ni = pretax - tax

        # balance sheet roll-forward (natural signs)
        ar = rev * 1.35 * (1 + rng.gauss(0, 0.04))
        prepaid = 64_000 + rng.gauss(0, 4_000)
        ap = exp * 0.32 * (1 + rng.gauss(0, 0.06))
        accrued = 88_000 + rng.gauss(0, 6_000)
        deferred = pl_natural["4000"] * 2.1
        accum_dep -= pl_natural["6700"]
        if i % 4 == 0:
            equipment += 24_000
        loan -= 5_000
        cash += ni + pl_natural["6700"] + rng.gauss(-35_000, 9_000)

        # debit-positive TB
        for code, name, dept, kind, *_ in PL_ACCOUNTS:
            v = pl_natural[code]
            if code == "6410" and v == 0:
                continue  # account simply absent from the export
            sign = -1 if kind == "rev" else 1
            rows.append((p, code, name, dept, round(sign * v, 2), round(sign * pl_budget[code], 2)))
        bs = {"1000": cash, "1010": savings, "1100": ar, "1200": prepaid, "1600": equipment, "1610": accum_dep,
              "2000": -ap, "2100": -accrued, "2200": -deferred, "2600": -loan, "3000": -common}
        bs = {k: round(v, 2) for k, v in bs.items()}
        pl_tb = sum(r[4] for r in rows if r[0] == p)
        bs["3100"] = round(-(sum(bs.values()) + pl_tb), 2)  # retained earnings closes the TB
        for code, name in BS_ACCOUNTS:
            rows.append((p, code, name, "", bs[code], float("nan")))
    return pd.DataFrame(rows, columns=["period", "account_code", "account_name", "department", "amount", "budget"])


def _kind(code: str) -> str:
    for c, _n, _d, kind, *_ in PL_ACCOUNTS:
        if c == code:
            return kind
    return "bs"


def write_samples(out_dir: str | Path, seed: int = 7) -> tuple[Path, Path]:
    """Write the two files a new user would have: history (12 months with budget)
    and the newest month in a *different* export layout (debit/credit, no period column)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    df = generate(seed)
    periods = sorted(df["period"].unique())
    hist = df[df["period"] != periods[-1]].copy()
    hist.columns = ["Period", "GL Account", "Account Name", "Department", "Net Amount", "Budget"]
    hist_path = out / "history_with_budget.csv"
    hist.to_csv(hist_path, index=False)

    latest = df[df["period"] == periods[-1]].copy()
    latest["Debit"] = latest["amount"].clip(lower=0).round(2)
    latest["Credit"] = (-latest["amount"]).clip(lower=0).round(2)
    latest = latest.rename(columns={"account_code": "Account", "account_name": "Description",
                                    "department": "Cost Center", "budget": "Budget"})
    latest = latest[["Account", "Description", "Cost Center", "Debit", "Credit", "Budget"]]
    y, m = periods[-1].split("-")
    latest_path = out / f"TB_{y}-{m}.xlsx"
    with pd.ExcelWriter(latest_path, engine="openpyxl") as xw:
        title = pd.DataFrame([[f"{COMPANY} - Trial Balance"], [f"Period ending {periods[-1]}"], [""]])
        title.to_excel(xw, index=False, header=False, startrow=0)
        latest.to_excel(xw, index=False, startrow=3)
        pd.DataFrame([["Total", "", "", latest["Debit"].sum(), latest["Credit"].sum(), ""]]).to_excel(
            xw, index=False, header=False, startrow=4 + len(latest))
    return hist_path, latest_path


# --------------------------------------------------------------------------- AR / AP demo registers

CUSTOMERS = [
    ("Northwind Retail Group", 2.0, 0), ("Bluefin Logistics", 1.6, 2), ("Cobalt Health Partners", 1.4, 18),
    ("Juniper Foods Co.", 1.2, 4), ("Atlas Manufacturing", 1.8, 9), ("Meridian Bank", 2.4, 0),
    ("Orchid Hospitality", 0.9, 35), ("Pinecrest Schools", 0.7, 12), ("Quarry Stone Ltd", 0.6, 60),
    ("Redwood Media", 0.8, 6), ("Summit Outdoor", 1.0, 3), ("Tidewater Energy", 1.5, 22),
    ("Umbra Design Studio", 0.4, 45), ("Vantage Telecom", 1.9, 1), ("Willow Pharmacy", 0.5, 8),
    ("Keystone Insurance", 1.3, 0), ("Lumos Lighting", 0.6, 14), ("Harbor City Council", 1.1, 28),
]
VENDORS = [
    ("Amazon Web Services", 3.0, 30), ("Gusto Payroll Services", 0.8, 15), ("WeWork Offices", 1.6, 30),
    ("Salesforce", 1.2, 30), ("Delta Air Lines", 0.5, 30), ("Baker McKenzie LLP", 1.4, 45),
    ("Staples Business", 0.2, 30), ("Comcast Business", 0.3, 30), ("PwC Advisory", 1.1, 45),
    ("Snowflake", 0.9, 30), ("Zoom Video", 0.2, 30), ("Iron Mountain", 0.3, 30), ("Grainger Industrial", 0.4, 30),
    ("Hilton Hotels", 0.4, 30), ("LinkedIn Ads", 0.7, 30),
]


def generate_register(kind: str = "ar", seed: int = 11) -> pd.DataFrame:
    """Invoice/bill register (one row per document) with paid dates, Jan-Nov 2026.
    Companies, people and amounts are fictional demo data."""
    from datetime import date, timedelta

    rng = random.Random(seed)
    rows = []
    parties = CUSTOMERS if kind == "ar" else VENDORS
    n = 1000
    for i, (name, size, behaviour) in enumerate(parties):
        for m in range(1, 12):
            for _ in range(1 + (size > 1.5) + (rng.random() < 0.3)):
                d = date(2026, m, rng.randint(1, 28))
                terms = 30 if kind == "ap" else (45 if i % 5 == 0 else 30)
                if kind == "ap":
                    terms = behaviour
                amt = round(rng.lognormvariate(0, 0.35) * size * (9000 if kind == "ar" else 6000), 2)
                due = d + timedelta(days=terms)
                if kind == "ar":
                    late = max(-5, rng.gauss(behaviour, 4 + behaviour * 0.2))
                    if name == "Quarry Stone Ltd" and d >= date(2026, 6, 1):
                        late = 10_000  # distressed: stopped paying
                else:
                    late = rng.choice([-3, 0, 0, 0, 2, 5]) + (25 if name == "Baker McKenzie LLP" else 0)
                paid = due + timedelta(days=round(late)) if late < 5000 else None
                n += 1
                prefix = "INV" if kind == "ar" else "B"
                rows.append({"counterparty": name, "doc_no": f"{prefix}-{n}", "doc_date": d, "due_date": due,
                             "amount": amt, "paid_date": paid})
    if kind == "ap":  # planted duplicate: same bill keyed twice with a reformatted number
        src = next(r for r in rows if r["counterparty"] == "PwC Advisory" and r["doc_date"].month == 11)
        dup = dict(src, doc_no=src["doc_no"].replace("-", ""), doc_date=src["doc_date"] + timedelta(days=2))
        rows.append(dup)
    return pd.DataFrame(rows)


def register_snapshots(kind: str = "ar", seed: int = 11, months: tuple[str, ...] = (
        "2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11")) -> pd.DataFrame:
    """Month-end snapshots as a finance team would export them: documents raised by the as-of date."""
    from .subledger import DOC_COLUMNS, month_end

    reg = generate_register(kind, seed)
    frames = []
    for p in months:
        ao = month_end(p)
        snap = reg[reg["doc_date"] <= ao].copy()
        snap["paid_date"] = snap["paid_date"].map(lambda x, ao=ao: x if x is not None and x <= ao else None)
        snap = snap[snap["paid_date"].isna() | (snap["paid_date"].map(lambda x, ao=ao: x is not None and (ao - x).days <= 120))]
        snap["period"] = p
        snap["open_amount"] = float("nan")
        frames.append(snap[DOC_COLUMNS])
    return pd.concat(frames, ignore_index=True)


def write_register_sample(out_dir: str | Path, kind: str = "ar") -> Path:
    """Latest snapshot as an export a controller would actually send (Excel-ish headers)."""
    from .subledger import month_end

    reg = generate_register(kind)
    ao = month_end("2026-11")
    reg = reg[reg["doc_date"] <= ao].copy()
    reg["Open Amount"] = [0.0 if (p is not None and p <= ao) else a for p, a in zip(reg["paid_date"], reg["amount"], strict=True)]
    reg = reg[reg["Open Amount"] != 0]
    party = "Customer" if kind == "ar" else "Vendor"
    doc = "Invoice #" if kind == "ar" else "Bill No"
    out = pd.DataFrame({party: reg["counterparty"], doc: reg["doc_no"], "Invoice Date" if kind == "ar" else "Bill Date": reg["doc_date"],
                        "Due Date": reg["due_date"], "Amount": reg["amount"], "Open Amount": reg["Open Amount"]})
    path = Path(out_dir) / f"{'AR' if kind == 'ar' else 'AP'}_open_items_2026-11.csv"
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    out.to_csv(path, index=False)
    return path


def write_team_report_sample(out_dir: str | Path) -> Path:
    """A management P&L 'as the team built it' for October 2026: their own labels,
    numbers in thousands, expenses shown as negatives, a KPI row CloseLoop can't know."""
    from .engine import build_report

    r = build_report(generate(), "2026-10")
    m, pm, b = r["metrics"]["current"], r["metrics"]["prior"], r["metrics"]["budget"]
    legal = next(a for a in r["accounts"] if a["code"] == "6400")

    def k(x):
        return None if x is None else round(x / 1000, 1)

    lines = [
        ("Net Sales", "revenue", 1), ("Cost of Sales", "cogs", -1), ("Gross Profit", "gross_profit", 1),
        ("Gross margin %", "gross_margin", 0), (None, None, 0), ("Overheads", None, 0),
        ("Staff costs", "opex_payroll", -1), ("Marketing", "opex_marketing", -1), ("IT & software", "opex_software", -1),
        ("Premises", "opex_facilities", -1), ("Legal & professional", "opex_professional", -1), ("Travel", "opex_travel", -1),
        ("Admin", "opex_general", -1), ("Total overheads", "opex", -1), (None, None, 0), ("EBITDA", "ebitda", 1),
        ("of which: 6400 Legal Fees", "6400", -1), ("Net profit", "net_income", 1), ("Customer NPS", None, 1),
    ]
    rows = [["Halcyon Cloud Software - Management Accounts"], ["October 2026 (USD '000)"], []]
    rows.append(["", "Oct-26 Actual", "Sep-26", "Var", "Budget", "Var vs Bud"])
    for label, key, sign in lines:
        if label is None:
            rows.append([])
            continue
        if key is None and label != "Customer NPS":
            rows.append([label])
            continue
        if label == "Customer NPS":
            rows.append([label, 48, 51, -3, 50, -2])
            continue
        if key == "6400":
            c, p, bb = legal["current"], legal["prior"], legal["budget"]
        else:
            c, p, bb = m[key], pm[key], b[key]
        if key == "gross_margin":
            rows.append([label, round(c * 100, 1), round(p * 100, 1), round((c - p) * 100, 1), round(bb * 100, 1),
                         round((c - bb) * 100, 1)])
            continue
        s = sign or 1
        rows.append([label, k(c * s), k(p * s), k((c - p) * s), k(bb * s), k((c - bb) * s)])
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "Management_Accounts_Oct-26.xlsx"
    pd.DataFrame(rows).to_excel(path, index=False, header=False)
    return path


# --------------------------------------------------------------------------- bank reconciliation demo

BANK_CUSTOMERS = ["Northwind Retail Group", "Bluefin Logistics", "Cobalt Health Partners", "Juniper Foods Co.",
                  "Atlas Manufacturing", "Orchid Hospitality", "Pinecrest Schools", "Redwood Media",
                  "Summit Outdoor", "Tidewater Energy", "Willow Pharmacy", "Lumos Lighting"]
BANK_VENDORS = ["Brightline Office Supply", "Cloudrift Hosting", "Mapleleaf Facilities", "Quillstone Insurance",
                "Ridgeway Travel Co", "Tallowmere Software", "Fernhill Marketing", "Corvid Data Services",
                "Larkspur Cleaning", "Oakbridge Recruiting"]


def generate_bank_sample(seed: int = 11) -> tuple[bytes, bytes]:
    """November 2026 operating-account bank statement and GL cash detail for the demo company.

    Returns ``(bank_csv_bytes, gl_csv_bytes)``. Planted reconciling items: two outstanding cheques,
    a deposit in transit on 30 Nov, a batched deposit (one bank line = three GL receipts), a monthly
    bank fee and interest not in the GL, a reference-format difference (INV-1042 vs inv1042), card
    settlements that reach the bank three days after the GL, a legal retainer that only matches on
    description, and a 1,250.00 payment keyed in the GL as 1,520.00 (difference 270.00).
    All names are fictional."""
    from datetime import date, timedelta

    rng = random.Random(seed)
    opening = 1_450_000.00
    bank: list[tuple] = []  # (date, amount +in/-out, description, reference)
    gl: list[tuple] = []  # (date, amount debit+/credit-, memo, je ref)
    used: set[float] = set()

    def amt(lo: float, hi: float) -> float:
        while True:
            a = round(rng.uniform(lo, hi), 2)
            if a not in used and round(a * 100) % 100:
                used.add(a)
                return a

    def day(lo: int = 2, hi: int = 27) -> date:
        return date(2026, 11, rng.randint(lo, hi))

    # customer receipts by ACH, matched on invoice reference
    for i in range(48):
        d, a = day(), amt(1_800, 42_000)
        cust = BANK_CUSTOMERS[i % len(BANK_CUSTOMERS)]
        inv = f"INV-{1001 + i}"
        bank.append((d, a, f"ACH CREDIT {cust.upper()}", inv))
        gl.append((d, a, f"Receipt - {cust}", "inv1042" if inv == "INV-1042" else inv))
    # vendor payments: some carry the payment reference to the bank, some don't
    for i in range(34):
        d, a = day(), amt(450, 28_000)
        vend = BANK_VENDORS[i % len(BANK_VENDORS)]
        ref = f"PAY-{2001 + i}"
        bank.append((d, -a, f"ACH DEBIT {vend.upper()}", ref if i % 3 else ""))
        gl.append((d - timedelta(days=rng.choice([0, 0, 1])), -a, f"Payment - {vend}", ref))
    # card settlements land in the bank three days after the GL entry
    for i in range(20):
        d, a = day(1, 27), amt(3_000, 19_000)
        bank.append((d + timedelta(days=3), a, "CARD SETTLEMENT HALCYON MERCHANT SVCS", f"STL{88100 + i}"))
        gl.append((d, a, f"Card receipts batch {d:%d %b}", f"CARD-{d:%m%d}-{i}"))
    # payroll and a savings sweep
    for d, a in ((date(2026, 11, 13), amt(180_000, 200_000)), (date(2026, 11, 27), amt(180_000, 200_000))):
        bank.append((d, -a, "PAYROLL HALCYON CLOUD SOFTWARE", f"PR{d:%m%d}"))
        gl.append((d, -a, "Payroll net pay", f"PR{d:%m%d}"))
    sweep = amt(90_000, 110_000)
    bank.append((date(2026, 11, 16), -sweep, "TRANSFER TO SAVINGS 4471", ""))
    gl.append((date(2026, 11, 16), -sweep, "Transfer to money market", "TRF-1116"))
    # cheques: four clear (bank shows the zero-padded number), two are still outstanding
    for i, (issued, clears) in enumerate([(3, 9), (6, 12), (10, 17), (14, 23), (26, None), (28, None)]):
        a, no = amt(600, 9_500), 4501 + i
        vend = BANK_VENDORS[(i + 3) % len(BANK_VENDORS)]
        gl.append((date(2026, 11, issued), -a, f"Cheque {no} - {vend}", str(no)))
        if clears:
            bank.append((date(2026, 11, clears), -a, "CHEQUE PAID", f"{no:06d}"))
    # deposit in transit: banked after the cut-off
    gl.append((date(2026, 11, 30), 18_400.00, "Receipt - Meridian Schools Trust", "INV-1099"))
    # batched deposit: three customer cheques paid in together
    parts = [amt(2_000, 9_000) for _ in range(3)]
    for k, (cust, a) in enumerate(zip(("Harbor City Council", "Keystone Assurance", "Vantage Telecom"), parts,
                                      strict=True)):
        gl.append((date(2026, 11, 18 + (k == 2)), a, f"Cheque received - {cust}", f"RC-{301 + k}"))
    bank.append((date(2026, 11, 19), round(sum(parts), 2), "COUNTER DEPOSIT BRANCH 112", "DEP 0559"))
    # legal retainer: bank posts 8 days after the GL, no shared reference, description matches
    ret = amt(5_000, 6_000)
    gl.append((date(2026, 11, 5), -ret, "Kestrel Legal LLP retainer November", "JE-7781"))
    bank.append((date(2026, 11, 13), -ret, "KESTREL LEGAL LLP RETAINER", "KL112026"))
    # bank-only items
    bank.append((date(2026, 11, 30), -85.00, "MONTHLY ACCOUNT SERVICE FEE", ""))
    bank.append((date(2026, 11, 30), 412.37, "INTEREST PAID", ""))
    # transposition: paid 1,250.00, keyed in the GL as 1,520.00
    bank.append((date(2026, 11, 20), -1_250.00, "ACH DEBIT LARKSPUR CLEANING", "PAY-2101"))
    gl.append((date(2026, 11, 20), -1_520.00, "Payment - Larkspur Cleaning", "PAY-2101"))

    bank.sort(key=lambda r: r[0])
    gl.sort(key=lambda r: r[0])
    bal = opening
    b_rows = []
    for d, a, desc, ref in bank:
        bal = round(bal + a, 2)
        b_rows.append([d.strftime("%d/%m/%Y"), desc, ref, f"{-a:,.2f}" if a < 0 else "",
                       f"{a:,.2f}" if a > 0 else "", f"{bal:,.2f}"])
    b_df = pd.DataFrame(b_rows, columns=["Date", "Narrative", "Reference", "Money out", "Money in", "Balance"])
    head = f"{COMPANY} - Operating account ****4410\nStatement period: 01/11/2026 to 30/11/2026\n\n"
    bank_csv = (head + b_df.to_csv(index=False)).encode("utf-8")

    g_rows = [["2026-10-31", "OB", "Opening balance", f"{opening:.2f}", ""]]
    for d, a, memo, ref in gl:
        g_rows.append([d.isoformat(), ref, memo, f"{a:.2f}" if a > 0 else "", f"{-a:.2f}" if a < 0 else ""])
    g_df = pd.DataFrame(g_rows, columns=["Posting Date", "JE Ref", "Memo", "Debit", "Credit"])
    gl_csv = g_df.to_csv(index=False).encode("utf-8")
    return bank_csv, gl_csv


# --------------------------------------------------------------------------- Report Builder aging samples

AGING_COMPANY = "Halcyon Cloud Software (demo)"
AGING_REPS = ["Priya Natarajan", "Marcus Webb", "Elena Duarte", "Tom Okafor", "Sofia Lindqvist"]
AGING_REGIONS = ["North America", "EMEA", "APAC", "LATAM"]
AGING_CUSTOMERS = [
    "Northwind Retail Group", "Bluefin Logistics", "Cobalt Health Partners", "Atlas Manufacturing",
    "Meridian Bank", "Orchid Hospitality", "Pinecrest Schools", "Quarry Stone Ltd", "Redwood Media",
    "Summit Outdoor", "Tidewater Energy", "Umbra Design Studio", "Vantage Telecom", "Willow Pharmacy",
    "Keystone Insurance", "Lumos Lighting", "Harbor City Council", "Brightwater Logistics",
    "Oakridge Analytics", "Granite Peak Mining", "Silverline Rail", "Copperleaf Farms", "Ember Robotics",
    "Foxglove Cosmetics", "Glacier Water Co", "Hollow Pine Furniture", "Ironbark Construction",
    "Jadeport Shipping", "Kestrel Aviation", "Larkspur Hotels", "Marigold Bakeries", "Nimbus Software",
    "Opal Dental Group", "Paragon Legal LLP", "Quill & Ink Publishing", "Riverbend Clinics",
    "Saffron Restaurants", "Thistle Textiles", "Upland Wineries",
]
AGING_BUCKETS = ["Current", "1-30", "31-60", "61-90", "90+"]
# Planted month-end stories so the report has something to find.
AGING_PLANTED = {
    "slipped_90": "Quarry Stone Ltd",        # 61-90 in October rolls into 90+ in November
    "over_limit": "Brightwater Logistics",   # balance goes above its credit limit
    "new": "Juniper Health Partners",        # only in November
    "paid_off": "Oakridge Analytics",        # only in October, fully paid in November
}


def _aging_rows(seed: int) -> dict[str, dict]:
    """Per-customer October and November bucket amounts, rep, region and credit limit."""
    rng = random.Random(seed)
    rows: dict[str, dict] = {}
    for i, name in enumerate(AGING_CUSTOMERS):
        size = rng.choice([8_000, 15_000, 25_000, 40_000, 60_000])
        chronic = name in ("Orchid Hospitality", "Umbra Design Studio")  # old debt in both months
        months = {}
        for m in ("oct", "nov"):
            cur = round(size * rng.uniform(0.5, 1.0), 2)
            d30 = round(size * rng.uniform(0.0, 0.35), 2) if rng.random() < 0.7 else 0.0
            d60 = round(size * rng.uniform(0.0, 0.15), 2) if rng.random() < 0.3 else 0.0
            d90 = round(size * 0.2, 2) if chronic else 0.0
            d90p = round(size * (0.25 if m == "oct" else 0.3), 2) if chronic else 0.0
            months[m] = [cur, d30, d60, d90, d90p]
        rows[name] = {"rep": AGING_REPS[i % len(AGING_REPS)], "region": AGING_REGIONS[(i * 3) % 4],
                      "limit": float(round(size * 2.0, -3)), **months}
    q = rows["Quarry Stone Ltd"]
    q["limit"] = 60_000.0
    q["oct"], q["nov"] = [4_150.0, 6_300.0, 9_800.0, 22_150.0, 0.0], [0.0, 1_200.0, 0.0, 9_800.0, 22_150.0]
    b = rows["Brightwater Logistics"]
    b["limit"] = 50_000.0
    b["oct"], b["nov"] = [28_400.0, 9_600.0, 4_000.0, 0.0, 0.0], [38_750.0, 18_200.0, 4_300.0, 0.0, 0.0]
    rows["Oakridge Analytics"]["oct"] = [14_200.0, 9_500.0, 0.0, 0.0, 0.0]
    rows["Oakridge Analytics"]["nov"] = None
    rows["Juniper Health Partners"] = {"rep": "Elena Duarte", "region": "EMEA", "limit": 75_000.0,
                                       "oct": None, "nov": [31_500.0, 0.0, 0.0, 0.0, 0.0]}
    return rows


def _write_aging_summary(path: Path, title: str, as_at: str, rows: dict[str, dict], month: str) -> None:
    head = ["Customer", "Sales Rep", "Region", "Credit Limit", *AGING_BUCKETS, "Total"]
    body = []
    for name in sorted(rows):
        r = rows[name]
        if r[month] is not None:
            body.append([name, r["rep"], r["region"], r["limit"], *r[month], round(sum(r[month]), 2)])
    totals = ["TOTAL", None, None, None] + [round(sum(x[j] for x in body), 2) for j in range(4, len(head))]
    grid = [[title], [f"As at {as_at}"], [], head, *body, totals]
    pd.DataFrame(grid).to_excel(path, index=False, header=False)


def _write_open_invoices(path: Path, rows: dict[str, dict], seed: int) -> None:
    """Invoice-level file whose due dates reproduce the November bucket totals exactly."""
    from datetime import date, timedelta

    rng = random.Random(seed)
    as_of = date(2026, 11, 30)
    ranges = [(-29, 0), (1, 30), (31, 60), (61, 90), (91, 200)]
    out, n = [], 51000
    for name in sorted(rows):
        r = rows[name]
        if r["nov"] is None:
            continue
        for amount, (lo, hi) in zip(r["nov"], ranges, strict=True):
            if amount <= 0:
                continue
            parts = rng.randint(1, 3) if amount > 5_000 else 1
            cuts = sorted(rng.uniform(0.2, 0.8) for _ in range(parts - 1))
            pieces = [round(amount * (b - a), 2) for a, b in zip([0.0, *cuts], [*cuts, 1.0], strict=True)]
            pieces[-1] = round(amount - sum(pieces[:-1]), 2)
            for bal in pieces:
                n += 1
                terms = 45 if r["region"] == "EMEA" else 30
                due = as_of - timedelta(days=rng.randint(lo, hi))
                original = bal if rng.random() < 0.8 else round(bal * rng.uniform(1.1, 1.6), 2)
                out.append({"Customer": name, "Invoice No": f"INV-{n}",
                            "Invoice Date": due - timedelta(days=terms), "Due Date": due, "Amount": original,
                            "Balance": bal, "Terms": f"Net {terms}", "Region": r["region"]})
    df = pd.DataFrame(out)
    for c in ("Invoice Date", "Due Date"):
        df[c] = pd.to_datetime(df[c])
    df.to_excel(path, index=False)


def write_aging_samples(out_dir: str | Path, seed: int = 26) -> list[Path]:
    """Two months of a pre-bucketed customer aging summary plus an invoice-level open-items file.

    Planted stories (see ``AGING_PLANTED``): Quarry Stone Ltd slips into 90+, Brightwater Logistics goes
    over its 50,000 credit limit, Juniper Health Partners is new in November and Oakridge Analytics is
    paid off.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rows = _aging_rows(seed)
    title = f"{AGING_COMPANY} - Customer Aging Summary"
    oct_path, nov_path = out / "Customer_Aging_Oct-26.xlsx", out / "Customer_Aging_Nov-26.xlsx"
    _write_aging_summary(oct_path, title, "31 October 2026", rows, "oct")
    _write_aging_summary(nov_path, title, "30 November 2026", rows, "nov")
    inv_path = out / "Open_Invoices_Nov-26.xlsx"
    _write_open_invoices(inv_path, rows, seed)
    return [oct_path, nov_path, inv_path]


# --------------------------------------------------------------------------- collections contest

COLL_ANALYSTS = [
    # name, per-unit scale, daily collection weights across the business days (the contest story)
    ("Priya Natarajan", 5200, [5, 5, 4, 5, 5, 4, 5, 5, 5, 6]),   # steady leader, strong finish
    ("Marcus Webb", 6400, [1, 1, 2, 2, 3, 4, 5, 6, 7, 8]),       # climbs through the week
    ("Sofia Lindqvist", 4800, [3, 4, 3, 4, 3, 4, 3, 4, 4, 4]),   # steady mid
    ("Elena Duarte", 4600, [4, 3, 4, 3, 4, 3, 3, 4, 4, 5]),      # overdue focus, finishes well
    ("Tom Okafor", 6000, [6, 6, 5, 4, 3, 2, 1, 1, 0, 0]),        # fast start, goes quiet
    ("Raj Malhotra", 3400, [2, 2, 2, 2, 2, 2, 2, 2, 2, 2]),      # light but consistent
]
COLL_CUSTOMERS = [
    "Brightwater Logistics", "Quarry Stone Ltd", "Orchid Hospitality", "Granite Peak Mining",
    "Silverline Rail", "Summit Outdoor", "Hollow Pine Furniture", "Foxglove Cosmetics",
    "Redwood Media", "Jadeport Shipping", "Vantage Telecom", "Juniper Health Partners",
    "Opal Dental Group", "Thistle Textiles", "Ember Robotics", "Cobalt Health Partners",
    "Larkspur Hotels", "Northwind Retail Group", "Atlas Manufacturing", "Upland Wineries",
]


def _business_days(end: _date, n: int) -> list[_date]:
    days: list[_date] = []
    d = end
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= _timedelta(days=1)
    return list(reversed(days))


def generate_collections(seed: int = 5, days: int = 10, end: str = "2026-12-11") -> list[tuple[str, pd.DataFrame]]:
    """Daily SAP-style open-AR dumps (one row per still-open invoice) over ``days`` business days.

    Simulated forward: each analyst starts with an open book, new invoices are billed daily, and each
    day they pay down a crafted collection target (overdue first, then current). The contest engine then
    derives each analyst's daily collections from the day-on-day drop in open balances.
    """
    rng = random.Random(seed)
    biz = _business_days(_date.fromisoformat(end), days)
    doc = [19_000_001]
    open_inv: list[dict] = []

    def bill(analyst: str, as_of: _date, past: bool | None = None, doc_type: str = "DR",
             amount: float | None = None) -> None:
        if past is None:
            past = rng.random() < 0.5
        if amount is None:
            amount = round(rng.uniform(3_000, 48_000), 2)
        due = as_of - _timedelta(days=rng.randint(5, 110)) if past else as_of + _timedelta(days=rng.randint(6, 45))
        open_inv.append({
            "Company Code": "1000", "Document": str(doc[0]), "Document Type": doc_type,
            "Customer": rng.choice(COLL_CUSTOMERS), "Collections Analyst": analyst,
            "Net Due Date": due.isoformat(), "Open Amount": amount, "Currency": "USD"})
        doc[0] += 1

    # Opening book: a healthy spread of invoices per analyst as of the first snapshot.
    for analyst, _scale, _w in COLL_ANALYSTS:
        for _ in range(rng.randint(10, 14)):
            bill(analyst, biz[0])
        # A couple of open credit memos (DG) and a deduction/dispute (DA) that sit on the book.
        for _ in range(rng.randint(1, 2)):
            bill(analyst, biz[0], past=False, doc_type="DG", amount=-round(rng.uniform(1_500, 9_000), 2))
        bill(analyst, biz[0], past=True, doc_type="DA", amount=-round(rng.uniform(800, 5_000), 2))

    def collect(analyst: str, target: float, day: _date) -> None:
        if target <= 0:
            return
        # Only real invoices (DR) are collectible; credit memos and deductions stay on the book.
        mine = [v for v in open_inv if v["Collections Analyst"] == analyst and v["Document Type"] == "DR"]
        overdue = [v for v in mine if v["Net Due Date"] < day.isoformat()]
        current = [v for v in mine if v["Net Due Date"] >= day.isoformat()]
        rng.shuffle(overdue)
        rng.shuffle(current)
        got = 0.0
        # Chase overdue first (that is the point of the contest), then current, up to the target.
        for bucket, share in ((overdue, 0.6), (current, 1.0)):
            cap = target * share
            for v in bucket:
                if got >= cap:
                    break
                open_inv.remove(v)
                got += v["Open Amount"]

    snapshots: list[tuple[str, pd.DataFrame]] = []
    cols = ["Company Code", "Document", "Document Type", "Customer", "Collections Analyst",
            "Net Due Date", "Open Amount", "Currency"]
    def resolve_deduction(analyst: str) -> None:
        mine = [v for v in open_inv if v["Collections Analyst"] == analyst and v["Document Type"] == "DA"]
        if mine:
            open_inv.remove(rng.choice(mine))

    for i, day in enumerate(biz):
        if i > 0:
            # Collect against the existing book first (so every drop is visible to the diff),
            # settle the odd deduction, then bill a little new business for the day.
            for analyst, scale, weights in COLL_ANALYSTS:
                collect(analyst, scale * weights[i], day)
                if rng.random() < 0.4:
                    resolve_deduction(analyst)
            for analyst, _scale, _w in COLL_ANALYSTS:
                for _ in range(rng.randint(1, 2)):
                    bill(analyst, day, past=rng.random() < 0.3)
                if rng.random() < 0.3:  # occasionally raise a fresh deduction/dispute
                    bill(analyst, day, past=True, doc_type="DA", amount=-round(rng.uniform(800, 5_000), 2))
        df = pd.DataFrame([{k: v[k] for k in cols} for v in open_inv], columns=cols)
        snapshots.append((day.isoformat(), df))
    return snapshots


def write_collections_samples(out_dir: str | Path, **kw) -> list[Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for day, df in generate_collections(**kw):
        p = out / f"SAP_Open_AR_{day}.csv"
        df.to_csv(p, index=False)
        paths.append(p)
    return paths


def write_all_samples(out_dir: str | Path) -> list[Path]:
    """Write every bundled sample file (ledger, AR, AP, team report, aging, bank rec, contest) into ``out_dir``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = [*write_samples(out), write_register_sample(out, "ar"), write_register_sample(out, "ap"),
             write_team_report_sample(out), *write_aging_samples(out)]
    bank, gl = generate_bank_sample()
    (out / "Bank_Statement_Nov-26.csv").write_bytes(bank)
    (out / "GL_Cash_Nov-26.csv").write_bytes(gl)
    paths += [out / "Bank_Statement_Nov-26.csv", out / "GL_Cash_Nov-26.csv"]
    paths += write_collections_samples(out)
    return paths
