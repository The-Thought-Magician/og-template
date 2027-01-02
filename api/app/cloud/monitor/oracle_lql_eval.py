"""Runs a Logging query's expressions and operators over the rows of a search.

A row is a dict: a log entry as a document (its time, its content, its id and its fields). A field
that is missing is None, and a comparison with None is false, as in SQL. An operator that does not
filter (top, sort, dedup, select, extend, count, summarize) runs over the rows the filters kept, and
every row it makes is charged to the read's budget, so a query cannot build more than its limit.
"""

import json
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem
from app.cloud.monitor.oracle_glob import glob_match
from app.cloud.topics.oracle_shape import stamp

UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_SPAN = re.compile(r"(\d+)([smhd])")


def _field(row: Any, path: Sequence[str]) -> Any:
    current = row
    for part in path:
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _span(text: object) -> int:
    match = _SPAN.fullmatch(str(text))
    if match is None:
        raise Problem("invalid", "An interval is a number and one of s, m, h, d.")
    seconds = int(match.group(1)) * UNITS[match.group(2)]
    if seconds <= 0:
        raise Problem("invalid", "An interval is longer than zero.")
    return seconds


def _rounddown(when: object, interval: object) -> str | None:
    if not isinstance(when, str):
        return None
    step = _span(interval)
    try:
        moment = datetime.fromisoformat(when.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
    return stamp(datetime.fromtimestamp(moment // step * step, UTC))


def _length(value: object) -> int | None:
    return len(value) if isinstance(value, (str, list)) else None


FUNCTIONS: dict[str, Callable[..., Any]] = {
    "rounddown": _rounddown,
    "length": _length,
    "lower": lambda value: value.lower() if isinstance(value, str) else None,
    "upper": lambda value: value.upper() if isinstance(value, str) else None,
    "tostring": lambda value: None if value is None else str(value),
}


def _numbers(left: Any, right: Any) -> bool:
    numeric = (int, float)
    return (
        isinstance(left, numeric)
        and isinstance(right, numeric)
        and not isinstance(left, bool)
        and not isinstance(right, bool)
    )


def _compare(op: str, left: Any, right: Any) -> bool:
    if left is None or right is None:
        return False
    try:
        return {
            "==": lambda: left == right,
            "!=": lambda: left != right,
            "<": lambda: left < right,
            "<=": lambda: left <= right,
            ">": lambda: left > right,
            ">=": lambda: left >= right,
        }[op]()
    except TypeError:
        return False


def _arith(op: str, left: Any, right: Any) -> Any:
    if not _numbers(left, right):
        return None
    if op == "+":
        return left + right
    if op == "-":
        return left - right
    if right == 0:
        return None
    return left * right if op == "*" else (left / right if op == "/" else left % right)


def value(expr: tuple[Any, ...], row: Any) -> Any:
    """The value of an expression over one row."""
    kind = expr[0]
    if kind in ("lit", "interval"):
        return expr[1]
    if kind == "array":
        return [value(item, row) for item in expr[1]]
    if kind == "field":
        return _field(row, expr[1])
    if kind == "call":
        function = FUNCTIONS.get(expr[1])
        if function is None:
            raise Problem("invalid", f"The function {expr[1]} is not built in this server.")
        args = [value(arg, row) for arg in expr[2]]
        try:
            return function(*args)
        except TypeError:
            raise Problem("invalid", f"The function {expr[1]} takes other arguments.") from None
    if kind == "neg":
        number = value(expr[1], row)
        return -number if _numbers(number, 0) else None
    if kind == "arith":
        return _arith(expr[1], value(expr[2], row), value(expr[3], row))
    if kind == "cmp":
        return _compare(expr[1], value(expr[2], row), value(expr[3], row))
    if kind == "like":
        text = value(expr[1], row)
        if not isinstance(text, str):
            return False
        return glob_match(expr[2], text) != expr[3]
    if kind == "and":
        return value(expr[1], row) is True and value(expr[2], row) is True
    if kind == "or":
        return value(expr[1], row) is True or value(expr[2], row) is True
    # The parser makes no other kind of expression, so the one left is "not".
    return value(expr[1], row) is not True


def _key(item: Any) -> tuple[bool, bool, Any]:
    """A sort key that takes None last, and keeps texts and numbers apart."""
    if item is None:
        return (False, False, 0)
    if isinstance(item, str):
        return (True, True, item)
    if isinstance(item, (int, float)) and not isinstance(item, bool):
        return (True, False, item)
    return (True, True, json.dumps(item, sort_keys=True, default=str))


def _aggregate(name: str, arg: tuple[Any, ...] | None, rows: list[dict[str, Any]]) -> Any:
    if name == "count":
        return len(rows)
    # Only count() has no field, and the parser refuses the other aggregates without one.
    assert arg is not None
    numbers = [item for item in (value(arg, row) for row in rows) if _numbers(item, 0)]
    if not numbers:
        return None
    if name == "sum":
        return sum(numbers)
    if name == "avg":
        return sum(numbers) / len(numbers)
    return min(numbers) if name == "min" else max(numbers)


def _summarize(op: tuple[Any, ...], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    _, name, arg, alias, groups = op
    buckets: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    for row in rows:
        keys = {group_alias: value(expr, row) for expr, group_alias in groups}
        bucket = buckets.setdefault(json.dumps(keys, sort_keys=True, default=str), (keys, []))
        bucket[1].append(row)
    if not groups and not buckets:
        buckets[""] = ({}, [])
    return [{**keys, alias: _aggregate(name, arg, members)} for keys, members in buckets.values()]


def _apply(op: tuple[Any, ...], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kind = op[0]
    if kind == "where":
        return [row for row in rows if value(op[1], row) is True]
    if kind == "top":
        ranked = sorted(rows, key=lambda row: _key(value(op[2], row)), reverse=True)
        return ranked[: op[1]]
    if kind == "sort":
        return sorted(rows, key=lambda row: _key(value(op[1], row)), reverse=op[2])
    if kind == "dedup":
        seen: set[str] = set()
        kept: list[dict[str, Any]] = []
        for row in rows:
            key = json.dumps([value(expr, row) for expr in op[1]], sort_keys=True, default=str)
            if key not in seen:
                seen.add(key)
                kept.append(row)
        return kept
    if kind == "select":
        return [{alias: value(expr, row) for expr, alias in op[1]} for row in rows]
    if kind == "extend":
        return [{**row, **{alias: value(expr, row) for expr, alias in op[1]}} for row in rows]
    if kind == "count":
        return [{"count": len(rows)}]
    # The parser makes no other kind of operator, so the one left is "summarize".
    return _summarize(op, rows)


def run(
    ops: Sequence[tuple[Any, ...]], rows: list[dict[str, Any]], budget: Budget
) -> list[dict[str, Any]]:
    """The operators in order, each over the rows the one before made. Every row made is charged
    to the budget, and so is the time."""
    for op in ops:
        budget.check_time()
        rows = _apply(op, rows)
        for row in rows:
            budget.keep(len(repr(row)))
    return rows
