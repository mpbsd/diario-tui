"""Final-mean formulas: restricted Python expressions over assessment names.

    (P1 + P2) / 2
    round(0.4*P1 + 0.6*P2, 1)
    mean(sorted([P1, P2, P3])[1:])          # drop the lowest
    max(mean(P1, P2), (REC or 0))           # recovery exam, if any

Only arithmetic, comparisons, `x if c else y`, `and`/`or`/`not`, lists,
tuples, indexing/slicing and the functions in FUNCTIONS are allowed, so a
formula stored in a database cannot run arbitrary code.

A missing grade is None. Arithmetic on None fails, and the mean is then left
blank; write `(X or 0)` to count a missing grade as zero.
"""

from __future__ import annotations

import ast
import keyword
import math
import re
from decimal import ROUND_HALF_UP, Decimal


def _flat(args) -> list:
    out = []
    for a in args:
        out.extend(_flat(a) if isinstance(a, (list, tuple)) else [a])
    return out


def _mean(*args):
    values = _flat(args)
    if not values:
        raise ValueError("mean() of nothing")
    return sum(values) / len(values)


def _round(x, ndigits: int = 0):
    """Round half up (6.25 -> 6.3), not Python's round-half-to-even."""
    q = Decimal(1).scaleb(-ndigits)
    return float(Decimal(repr(float(x))).quantize(q, rounding=ROUND_HALF_UP))


def _best(n: int, *args):
    """The n highest values, e.g. mean(best(2, P1, P2, P3))."""
    return sorted(_flat(args), reverse=True)[:n]


FUNCTIONS = {
    "mean": _mean, "round": _round, "best": _best,
    "min": lambda *a: min(_flat(a)), "max": lambda *a: max(_flat(a)),
    "sum": lambda *a: sum(_flat(a)), "sorted": sorted, "len": len, "abs": abs,
    "ceil": math.ceil, "floor": math.floor, "sqrt": math.sqrt,
}

_ALLOWED = (
    ast.Expression, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp,
    ast.Call, ast.Name, ast.Load, ast.Constant, ast.List, ast.Tuple,
    ast.Subscript, ast.Slice,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod,           # no ** : 9**9**9 would hang the app
    ast.UAdd, ast.USub, ast.Not, ast.And, ast.Or,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
)

KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class FormulaError(ValueError):
    pass


def valid_key(key: str) -> str | None:
    """Why `key` can't name an assessment, or None if it can."""
    if not KEY_RE.match(key):
        return "use letters, digits and _ (not starting with a digit)"
    if keyword.iskeyword(key) or key in FUNCTIONS or key.startswith("__"):
        return "that name is reserved"
    return None


def default_formula(keys: list[str]) -> str:
    return f"mean({', '.join(keys)})" if keys else ""


def compile_formula(formula: str, keys: list[str]):
    """Check a formula and return a code object, or raise FormulaError."""
    source = formula.strip() or default_formula(keys)
    if not source:
        raise FormulaError("no assessments yet: add columns to the grades first")
    try:
        tree = ast.parse(f"(\n{source}\n)", mode="eval")
    except SyntaxError as e:
        raise FormulaError(f"syntax error: {e.msg}") from None
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED):
            raise FormulaError(f"not allowed in a formula: {type(node).__name__}")
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            raise FormulaError(f"only numbers are allowed as constants, not {node.value!r}")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS:
                raise FormulaError("only these functions can be called: "
                                   + ", ".join(sorted(FUNCTIONS)))
            if node.keywords:
                raise FormulaError("keyword arguments are not supported")
        if isinstance(node, ast.Name) and node.id not in FUNCTIONS and node.id not in keys:
            raise FormulaError(f"unknown name {node.id!r}; assessments are: "
                               + (", ".join(keys) or "(none)"))
    code = compile(tree, "<formula>", "eval")
    # A trial run with every grade present catches type errors early.
    try:
        result = _run(code, {k: 5.0 for k in keys})
    except Exception as e:
        raise FormulaError(f"fails with all grades = 5: {e}") from None
    if isinstance(result, bool) or not isinstance(result, (int, float)):
        raise FormulaError(f"must give a number, gave {result!r}")
    return code


def _run(code, values: dict[str, float | None]):
    return eval(code, {"__builtins__": {}}, {**FUNCTIONS, **values})


def evaluate(code, values: dict[str, float | None]) -> float | None:
    """The mean for one student, or None if grades it needs are missing."""
    try:
        result = _run(code, values)
    except (TypeError, ValueError, ZeroDivisionError, ArithmeticError):
        return None
    if isinstance(result, bool) or not isinstance(result, (int, float)):
        return None
    return float(result)
