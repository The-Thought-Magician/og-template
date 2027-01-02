"""Oracle's Monitoring query language (MQL), read into a tree. Nothing here reads a point.

A metric query is `Metric[interval]{dim = "v", dim =~ "a|b*"}.groupBy(dim).stat(args) predicate`.
The interval is 1m to 60m, 1h to 24h, or 1d, and is required. The filters and the groupBy are
optional. A statistic is one of STATS. A predicate is optional in a summary and required in an
alarm: `> >= == =~ != < <=` with a number, `in (a, b)`, `not in (a, b)`, or `absent`.
Two complete queries join with `&&` (both) or `||` (either), and `&&` binds tighter.

Not built, and refused here: arithmetic between queries, parentheses, and dimension sets joined
with `&&` or `||`, which the facts file does not describe.
"""

import re
from dataclasses import dataclass
from typing import Any

from app.cloud.monitor.common import Problem
from app.cloud.monitor.oracle_glob import MAX_WILDCARD

MAX_QUERY = 1024
STATS = (
    "absent",
    "avg",
    "count",
    "first",
    "increment",
    "last",
    "max",
    "mean",
    "min",
    "percentile",
    "rate",
    "sum",
)
# Absence detection: 1 minute to 3 days, and 2 hours when not given. Not confirmed in the docs read.
MIN_ABSENT = 60
MAX_ABSENT = 3 * 86400
DEFAULT_ABSENT = 7200
TOKEN = re.compile(
    r"""
    (?P<skip>\s+)
    |(?P<str>"[^"]*")
    |(?P<num>\d+(?:\.\d+)?[A-Za-z]*)
    |(?P<id>[A-Za-z_][A-Za-z0-9_]*)
    |(?P<op>&&|\|\||==|=~|!=|>=|<=|[=<>{}\[\],().])
    """,
    re.X,
)
COMPARE = ("==", "=~", "!=", ">", ">=", "<", "<=")


@dataclass(frozen=True)
class Filter:
    name: str
    # True for `=`, which is exact; False for `=~`, where `|` is or and `*` is any run.
    exact: bool
    value: str


@dataclass(frozen=True)
class Stat:
    name: str
    # The percentile as a fraction (0.99), or the absence period in seconds. None otherwise.
    arg: float | int | None = None


@dataclass(frozen=True)
class Predicate:
    op: str
    values: tuple[float | str, ...] = ()


@dataclass(frozen=True)
class Single:
    metric: str
    # Seconds.
    interval: int
    filters: tuple[Filter, ...]
    group_by: tuple[str, ...]
    stat: Stat
    predicate: Predicate | None


@dataclass(frozen=True)
class Join:
    op: str
    left: "Node"
    right: "Node"


Node = Single | Join


def _fail(what: str) -> Problem:
    return Problem("invalid", f"The query is not valid: {what}.")


