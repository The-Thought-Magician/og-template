"""Types of a formula: what each part gives, checked before anything is stored or read.

The types are text, number, checkbox, date and moment, and `blank` for BLANK(), which fits any of
them. A column reads as its family's type; choices, people and links read as text (their names).
"""

from app.tables.formula_parse import (
    COMPARISONS,
    Call,
    Expr,
    Flag,
    FormulaError,
    Negate,
    Num,
    Pair,
    Ref,
    Text,
)
from app.tables.reads import Context, family

TYPES = ("text", "number", "checkbox", "date", "moment")
RESULTS = frozenset(TYPES)
ARITHMETIC = frozenset({"+", "-", "*", "/"})
DAY_UNITS = frozenset({"days", "weeks", "months", "years"})
MOMENT_UNITS = DAY_UNITS | {"hours"}
DAY_TYPES = frozenset({"date", "moment"})
TEXT_OF = {
    "choice": "text",
    "choices": "text",
    "person": "text",
    "created_by": "text",
    "link": "text",
    "lookup": "text",
    "long_text": "text",
    "url": "text",
    "email": "text",
    "phone": "text",
    "text": "text",
    "number": "number",
    "rating": "number",
    "checkbox": "checkbox",
    "date": "date",
    "created_at": "moment",
    "updated_at": "moment",
}
UNIT_WORDS = "days, weeks, months or years"


def value_type(column_family: str) -> str:
    """The type a column's family reads as in a formula."""
    if column_family == "moment":
        return "moment"
    if column_family == "file":
        raise FormulaError("A file column cannot be used.")
    return TEXT_OF.get(column_family, column_family)


def unify(left: str, right: str) -> str | None:
    """The one type of two parts, where BLANK fits any type. None when they do not agree."""
    if left == "blank":
        return right
    if right == "blank" or left == right:
        return left
    return None


def need(name: str, noun: str) -> FormulaError:
    return FormulaError(f"{name} needs {noun}.")


def column_type(name: str, ctx: Context) -> str:
    column = ctx.columns.get(name)
    if column is None:
        raise FormulaError(f"There is no column called {name}.")
    return value_type(family(column, ctx))


def literal_unit(expr: Expr, units: frozenset[str], name: str) -> str:
    if not isinstance(expr, Text) or expr.value.lower() not in units:
        raise FormulaError(f"{name} takes {UNIT_WORDS} as text in the last place.")
    return expr.value.lower()


def typeof(expr: Expr, ctx: Context) -> str:
    """The type of a part. Raises FormulaError when a part does not fit."""
    if isinstance(expr, Ref):
        return column_type(expr.name, ctx)
    if isinstance(expr, Negate):
        if typeof(expr.operand, ctx) not in ("number", "blank"):
            raise need("-", "a number")
        return "number"
    if isinstance(expr, Pair):
        return pair_type(expr, ctx)
    if isinstance(expr, Call):
        return call_type(expr, ctx)
    if isinstance(expr, Num):
        return "number"
    if isinstance(expr, Flag):
        return "checkbox"
    if isinstance(expr, Text):
        return "text"
    return "blank"


def pair_type(expr: Pair, ctx: Context) -> str:
    left, right = typeof(expr.left, ctx), typeof(expr.right, ctx)
    if expr.op in ARITHMETIC:
        if left not in ("number", "blank") or right not in ("number", "blank"):
            raise need(expr.op, "numbers")
        return "number"
    if expr.op == "&":
        return "text"
    if unify(left, right) is None:
        raise need(expr.op, "two values of the same type")
    return "checkbox" if expr.op in COMPARISONS else "blank"


def call_type(expr: Call, ctx: Context) -> str:
    name, args = expr.name, expr.args
    types = [typeof(arg, ctx) for arg in args]
    if name == "IF":
        if types[0] not in ("checkbox", "blank"):
            raise need("IF", "true or false")
        common = unify(types[1], types[2])
        if common is None:
            raise need("IF", "two results of the same type")
        return common
    if name in ("AND", "OR", "NOT"):
        if any(kind not in ("checkbox", "blank") for kind in types):
            raise need(name, "true or false")
        return "checkbox"
    if name in ("ROUND", "ABS"):
        if any(kind not in ("number", "blank") for kind in types):
            raise need(name, "a number")
        return "number"
    if name in ("MIN", "MAX"):
        common = "blank"
        for kind in types:
            common = unify(common, kind) or ""
        if common not in ("number", "date", "moment", "blank"):
            raise need(name, "numbers or dates")
        return common
    if name in ("LEN", "UPPER", "LOWER", "TRIM", "LEFT", "RIGHT", "CONTAINS"):
        return text_call_type(name, types)
    if name in ("TODAY", "NOW"):
        return "date" if name == "TODAY" else "moment"
    if name == "DATEADD":
        return dateadd_type(args, types)
    if name == "DATEDIFF":
        return datediff_type(args, types)
    if name in ("YEAR", "MONTH", "DAY"):
        if types[0] not in DAY_TYPES | {"blank"}:
            raise need(name, "a date or a moment")
        return "number"
    return "blank"


def text_call_type(name: str, types: list[str]) -> str:
    if name == "LEN":
        if types[0] not in ("text", "blank"):
            raise need(name, "text")
        return "number"
    if name in ("LEFT", "RIGHT"):
        if types[0] not in ("text", "blank") or types[1] not in ("number", "blank"):
            raise need(name, "text, then a number")
        return "text"
    if name == "CONTAINS":
        if types[0] not in ("text", "blank") or types[1] not in ("text", "blank"):
            raise need(name, "two texts")
        return "checkbox"
    if types[0] not in ("text", "blank"):
        raise need(name, "text")
    return "text"


def dateadd_type(args: tuple[Expr, ...], types: list[str]) -> str:
    if types[0] not in DAY_TYPES | {"blank"}:
        raise need("DATEADD", "a date or a moment first")
    if types[1] not in ("number", "blank"):
        raise need("DATEADD", "a number second")
    literal_unit(args[2], DAY_UNITS, "DATEADD")
    return "moment" if types[0] == "moment" else "date"


def datediff_type(args: tuple[Expr, ...], types: list[str]) -> str:
    common = unify(types[0], types[1])
    if common is None or common not in DAY_TYPES | {"blank"}:
        raise need("DATEDIFF", "two dates or two moments")
    if literal_unit(args[2], MOMENT_UNITS, "DATEDIFF") == "hours" and common != "moment":
        raise need("DATEDIFF", "two moments to count hours")
    return "number"
