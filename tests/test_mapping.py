import pytest

from closeloop.mapping import build_mapping, classify, validate_category


@pytest.mark.parametrize("code,name,cat,sub", [
    ("4000", "Subscription Revenue", "revenue", None),
    ("6150", "Software Subscriptions", "opex", "software"),
    ("6200", "Sales Commissions", "opex", "payroll"),
    ("6900", "Bank Fees", "opex", "general"),
    ("1510", "Accumulated Depreciation", "asset_noncurrent", None),
    ("2100", "Accrued Expenses", "liability_current", None),
    ("2000", "Accounts Payable", "payables", None),
    ("1100", "Accounts Receivable", "receivables", None),
    ("1000", "Operating Bank Account", "cash", None),
    ("5100", "Hosting", "cogs", None),
    ("6100", "Hosting", "opex", "software"),
    ("8100", "Interest Income", "other_income", None),
    ("8200", "Interest Expense", "interest", None),
    ("6500", "Depreciation Expense", "depreciation", None),
    ("9000", "Income Tax Expense", "tax", None),
    ("3100", "Retained Earnings", "equity", None),
    ("", "Rent expense", "opex", "facilities"),
    ("", "Deferred revenue", "liability_current", None),
    ("6310", "Current year office cleaning", "opex", "facilities"),
])
def test_classify(code, name, cat, sub):
    c = classify(code, name)
    assert c.category == cat
    assert c.subcategory == sub


def test_unmapped_and_confidence():
    assert classify("ZZ", "Mystery").category == "unmapped"
    assert classify("4000", "Product Sales").confidence == "high"
    assert classify("4999", "Something").confidence == "medium"


def test_overrides_win():
    m = build_mapping([("6000", "Salaries"), ("7000", "Thing")], {"7000": {"category": "opex", "subcategory": "rnd"}})
    assert m["7000"].category == "opex" and m["7000"].subcategory == "rnd" and m["7000"].confidence == "manual"
    m2 = build_mapping([("7000", "Thing")], {"7000": {"category": "opex"}})
    assert m2["7000"].subcategory == "general"


def test_validate_category():
    validate_category("opex", "payroll")
    with pytest.raises(ValueError):
        validate_category("nope", None)
    with pytest.raises(ValueError):
        validate_category("revenue", "payroll")
    with pytest.raises(ValueError):
        validate_category("opex", "nope")
