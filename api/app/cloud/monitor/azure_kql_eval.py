"""Runs a parsed Kusto query over rows. A row is a dict of column to value, and its TimeGenerated is
a
datetime. A null value follows Kusto's rule that a comparison with null is not true, so a `where`
keeps only the rows where its expression is true. A regular expression runs in its own process,
through the Matcher the query opened for it, over all the rows of one read at a time.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, TypeIs

from app.cloud.monitor.azure_kql import TEXT_WORDS, match_nodes
from app.cloud.monitor.azure_time import moment, stamp
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem
from app.cloud.monitor.patterns import Matcher


@dataclass
class Env:
    """What a run needs: the query's time, one open Matcher per regular expression, and the results
    of the regular expressions for the rows being read."""

    now: datetime
    matchers: dict[int, Matcher] = field(default_factory=dict)
    flags: dict[int, list[bool]] = field(default_factory=dict)


def _num(value: Any) -> TypeIs[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True)
    return str(value)


def _truth(value: Any) -> bool | None:
    return None if value is None else bool(value)


def _and(left: Any, right: Any) -> bool | None:
    left, right = _truth(left), _truth(right)
    if left is False or right is False:
        return False
    if left is None or right is None:
        return None
    return True


def _or(left: Any, right: Any) -> bool | None:
    left, right = _truth(left), _truth(right)
    if left is True or right is True:
        return True
    if left is None or right is None:
        return None
    return False


def _same(left: Any, right: Any) -> bool:
    return left == right


# The functions a query may call: name -> (fewest arguments, most arguments, function).
def _now(env: Env) -> datetime:
    return env.now


def _ago(env: Env, span: Any) -> datetime | None:
    if not isinstance(span, timedelta):
        return None
    try:
        return env.now - span
    except OverflowError:
        return None


def _datetime(env: Env, text: Any) -> datetime | None:
    try:
        return moment(text)
    except Problem:
        return None


def _tostring(env: Env, value: Any) -> str | None:
    return None if value is None else _text(value)


def _toint(env: Env, value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _toreal(env: Env, value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _strlen(env: Env, value: Any) -> int | None:
    return None if value is None else len(_text(value))


def _lower(env: Env, value: Any) -> str | None:
    return None if value is None else _text(value).lower()


def _upper(env: Env, value: Any) -> str | None:
    return None if value is None else _text(value).upper()


def _isnull(env: Env, value: Any) -> bool:
    return value is None


def _isnotnull(env: Env, value: Any) -> bool:
    return value is not None


def _isempty(env: Env, value: Any) -> bool:
    return value is None or value == ""


def _isnotempty(env: Env, value: Any) -> bool:
    return not _isempty(env, value)


def _not(env: Env, value: Any) -> bool | None:
    return None if value is None else not value


def _iff(env: Env, condition: Any, yes: Any, no: Any) -> Any:
    return yes if condition is True else no


def _coalesce(env: Env, *values: Any) -> Any:
    return next((value for value in values if value is not None), None)


FUNCTIONS: dict[str, tuple[int, int, Any]] = {
    "now": (0, 0, _now),
    "ago": (1, 1, _ago),
    "datetime": (1, 1, _datetime),
    "todatetime": (1, 1, _datetime),
    "tostring": (1, 1, _tostring),
    "toint": (1, 1, _toint),
    "tolong": (1, 1, _toint),
    "toreal": (1, 1, _toreal),
    "todouble": (1, 1, _toreal),
    "strlen": (1, 1, _strlen),
    "tolower": (1, 1, _lower),
    "toupper": (1, 1, _upper),
    "isnull": (1, 1, _isnull),
    "isnotnull": (1, 1, _isnotnull),
    "isempty": (1, 1, _isempty),
    "isnotempty": (1, 1, _isnotempty),
    "not": (1, 1, _not),
    "iff": (3, 3, _iff),
    "iif": (3, 3, _iff),
    "coalesce": (1, 16, _coalesce),
}


def _call(name: str, args: list[Any], env: Env) -> Any:
    spec = FUNCTIONS.get(name)
    if spec is None:
        raise Problem("invalid", f"The function '{name}' is not built here.")
    low, high, function = spec
    if not low <= len(args) <= high:
        raise Problem("invalid", f"The function '{name}' takes {low} to {high} arguments.")
    return function(env, *args)


def _arith(op: str, left: Any, right: Any) -> Any:
    if left is None or right is None:
        return None
    if isinstance(left, datetime) and isinstance(right, timedelta) and op in ("+", "-"):
        try:
            return left + right if op == "+" else left - right
        except OverflowError:
            return None
    if isinstance(left, datetime) and isinstance(right, datetime) and op == "-":
        return left - right
    if not (_num(left) and _num(right)):
        return None
    if op == "+":
        return left + right
    if op == "-":
        return left - right
    if op == "*":
        return left * right
    # The parser makes only these four operators, so the last one is the division.
    return None if right == 0 else left / right


def _compare(op: str, left: Any, right: Any) -> bool | None:
    if left is None or right is None:
        return None
    if op == "==":
        return _same(left, right)
    if op in ("!=", "<>"):
        return not _same(left, right)
    if op == "=~":
        return _text(left).lower() == _text(right).lower()
    if op == "!~":
        return _text(left).lower() != _text(right).lower()
    try:
        return {"<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right}[op]
    except TypeError:
        return None


def _text_op(word: str, left: Any, right: Any) -> bool | None:
    """has, contains, startswith and endswith, in a case-blind form unless the word ends in _cs.
    `has` matches whole words, so `has "error"` matches "an error happened" but not "errors"."""
    if left is None or right is None:
        return None
    text, needle = _text(left), _text(right)
    cased = word.endswith("_cs")
    base = word[:-3] if cased else word
    if not cased:
        text, needle = text.lower(), needle.lower()
    if base == "has":
        return needle in set(re.findall(r"\w+", text))
    if base == "contains":
        return needle in text
    if base == "startswith":
        return text.startswith(needle)
    return text.endswith(needle)


def value(node: tuple[Any, ...], row: dict[str, Any], env: Env, index: int) -> Any:
    """The value of an expression for one row. `index` is the row's place in the rows being read,
    which picks its regular-expression result."""
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "col":
        return row.get(node[1])
    if kind == "call":
        return _call(node[1], [value(arg, row, env, index) for arg in node[2]], env)
    if kind == "bin":
        return _arith(node[1], value(node[2], row, env, index), value(node[3], row, env, index))
    if kind == "cmp":
        left = value(node[2], row, env, index)
        right = value(node[3], row, env, index)
        if node[1] in TEXT_WORDS:
            return _text_op(node[1], left, right)
        return _compare(node[1], left, right)
    if kind == "in":
        left = value(node[1], row, env, index)
        if left is None:
            return None
        items = [value(item, row, env, index) for item in node[2]]
        return any(_same(left, item) for item in items if item is not None)
    if kind == "between":
        found = value(node[1], row, env, index)
        low = value(node[2], row, env, index)
        high = value(node[3], row, env, index)
        if found is None or low is None or high is None:
            return None
        try:
            return low <= found <= high
        except TypeError:
            return None
    if kind == "match":
        results = env.flags.get(id(node))
        if results is None:
            raise Problem("invalid", "A regular expression is not allowed here.")
        return results[index]
    if kind == "and":
        return _and(value(node[1], row, env, index), value(node[2], row, env, index))
    if kind == "or":
        return _or(value(node[1], row, env, index), value(node[2], row, env, index))
    if kind == "not":
        return _not(env, value(node[1], row, env, index))
    raise Problem("invalid", "The expression is not built here.")


async def flags(
    expr: tuple[Any, ...], rows: Sequence[dict[str, Any]], env: Env, budget: Budget
) -> list[bool]:
    """Whether the expression is true for each row. The regular expressions in it run first, over
    all the rows at once, and their results are kept for the evaluation."""
    if not rows:
        return []
    env.flags = {}
    for node in match_nodes(expr):
        subjects = [_text(value(node[1], row, env, index)) for index, row in enumerate(rows)]
        env.flags[id(node)] = await env.matchers[id(node)].matches(subjects, budget)
    return [value(expr, row, env, index) is True for index, row in enumerate(rows)]


def _sorted(
    rows: list[dict[str, Any]], orders: Sequence[tuple[Any, bool]], env: Env
) -> list[dict[str, Any]]:
    """Rows in the order of the keys, the first key first. Null values come last in either
    direction.
    Each key is sorted on its own, from the last key to the first, so the sort is stable."""
    result = list(rows)
    for expression, descending in reversed(list(orders)):
        if match_nodes(expression):
            raise Problem("invalid", "A regular expression cannot be used to sort rows.")
        keyed = [(value(expression, row, env, 0), row) for row in result]
        present = [pair for pair in keyed if pair[0] is not None]
        absent = [pair for pair in keyed if pair[0] is None]
        try:
            present.sort(key=lambda pair: pair[0], reverse=descending)
        except TypeError:
            raise Problem("invalid", "The values of a sort cannot be compared.") from None
        result = [row for _, row in present] + [row for _, row in absent]
    return result


async def pipeline(
    rows: list[dict[str, Any]], ops: Sequence[tuple[Any, ...]], env: Env, budget: Budget
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """Runs the operators after the first `where` in order. Returns the rows and the columns a
    `project` or `count` set, or None when the columns are the rows' own."""
    columns: list[str] | None = None
    for op in ops:
        name = op[0]
        if name == "where":
            keep = await flags(op[1], rows, env, budget)
            rows = [row for row, accepted in zip(rows, keep, strict=True) if accepted]
        elif name == "project":
            columns = list(op[1])
            rows = [{column: row.get(column) for column in columns} for row in rows]
        elif name == "take":
            rows = rows[: op[1]]
        elif name == "count":
            rows = [{"Count": len(rows)}]
            columns = ["Count"]
        elif name == "top":
            rows = _sorted(rows, op[2], env)[: op[1]]
        else:
            # The last operator the parser makes is `sort`.
            rows = _sorted(rows, op[1], env)
        budget.check_time()
    return rows, columns


