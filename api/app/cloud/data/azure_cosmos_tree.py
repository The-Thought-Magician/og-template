"""The tree a Cosmos query parses to, and the small helpers both the parser and the evaluator use.

Nothing here reads a document or a database. The parser in azure_cosmos_sql builds these nodes,
and azure_cosmos_eval reads them.
"""

import re
from dataclasses import dataclass
from typing import Any

from app.cloud.data.azure_errors import Failure, cosmos

MAX_DEPTH = 64
# How deep subqueries may nest inside each other. Each level costs a parse and a run per row.
MAX_NEST = 8
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "/": "/", "\\": "\\"}
COMPARE = frozenset({"=", "!=", "<>", "<", "<=", ">", ">="})
AGGREGATES = frozenset({"COUNT", "SUM", "AVG", "MIN", "MAX"})
# Words the server names and refuses. HAVING is named here, not built; its official page could
# not be fetched while this part was written, so the docs mark it unconfirmed.
REFUSED = {
    "UNION": "UNION is not built on this server.",
    "HAVING": "HAVING is not built on this server.",
}


def refuse(message: str) -> Failure:
    return cosmos("BadRequest", message, 400)


def to_int(token: str) -> int:
    """A digit token as an int. Python refuses a very long one, so that is a refusal, not a
    crash."""
    try:
        return int(token)
    except ValueError:
        raise refuse("A number in the query is too long.") from None


# The longest text a query may build: an item may hold this much, so a join or a replace stops past
# it.
TEXT_LIMIT = 2 * 1024 * 1024


def joined(*parts: str) -> str:
    if sum(len(part) for part in parts) > TEXT_LIMIT:
        raise refuse("A string the query builds is longer than the server allows.")
    return "".join(parts)


def replaced(text: str, old: str, new: str) -> str:
    """Counts the length of the result before building it, so a huge replace is refused, not
    built."""
    if len(text) + text.count(old) * (len(new) - len(old)) > TEXT_LIMIT:
        raise refuse("A string the query builds is longer than the server allows.")
    return text.replace(old, new)


def unescape(raw: str) -> str:
    """The value of a quoted string. An escape the server does not know is refused, not guessed."""
    body = raw[1:-1]
    out: list[str] = []
    i = 0
    while i < len(body):
        char = body[i]
        if char != "\\":
            out.append(char)
            i += 1
            continue
        nxt = body[i + 1] if i + 1 < len(body) else ""
        if nxt == "u" and re.fullmatch(r"[0-9A-Fa-f]{4}", body[i + 2 : i + 6]):
            out.append(chr(int(body[i + 2 : i + 6], 16)))
            i += 6
            continue
        if nxt not in ESCAPES and nxt not in "\"'":
            raise refuse("The SQL string has an escape it does not know.")
        out.append(ESCAPES.get(nxt, nxt))
        i += 2
    return "".join(out)


@dataclass(frozen=True)
class Lit:
    value: Any


@dataclass(frozen=True)
class Param:
    name: str


@dataclass(frozen=True)
class Path:
    """`base.step...`. The base is a bound name (the FROM alias, a JOIN name), or a property of the
    row."""

    base: str
    steps: tuple[str | int, ...] = ()


@dataclass(frozen=True)
class Unary:
    op: str
    operand: "Expr"


@dataclass(frozen=True)
class Binary:
    op: str
    left: "Expr"
    right: "Expr"


@dataclass(frozen=True)
class Between:
    value: "Expr"
    low: "Expr"
    high: "Expr"
    negated: bool


@dataclass(frozen=True)
class InList:
    value: "Expr"
    items: tuple["Expr", ...]
    negated: bool


@dataclass(frozen=True)
class Call:
    name: str
    args: tuple["Expr", ...]


@dataclass(frozen=True)
class ArrayOf:
    items: tuple["Expr", ...]


@dataclass(frozen=True)
class ObjectOf:
    pairs: tuple[tuple[str, "Expr"], ...]


@dataclass(frozen=True)
class SubqueryOf:
    """A subquery used as a value: `scalar` is its one value, `exists` a bool, `array` a list."""

    query: "Select"
    form: str


Expr = (
    Lit | Param | Path | Unary | Binary | Between | InList | Call | ArrayOf | ObjectOf | SubqueryOf
)


@dataclass(frozen=True)
class Item:
    expr: Expr
    name: str


@dataclass(frozen=True)
class Select:
    items: tuple[Item, ...] | None
    # SELECT VALUE: the one expression is the whole result, not an object around it.
    value: bool
    star: bool
    distinct: bool
    top: int | None
    alias: str
    where: Expr | None
    order: tuple[tuple[Expr, bool], ...]
    offset: int | None
    limit: int | None
    aggregate: bool = False
    # Each (name, expression) binds name to each value of the expression, as a cross product:
    # JOIN name IN path, and the FROM of a subquery.
    joins: tuple[tuple[str, Expr], ...] = ()
    group: tuple[Expr, ...] = ()


class _Undefined:
    """The value of a property that is not there. It is not null, and a result omits it."""

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Undefined)

    def __hash__(self) -> int:
        return 0


UNDEFINED = _Undefined()


def has_aggregate(expr: Expr) -> bool:
    """True when an aggregate sits in the expression. A subquery is its own scope, so it is not
    entered."""
    if isinstance(expr, Call):
        return expr.name in AGGREGATES or any(has_aggregate(arg) for arg in expr.args)
    if isinstance(expr, Binary):
        return has_aggregate(expr.left) or has_aggregate(expr.right)
    if isinstance(expr, Unary):
        return has_aggregate(expr.operand)
    return False