def _tokens(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        match = TOKEN.match(text, pos)
        if match is None:
            raise _fail("unexpected character")
        kind = match.lastgroup or "skip"
        if kind != "skip":
            found.append((kind, match.group()))
        pos = match.end()
    return found


def interval_seconds(text: str) -> int:
    """1m to 60m, 1h to 24h, or 1d, as seconds. Anything else is refused."""
    found = re.fullmatch(r"(\d+)([mhd])", text)
    if found is None:
        raise _fail("an interval is 1m to 60m, 1h to 24h, or 1d")
    count, unit = int(found.group(1)), found.group(2)
    limits = {"m": (1, 60, 60), "h": (1, 24, 3600), "d": (1, 1, 86400)}
    low, high, step = limits[unit]
    if not low <= count <= high:
        raise _fail("an interval is 1m to 60m, 1h to 24h, or 1d")
    return count * step


class _Reader:
    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.at = 0

    def peek(self) -> tuple[str, str]:
        return self.tokens[self.at] if self.at < len(self.tokens) else ("end", "")

    def take(self) -> tuple[str, str]:
        token = self.peek()
        self.at += 1
        return token

    def eat(self, text: str) -> bool:
        kind, value = self.peek()
        if kind == "op" and value == text or kind == "id" and value == text:
            self.at += 1
            return True
        return False

    def need(self, text: str) -> None:
        if not self.eat(text):
            raise _fail(f"expected {text!r}")

    def ident(self) -> str:
        kind, value = self.take()
        if kind != "id":
            raise _fail("expected a name")
        return value


def _filters(r: _Reader) -> tuple[Filter, ...]:
    found: list[Filter] = []
    while True:
        name = r.ident()
        if r.eat("="):
            exact = True
        elif r.eat("=~"):
            exact = False
        else:
            raise _fail("a dimension filter uses = or =~")
        kind, value = r.take()
        if kind != "str":
            raise _fail("a dimension filter compares with a text")
        if any(len(option) > MAX_WILDCARD for option in value[1:-1].split("|")):
            raise _fail(f"a filter option is at most {MAX_WILDCARD} characters")
        found.append(Filter(name, exact, value[1:-1]))
        if not r.eat(","):
            return tuple(found)


def _stat(r: _Reader, name: str) -> Stat:
    if name not in STATS:
        raise _fail(f"{name!r} is not a statistic")
    r.need("(")
    arg: float | int | None = None
    kind, value = r.peek()
    if name == "percentile":
        if kind != "num" or "." not in value:
            raise _fail("percentile takes a fraction, such as 0.99")
        r.take()
        arg = float(value)
        if not 0.0 < arg < 1.0:
            raise _fail("a percentile is between 0.0 and 1.0")
    elif name == "absent" and kind == "num":
        r.take()
        found = re.fullmatch(r"(\d+)([mhd])", value)
        if found is None:
            raise _fail("an absence period is a number and m, h or d")
        arg = int(found.group(1)) * {"m": 60, "h": 3600, "d": 86400}[found.group(2)]
        if not MIN_ABSENT <= arg <= MAX_ABSENT:
            raise _fail("an absence period is 1m to 3d")
    elif name == "absent":
        arg = DEFAULT_ABSENT
    r.need(")")
    return Stat(name, arg)


def _value(r: _Reader) -> float | str:
    kind, value = r.take()
    if kind == "num" and value.replace(".", "").isdigit():
        return float(value) if "." in value else int(value)
    if kind == "str":
        return value[1:-1]
    raise _fail("a predicate compares with a number or a text")


def _list(r: _Reader) -> tuple[float | str, ...]:
    r.need("(")
    values = [_value(r)]
    while r.eat(","):
        values.append(_value(r))
    r.need(")")
    return tuple(values)


def _predicate(r: _Reader) -> Predicate | None:
    kind, value = r.peek()
    if kind == "op" and value in COMPARE:
        r.take()
        if value in (">", ">=", "<", "<=") and not isinstance(_peek_num(r), (int, float)):
            raise _fail("a comparison takes a number")
        return Predicate(value, (_value(r),))
    if kind == "id" and value == "in":
        r.take()
        return Predicate("in", _list(r))
    if kind == "id" and value == "not":
        r.take()
        r.need("in")
        return Predicate("notin", _list(r))
    if kind == "id" and value == "absent":
        r.take()
        return Predicate("absent")
    return None


def _peek_num(r: _Reader) -> Any:
    kind, value = r.peek()
    if kind != "num":
        return None
    return float(value) if "." in value else int(value) if value.isdigit() else None


def _single(r: _Reader) -> Single:
    metric = r.ident()
    r.need("[")
    kind, value = r.take()
    if kind != "num":
        raise _fail("an interval is required, such as [1m]")
    interval = interval_seconds(value)
    r.need("]")
    filters: tuple[Filter, ...] = ()
    if r.eat("{"):
        filters = _filters(r)
        r.need("}")
    r.need(".")
    name = r.ident()
    group_by: tuple[str, ...] = ()
    if name == "groupBy":
        r.need("(")
        names = [r.ident()]
        while r.eat(","):
            names.append(r.ident())
        r.need(")")
        group_by = tuple(names)
        r.need(".")
        name = r.ident()
    stat = _stat(r, name)
    return Single(metric, interval, filters, group_by, stat, _predicate(r))


def _and(r: _Reader) -> Node:
    left: Node = _single(r)
    while r.eat("&&"):
        left = Join("&&", left, _single(r))
    return left


def parse(text: str) -> Node:
    """Reads an MQL query. `||` binds looser than `&&`."""
    if not text.strip() or len(text) > MAX_QUERY:
        raise _fail(f"a query is 1 to {MAX_QUERY} characters")
    r = _Reader(_tokens(text))
    left = _and(r)
    while r.eat("||"):
        left = Join("||", left, _and(r))
    if r.peek()[0] != "end":
        raise _fail("unexpected text")
    return left


def single_of(node: Node) -> Single:
    """The one query of a node, or a refusal when the node joins several."""
    if not isinstance(node, Single):
        raise _fail("a summary takes one metric query, not joined queries")
    return node


def leaves(node: Node) -> list[Single]:
    if isinstance(node, Single):
        return [node]
    return leaves(node.left) + leaves(node.right)
