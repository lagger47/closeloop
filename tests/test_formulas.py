import pytest

from closeloop.formulas import Context, Contexts, FormulaError, evaluate, names_in, parse

CUR = Context({"revenue": 100.0, "opex": 40.0, "cash": None}, {"6100": 7.0})
PRI = Context({"revenue": 80.0, "opex": 50.0, "cash": 5.0}, {"6100": 3.5})
CTX = Contexts(current=CUR, prior=PRI)


@pytest.mark.parametrize("expr,val", [
    ("revenue - opex", 60), ("opex / revenue", 0.4), ("(revenue - prior(revenue)) / prior(revenue)", 0.25),
    ('acct("6100") / prior(acct("6100"))', 2), ("-revenue + 1", -99), ("abs(-3) + min(1, 2) + max(1, 2)", 6),
    ("round(2.567, 2)", 2.57), ("safe_div(1, 0)", 0), ('acct("9999")', 0), ("+revenue", 100),
])
def test_evaluate(expr, val):
    assert evaluate(expr, CTX) == pytest.approx(val)


def test_missing_data_returns_none():
    assert evaluate("revenue / 0", CTX) is None
    assert evaluate("cash", CTX) is None
    assert evaluate("budget(revenue)", CTX) is None


@pytest.mark.parametrize("expr", [
    "__import__('os')", "revenue ** 2", "open('x')", "revenue.real", "[1,2]", "lambda: 1", "revenue if 1 else 2",
    "", "x" * 501, "max(revenue, key=1)", "True", "revenue > 1",
])
def test_rejects_unsafe(expr):
    with pytest.raises(FormulaError):
        parse(expr)


def test_runtime_errors():
    with pytest.raises(FormulaError, match="Unknown metric"):
        evaluate("bogus", CTX)
    with pytest.raises(FormulaError):
        evaluate("acct(revenue)", CTX)
    with pytest.raises(FormulaError):
        evaluate("prior(1, 2)", CTX)
    with pytest.raises(FormulaError):
        evaluate('"abc" + 1', CTX)
    with pytest.raises(FormulaError):
        evaluate("max()", CTX)


def test_names_in():
    assert names_in("revenue / prior(opex)") == {"revenue", "opex"}