def split_leading_where(
    ops: Sequence[tuple[Any, ...]],
) -> tuple[tuple[Any, ...] | None, tuple[tuple[Any, ...], ...]]:
    """The first `where`, which runs while the rows are read, and the operators after it."""
    if ops and ops[0][0] == "where":
        return ops[0][1], tuple(ops[1:])
    return None, tuple(ops)


def columns_of(rows: Sequence[dict[str, Any]], columns: list[str] | None) -> list[str]:
    """The column names of a result: the ones a `project` or `count` set, or else the names the rows
    have, in the order they first appear, with TimeGenerated first."""
    if columns is not None:
        return columns
    names = list(dict.fromkeys(name for row in rows for name in row))
    if "TimeGenerated" in names:
        names.remove("TimeGenerated")
        names.insert(0, "TimeGenerated")
    return names


def type_of(values: Sequence[Any]) -> str:
    """The Kusto type name of a column, from its first value that is not null."""
    for item in values:
        if item is None:
            continue
        if isinstance(item, bool):
            return "bool"
        if isinstance(item, int):
            return "long"
        if isinstance(item, float):
            return "real"
        if isinstance(item, datetime):
            return "datetime"
        if isinstance(item, timedelta):
            return "timespan"
        if isinstance(item, (dict, list)):
            return "dynamic"
        return "string"
    return "string"


def cell(item: Any) -> Any:
    """A value as a result sends it: times as stamps, durations as text, the rest as it is."""
    if isinstance(item, datetime):
        return stamp(item)
    if isinstance(item, timedelta):
        return str(item)
    return item
