"""Chart-of-accounts intelligence.

Every account is classified into a reporting category so the same report can
be produced from any company's ledger. Classification combines two signals,
the way an experienced accountant reads a TB:

1. the account-number range (1xxx assets ... 9xxx tax), and
2. keywords in the account name ("accumulated depreciation", "payable" ...).

Users can override any account; overrides always win and persist across months.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

# category -> metadata. ``sign`` is how a debit-positive TB amount converts to a
# positive "reporting" amount (credit-normal accounts flip).
CATEGORIES: dict[str, dict] = {
    "revenue":             {"label": "Revenue",                    "statement": "PL", "sign": -1, "order": 10},
    "cogs":                {"label": "Cost of revenue",            "statement": "PL", "sign": 1,  "order": 20},
    "opex":                {"label": "Operating expenses",         "statement": "PL", "sign": 1,  "order": 30},
    "depreciation":        {"label": "Depreciation & amortization", "statement": "PL", "sign": 1, "order": 40},
    "other_income":        {"label": "Other income",               "statement": "PL", "sign": -1, "order": 50},
    "interest":            {"label": "Interest expense",           "statement": "PL", "sign": 1,  "order": 55},
    "other_expense":       {"label": "Other expense",              "statement": "PL", "sign": 1,  "order": 60},
    "tax":                 {"label": "Income tax",                 "statement": "PL", "sign": 1,  "order": 70},
    "cash":                {"label": "Cash & equivalents",         "statement": "BS", "sign": 1,  "order": 100},
    "receivables":         {"label": "Accounts receivable",        "statement": "BS", "sign": 1,  "order": 110},
    "asset_current":       {"label": "Other current assets",       "statement": "BS", "sign": 1,  "order": 120},
    "asset_noncurrent":    {"label": "Non-current assets",         "statement": "BS", "sign": 1,  "order": 130},
    "payables":            {"label": "Accounts payable",           "statement": "BS", "sign": -1, "order": 140},
    "liability_current":   {"label": "Other current liabilities",  "statement": "BS", "sign": -1, "order": 150},
    "liability_noncurrent": {"label": "Non-current liabilities",   "statement": "BS", "sign": -1, "order": 160},
    "equity":              {"label": "Equity",                     "statement": "BS", "sign": -1, "order": 170},
    "unmapped":            {"label": "Unmapped",                   "statement": "NA", "sign": 1,  "order": 999},
}

OPEX_SUBCATEGORIES: dict[str, str] = {
    "payroll": "People & payroll",
    "marketing": "Sales & marketing",
    "software": "Software & IT",
    "facilities": "Rent & facilities",
    "professional": "Professional fees",
    "travel": "Travel & entertainment",
    "rnd": "Research & development",
    "general": "General & admin",
}

# Ordered (first match wins) keyword rules: (regex, category, subcategory)
_KEYWORD_RULES: list[tuple[str, str, str | None]] = [
    (r"accumulated (depreciation|amortization)|accum\.? dep", "asset_noncurrent", None),
    (r"deferred revenue|unearned revenue|contract liabilit|customer deposit", "liability_current", None),
    (r"accounts payable|trade payable|\bA/?P\b|creditors", "payables", None),
    (r"payable|accrued|accrual|payroll liabilit|sales tax|vat\b|gst\b", "liability_current", None),
    (r"long[- ]term (debt|loan)|term loan|notes payable|mortgage|lease liabilit", "liability_noncurrent", None),
    (r"retained earnings|common stock|share capital|paid[- ]in capital|\bapic\b|equity|dividends? paid|owner", "equity", None),
    (r"accounts receivable|trade receivable|\bA/?R\b|debtors", "receivables", None),
    (r"bank (fee|charge)s?|merchant bank fee", "opex", "general"),
    (r"\bcash\b|bank|checking|savings account|petty|money market|stripe balance", "cash", None),
    (r"prepaid|inventory|receivable|deposits? paid|other current asset", "asset_current", None),
    (r"equipment|furniture|fixed asset|property|computer hardware|leasehold improvement|intangible|goodwill|capitalized software|right[- ]of[- ]use", "asset_noncurrent", None),
    (r"cost of (goods|sales|revenue|services)|\bcogs\b|direct (labor|labour|material)|hosting|merchant fee|payment processing|freight[- ]in|materials", "cogs", None),
    (r"depreciation|amortization|amortisation", "depreciation", None),
    (r"interest income|dividend income|gain on|fx gain|foreign exchange gain|other income|miscellaneous income", "other_income", None),
    (r"interest expense|loan interest|bank interest", "interest", None),
    (r"income tax|corporate tax|tax provision|tax expense", "tax", None),
    (r"loss on|fx loss|foreign exchange loss|other expense|impairment", "other_expense", None),
    (r"revenue|sales|subscription|service income|fees earned|turnover|income from|license|licence", "revenue", None),
    (r"salar|wage|payroll|bonus|commission|benefit|401k|pension|employer tax|health insurance|recruit|contractor", "opex", "payroll"),
    (r"marketing|advertis|\bevents?\b|sponsor|promotion|paid search|seo|lead gen|trade show", "opex", "marketing"),
    (r"software|saas|subscriptions? expense|\bit\b|cloud|licen[cs]e fee|computer|telecom|internet|phone", "opex", "software"),
    (r"\brent|\blease|facilit|utilit|office|cleaning|repairs", "opex", "facilities"),
    (r"legal|audit|accounting fee|consult|professional|advisory|tax prep", "opex", "professional"),
    (r"travel|meals|entertainment|airfare|hotel|mileage|lodging", "opex", "travel"),
    (r"research|development|r&d|prototype|lab\b", "opex", "rnd"),
    (r"insurance|bank fee|bank charge|dues|postage|supplies|admin|general|training|miscellaneous|bad debt", "opex", "general"),
]
_COMPILED = [(re.compile(p, re.IGNORECASE), c, s) for p, c, s in _KEYWORD_RULES]


@dataclass(frozen=True)
class Classification:
    category: str
    subcategory: str | None
    confidence: str  # high | medium | low | manual
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


def _range_category(code: str, name: str) -> str | None:
    digits = re.match(r"^\d{3,}", code.strip())
    if not digits:
        return None
    lead, num = digits.group()[0], int(digits.group()[:4].ljust(4, "0"))
    low_name = name.lower()
    if lead == "1":
        return "asset_current" if num < 1500 else "asset_noncurrent"
    if lead == "2":
        return "liability_current" if num < 2500 else "liability_noncurrent"
    if lead == "3":
        return "equity"
    if lead == "4":
        return "revenue"
    if lead == "5":
        return "cogs"
    if lead in "67":
        return "opex"
    if lead == "8":
        return "other_income" if re.search(r"income|gain", low_name) else "other_expense"
    if lead == "9":
        return "tax"
    return None


# keyword categories that refine (not contradict) a range category
_COMPATIBLE = {
    "asset_current": {"cash", "receivables", "asset_current", "asset_noncurrent"},
    "asset_noncurrent": {"asset_noncurrent"},
    "liability_current": {"payables", "liability_current"},
    "liability_noncurrent": {"liability_noncurrent", "liability_current"},
    "equity": {"equity"},
    "revenue": {"revenue"},
    "cogs": {"cogs"},
    "opex": {"opex", "depreciation", "cogs"},
    "other_income": {"other_income"},
    "other_expense": {"other_expense", "interest", "depreciation", "tax"},
    "tax": {"tax"},
}


def _keyword(name: str) -> tuple[str, str | None] | None:
    for rx, cat, sub in _COMPILED:
        if rx.search(name):
            return cat, sub
    return None


def classify(code: str, name: str) -> Classification:
    """Classify a single account."""
    rng = _range_category(code, name)
    kw = _keyword(f"{name}")
    if rng and kw:
        cat, sub = kw
        if cat in _COMPATIBLE.get(rng, {rng}):
            if rng == "opex" and cat == "cogs":  # keyword like "hosting" inside a 6xxx account = opex software
                cat, sub = "opex", "software"
            return Classification(cat, sub or _default_sub(cat), "high", f"Account range {code[0]}xxx + name keyword")
        sub = _default_sub(rng, name)
        if rng == "opex" and sub != "general":
            return Classification(rng, sub, "high", f"Account range {code[0]}xxx + name keyword")
        return Classification(rng, sub, "medium", f"Account range {code[0]}xxx (name suggests {CATEGORIES[cat]['label']})")
    if rng:
        return Classification(rng, _default_sub(rng, name), "medium", f"Account range {code[0]}xxx")
    if kw:
        cat, sub = kw
        return Classification(cat, sub or _default_sub(cat), "medium", "Name keyword")
    return Classification("unmapped", None, "low", "No rule matched")


def _default_sub(cat: str, name: str = "") -> str | None:
    if cat != "opex":
        return None
    for rx, c, sub in _COMPILED:
        if c == "opex" and sub and rx.search(name):
            return sub
    return "general"


def build_mapping(accounts: list[tuple[str, str]], overrides: dict[str, dict] | None = None) -> dict[str, Classification]:
    """Classify all accounts, applying user overrides on top."""
    overrides = overrides or {}
    result: dict[str, Classification] = {}
    for code, name in accounts:
        if code in overrides:
            o = overrides[code]
            cat = o["category"]
            sub = o.get("subcategory") or (_default_sub(cat, name) if cat == "opex" else None)
            result[code] = Classification(cat, sub, "manual", "Set by user")
        else:
            result[code] = classify(code, name)
    return result


def validate_category(category: str, subcategory: str | None) -> None:
    if category not in CATEGORIES:
        raise ValueError(f"Unknown category '{category}'. Choose one of: {', '.join(CATEGORIES)}")
    if subcategory and category != "opex":
        raise ValueError("Subcategories only apply to operating expenses.")
    if subcategory and subcategory not in OPEX_SUBCATEGORIES:
        raise ValueError(f"Unknown subcategory '{subcategory}'.")
