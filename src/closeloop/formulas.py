"""Safe formula language for custom KPIs.

Finance teams can extend the report without code::

    gross_profit / revenue
    opex_payroll / headcount            # if headcount is a mapped stat account
    (revenue - prior(revenue)) / prior(revenue)
    acct("6100") / budget(acct("6100"))

Only arithmetic, numbers, known metric names and a whitelisted set of
functions are allowed - the expression is parsed with :mod:`ast` and walked,
never ``eval``-ed.
"""

from __future__ import annotations

import ast
import math
from collections.abc import Callable
from dataclasses import dataclass

ALLOWED_FUNCS = {"abs", "min", "max", "round", "acct", "prior", "budget", "yoy", "ytd", "safe_div"}
_BINOPS: dict[type, Callable[[float, float], float]] = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
}


class FormulaError(ValueError):
    pass


@dataclass
class Context:
    """One evaluation context (a period's metrics + account balances)."""

    metrics: dict[str, float | None]
    accounts: dict[str, float]


@dataclass
class Contexts:
    current: Context
    prior: Context | None = None
    budget: Context | None = None
    yoy: Context | None = None
    ytd: Context | None = None


def parse(expr: str) -> ast.Expression:
    if not expr or not expr.strip():
        raise FormulaError("Formula is empty.")
    if len(expr) > 500:
        raise FormulaError("Formula is too long (max 500 characters).")
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as exc:
        raise FormulaError(f"Syntax error: {exc.msg}") from exc
    _check(tree.body)
    return tree


def _check(node: ast.AST) -> None:
    if isinstance(node, ast.BinOp):
        if type(node.op) not in _BINOPS:
            raise FormulaError("Only + - * / are allowed.")
        _check(node.left)
        _check(node.right)
    elif isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, (ast.USub, ast.UAdd)):
            raise FormulaError("Unsupported operator.")
        _check(node.operand)
    elif isinstance(node, ast.Constant):
        if not isinstance(node.value, (int, float, str)) or isinstance(node.value, bool):
            raise FormulaError("Only numbers and quoted account codes are allowed.")
    elif isinstance(node, ast.Name):
        if node.id.startswith("_"):
            raise FormulaError("Invalid name.")
    elif isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in ALLOWED_FUNCS:
            name = getattr(node.func, "id", "?")
            raise FormulaError(f"Unknown function '{name}'. Allowed: {', '.join(sorted(ALLOWED_FUNCS))}")
        if node.keywords:
            raise FormulaError("Keyword arguments are not supported.")
        for a in node.args:
            _check(a)
    else:
        raise FormulaError(f"Unsupported syntax: {type(node).__name__}")


def names_in(expr: str) -> set[str]:
    tree = parse(expr)
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id not in ALLOWED_FUNCS}


def evaluate(expr: str, ctxs: Contexts) -> float | None:
    """Evaluate; returns None when data is missing or a division by zero occurs."""
    tree = parse(expr)
    try:
        val = _eval(tree.body, ctxs, ctxs.current)
    except (_Missing, ZeroDivisionError):
        return None
    if val is None or isinstance(val, str) or math.isnan(val) or math.isinf(val):
        return None
    return float(val)


class _Missing(Exception):
    pass


def _eval(node: ast.AST, ctxs: Contexts, ctx: Context | None):
    if ctx is None:
        raise _Missing()
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in ctx.metrics:
            raise FormulaError(f"Unknown metric '{node.id}'.")
        v = ctx.metrics[node.id]
        if v is None:
            raise _Missing()
        return v
    if isinstance(node, ast.UnaryOp):
        v = _num(_eval(node.operand, ctxs, ctx))
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp):
        return _BINOPS[type(node.op)](_num(_eval(node.left, ctxs, ctx)), _num(_eval(node.right, ctxs, ctx)))
    if isinstance(node, ast.Call):
        fn = node.func.id  # type: ignore[attr-defined]
        if fn in ("prior", "budget", "yoy", "ytd"):
            if len(node.args) != 1:
                raise FormulaError(f"{fn}() takes exactly one argument.")
            return _eval(node.args[0], ctxs, getattr(ctxs, fn))
        if fn == "acct":
            if len(node.args) != 1 or not isinstance(node.args[0], ast.Constant):
                raise FormulaError('acct() takes one quoted account code, e.g. acct("6100").')
            code = str(node.args[0].value)
            return ctx.accounts.get(code, 0.0)
        args = [_num(_eval(a, ctxs, ctx)) for a in node.args]
        if fn == "safe_div":
            if len(args) != 2:
                raise FormulaError("safe_div() takes two arguments.")
            return 0.0 if args[1] == 0 else args[0] / args[1]
        if fn == "abs":
            return abs(args[0])
        if fn == "round":
            return round(args[0], int(args[1]) if len(args) > 1 else 0)
        if not args:
            raise FormulaError(f"{fn}() needs at least one argument.")
        return min(args) if fn == "min" else max(args)
    raise FormulaError("Unsupported expression.")  # pragma: no cover - _check prevents this


def _num(v) -> float:
    if isinstance(v, str):
        raise FormulaError("Text can only be used inside acct().")
    return float(v)
