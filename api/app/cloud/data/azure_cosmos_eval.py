"""Runs a parsed Cosmos query over the documents of one container, in Python.

Values follow Cosmos's rules: a property the document lacks is undefined, which is not null and
is left out of a result; comparisons across types are undefined, so a WHERE drops them; and the
ORDER BY ranks undefined < null < boolean < number < string < array < object. Aggregates (COUNT,
SUM, AVG, MIN, MAX) are allowed only as whole selected items, over all the matching documents.
The time limit is checked as documents are read, so a query that runs long is stopped.
"""

import json
import math
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from app.cloud.data.azure_cosmos_tree import (
    AGGREGATES,
    UNDEFINED,
    ArrayOf,
    Between,
    Binary,
    Call,
    Expr,
    InList,
    Lit,
    ObjectOf,
    Param,
    Path,
    Select,
    SubqueryOf,
    Unary,
    joined,
    replaced,
)
from app.cloud.data.azure_errors import Failure, cosmos

DEADLINE_EVERY = 256
# Most rows one query may make from JOIN and FROM iteration, across all its subqueries.
MAX_TUPLES = 200_000


@dataclass
class Ctx:
    """What one top-level query shares: its parameters, its time limit and its row count."""

    params: dict[str, Any]
    deadline: float
    tuples: int = 0


def _refuse(message: str, code: str = "BadRequest", status: int = 400) -> Failure:
    return cosmos(code, message, status)


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _rank(value: Any) -> int:
    if value is UNDEFINED:
        return 0
    if value is None:
        return 1
    if isinstance(value, bool):
        return 2
    if _is_number(value):
        return 3
    if isinstance(value, str):
        return 4
    if isinstance(value, list):
        return 5
    return 6


def order_key(value: Any) -> tuple[int, Any]:
    """A key that sorts values the way Cosmos orders them, across types."""
    rank = _rank(value)
    if rank in (0, 1):
        return rank, 0
    if rank in (5, 6):
        return rank, json.dumps(value, sort_keys=True)
    return rank, value


def _same_kind(left: Any, right: Any) -> bool:
    return _rank(left) == _rank(right) and left is not UNDEFINED


def _step(value: Any, step: str | int) -> Any:
    if isinstance(value, dict) and isinstance(step, str):
        return value.get(step, UNDEFINED)
    if isinstance(value, list) and isinstance(step, int) and 0 <= step < len(value):
        return value[step]
    return UNDEFINED


def _path(node: Path, alias: str, env: dict[str, Any]) -> Any:
    # A bound name (the FROM alias, a JOIN name, an outer alias) starts from its value; any other
    # name is a property of the FROM alias's row.
    if node.base in env:
        value, steps = env[node.base], node.steps
    else:
        value, steps = env.get(alias, UNDEFINED), (node.base, *node.steps)
    for step in steps:
        if value is UNDEFINED:
            return UNDEFINED
        value = _step(value, step)
    return value


def _arith(op: str, left: Any, right: Any) -> Any:
    if not (_is_number(left) and _is_number(right)):
        return UNDEFINED
    if op == "+":
        return left + right
    if op == "-":
        return left - right
    if op == "*":
        return left * right
    # math.fmod refuses an infinite or NaN operand, so such a remainder is undefined.
    if op == "%" and not (math.isfinite(left) and math.isfinite(right)):
        return UNDEFINED
    if right == 0:
        return UNDEFINED
    return left / right if op == "/" else math.fmod(left, right)


def _compare(op: str, left: Any, right: Any) -> Any:
    if left is UNDEFINED or right is UNDEFINED:
        return UNDEFINED
    if op == "=":
        return _same_kind(left, right) and left == right
    if op == "!=":
        return not (_same_kind(left, right) and left == right)
    if not _same_kind(left, right) or isinstance(left, list | dict):
        return UNDEFINED
    if op == "<":
        return left < right
    if op == "<=":
        return left <= right
    if op == ">":
        return left > right
    return left >= right


def _binary(node: Binary, env: Callable[[Expr], Any]) -> Any:
    if node.op in ("AND", "OR"):
        left = env(node.left) is True
        if node.op == "AND":
            return left and env(node.right) is True
        return left or env(node.right) is True
    left, right = env(node.left), env(node.right)
    if node.op in ("=", "!=", "<", "<=", ">", ">="):
        return _compare(node.op, left, right)
    if node.op == "||":
        if isinstance(left, str) and isinstance(right, str):
            return joined(left, right)
        return UNDEFINED
    if node.op == "%":
        return _arith("%", left, right)
    return _arith(node.op, left, right)


def _between(node: Between, env: Callable[[Expr], Any]) -> Any:
    value, low, high = env(node.value), env(node.low), env(node.high)
    inside = _compare(">=", value, low) is True and _compare("<=", value, high) is True
    return (not inside) if node.negated else inside


def _in(node: InList, env: Callable[[Expr], Any]) -> bool:
    value = env(node.value)
    found = any(_compare("=", value, env(item)) is True for item in node.items)
    return (not found) if node.negated else found


def _truthy(value: Any) -> bool:
    return value is True


def _contains(value: Any, part: Any) -> bool:
    return isinstance(value, str) and isinstance(part, str) and part in value


def _array_contains(values: Any, item: Any, partial: bool = False) -> Any:
    if not isinstance(values, list):
        return UNDEFINED
    if partial and isinstance(item, dict):
        return any(
            isinstance(value, dict) and all(value.get(k) == v for k, v in item.items())
            for value in values
        )
    return any(_compare("=", value, item) is True for value in values)


def _strings(fn: Callable[..., Any]) -> Callable[..., Any]:
    def wrapped(*args: Any) -> Any:
        if not all(isinstance(arg, str) for arg in args):
            return UNDEFINED
        return fn(*args)

    return wrapped


def _numbers(fn: Callable[..., Any]) -> Callable[..., Any]:
    def wrapped(value: Any) -> Any:
        if not _is_number(value):
            return UNDEFINED
        try:
            return fn(value)
        except (OverflowError, ValueError):  # an infinite or NaN document value
            return UNDEFINED

    return wrapped


def _substring(text: Any, start: Any, count: Any) -> Any:
    if not (isinstance(text, str) and _is_number(start) and _is_number(count)):
        return UNDEFINED
    try:
        begin, length = int(start), int(count)
    except (OverflowError, ValueError):  # an infinite or NaN document value
        return UNDEFINED
    return text[begin : begin + length]


FUNCTIONS: dict[str, Callable[..., Any]] = {
    "STARTSWITH": _strings(lambda a, b: a.startswith(b)),
    "ENDSWITH": _strings(lambda a, b: a.endswith(b)),
    "CONTAINS": _strings(_contains),
    "LOWER": _strings(lambda a: a.lower()),
    "UPPER": _strings(lambda a: a.upper()),
    "LENGTH": _strings(lambda a: len(a)),
    "TRIM": _strings(lambda a: a.strip()),
    "REPLACE": _strings(replaced),
    "SUBSTRING": _substring,
    "CONCAT": lambda *args: joined(*args) if all(isinstance(a, str) for a in args) else UNDEFINED,
    "ARRAY_CONTAINS": _array_contains,
    "ARRAY_LENGTH": lambda a: len(a) if isinstance(a, list) else UNDEFINED,
    "IS_DEFINED": lambda a: a is not UNDEFINED,
    "IS_NULL": lambda a: a is None,
    "IS_STRING": lambda a: isinstance(a, str),
    "IS_NUMBER": _is_number,
    "IS_BOOL": lambda a: isinstance(a, bool),
    "IS_ARRAY": lambda a: isinstance(a, list),
    "IS_OBJECT": lambda a: isinstance(a, dict),
    "IS_PRIMITIVE": lambda a: a is None or isinstance(a, bool | int | float | str),
    "ABS": _numbers(abs),
    "CEILING": _numbers(math.ceil),
    "FLOOR": _numbers(math.floor),
    "ROUND": _numbers(round),
    "SQRT": _numbers(lambda a: math.sqrt(a) if a >= 0 else UNDEFINED),
}


def _call(node: Call, env: Callable[[Expr], Any]) -> Any:
    if node.name in AGGREGATES:
        raise _refuse("An aggregate must be a whole selected item, not part of an expression.")
    function = FUNCTIONS.get(node.name)
    if function is None:
        raise _refuse(f"The function {node.name} is not built on this server.")
    args = [env(arg) for arg in node.args]
    if any(arg is UNDEFINED for arg in args) and node.name not in ("IS_DEFINED", "IS_NULL"):
        return UNDEFINED
    return function(*args)


def _check_time(ctx: Ctx) -> None:
    if time.monotonic() > ctx.deadline:
        raise _refuse("The query ran for longer than the server allows.", "RequestTimeout", 408)


def evaluate(node: Expr, alias: str, env: dict[str, Any], ctx: Ctx) -> Any:
    """The value of an expression. env holds each name bound so far: the FROM alias and JOIN
    names."""

    def child(sub: Expr) -> Any:
        return evaluate(sub, alias, env, ctx)

    if isinstance(node, Lit):
        return node.value
    if isinstance(node, Param):
        if node.name not in ctx.params:
            raise _refuse(f"The query uses @{node.name}, which has no value.")
        return ctx.params[node.name]
    if isinstance(node, Path):
        return _path(node, alias, env)
    if isinstance(node, Unary):
        value = child(node.operand)
        if node.op == "NOT":
            return value is not True
        return -value if _is_number(value) else UNDEFINED
    if isinstance(node, Binary):
        return _binary(node, child)
    if isinstance(node, Between):
        return _between(node, child)
    if isinstance(node, InList):
        return _in(node, child)
    if isinstance(node, Call):
        return _call(node, child)
    if isinstance(node, ArrayOf):
        return [child(item) for item in node.items]
    if isinstance(node, ObjectOf):
        return {key: child(value) for key, value in node.pairs}
    return _subquery(node, env, ctx)


def _subquery(node: SubqueryOf, env: dict[str, Any], ctx: Ctx) -> Any:
    # The subquery runs once per outer row, with the outer names still bound.
    values = _run(node.query, [env], ctx)
    if node.form == "exists":
        return len(values) > 0
    if node.form == "array":
        return values
    if not values:
        return UNDEFINED
    if len(values) > 1:
        raise _refuse("A scalar subquery gave more than one value.")
    return values[0]


def _output(query: Select, env: dict[str, Any], ctx: Ctx) -> Any:
    if query.star:
        return env[query.alias]
    if query.value:
        assert query.items
        return evaluate(query.items[0].expr, query.alias, env, ctx)
    out: dict[str, Any] = {}
    for index, item in enumerate(query.items or ()):
        value = evaluate(item.expr, query.alias, env, ctx)
        if value is not UNDEFINED:
            out[item.name or f"${index + 1}"] = value
    return out


def _aggregate(node: Call, envs: list[dict[str, Any]], alias: str, ctx: Ctx) -> Any:
    if node.name == "COUNT":
        if not node.args:
            raise _refuse("COUNT needs an argument.")
        values = [evaluate(node.args[0], alias, env, ctx) for env in envs]
        return sum(1 for value in values if value is not UNDEFINED)
    values = [evaluate(node.args[0], alias, env, ctx) for env in envs]
    values = [value for value in values if value is not UNDEFINED and value is not None]
    if node.name in ("SUM", "AVG"):
        numbers = [value for value in values if _is_number(value)]
        if node.name == "SUM":
            return sum(numbers) if numbers else UNDEFINED
        return sum(numbers) / len(numbers) if numbers else UNDEFINED
    if not values:
        return UNDEFINED
    pick = min if node.name == "MIN" else max
    return pick(values, key=order_key)


def _aggregated(query: Select, envs: list[dict[str, Any]], ctx: Ctx) -> Any:
    names: dict[str, Any] = {}
    for index, item in enumerate(query.items or ()):
        if not isinstance(item.expr, Call) or item.expr.name not in AGGREGATES:
            raise _refuse("With an aggregate, every selected item must be an aggregate.")
        value = _aggregate(item.expr, envs, query.alias, ctx)
        if value is not UNDEFINED:
            names[item.name or f"${index + 1}"] = value
    if query.value:
        return next(iter(names.values()), UNDEFINED)
    return names


def _key_part(value: Any) -> list[Any]:
    # Undefined and a value are kept apart, so a missing key never groups with a real one.
    if value is UNDEFINED:
        return ["u", None]
    return ["v", json.dumps(value, sort_keys=True, default=str)]


def _grouped(query: Select, envs: list[dict[str, Any]], ctx: Ctx) -> list[Any]:
    """One output per distinct group key, in the order each key first appears."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for env in envs:
        keys = [_key_part(evaluate(expr, query.alias, env, ctx)) for expr in query.group]
        groups.setdefault(json.dumps(keys), []).append(env)
    out: list[Any] = []
    for members in groups.values():
        value = _group_row(query, members, ctx)
        if value is not UNDEFINED:
            out.append(value)
    return out


def _group_row(query: Select, members: list[dict[str, Any]], ctx: Ctx) -> Any:
    names: dict[str, Any] = {}
    first = members[0]
    for index, item in enumerate(query.items or ()):
        if isinstance(item.expr, Call) and item.expr.name in AGGREGATES:
            value = _aggregate(item.expr, members, query.alias, ctx)
        else:
            value = evaluate(item.expr, query.alias, first, ctx)
        if value is not UNDEFINED:
            names[item.name or f"${index + 1}"] = value
    if query.value:
        return next(iter(names.values()), UNDEFINED)
    return names


def _expand(query: Select, base: dict[str, Any], ctx: Ctx) -> list[dict[str, Any]]:
    """The rows one base makes: the cross product of each JOIN, one binding per array value."""
    envs = [base]
    for name, source in query.joins:
        grown: list[dict[str, Any]] = []
        for env in envs:
            values = evaluate(source, query.alias, env, ctx)
            if not isinstance(values, list):
                continue
            for value in values:
                ctx.tuples += 1
                if ctx.tuples > MAX_TUPLES:
                    raise _refuse("The query makes more rows than the server allows.")
                if ctx.tuples % DEADLINE_EVERY == 0:
                    _check_time(ctx)
                grown.append({**env, name: value})
        envs = grown
    return envs


def _run(query: Select, bases: Iterable[dict[str, Any]], ctx: Ctx) -> list[Any]:
    """The results of one SELECT over its bases, after WHERE, grouping, ORDER BY and paging."""
    envs: list[dict[str, Any]] = []
    for count, base in enumerate(bases, 1):
        if count % DEADLINE_EVERY == 0:
            _check_time(ctx)
        for env in _expand(query, base, ctx):
            if query.where is None or _truthy(evaluate(query.where, query.alias, env, ctx)):
                envs.append(env)
    if query.group:
        results = _grouped(query, envs, ctx)
    elif query.aggregate:
        value = _aggregated(query, envs, ctx)
        results = [] if value is UNDEFINED else [value]
    else:
        if query.order:
            envs = _sorted(query, envs, ctx)
        results = [_output(query, env, ctx) for env in envs]
    results = [value for value in results if value is not UNDEFINED]
    if query.distinct:
        results = _distinct(results)
    begin = query.offset or 0
    results = results[begin:]
    if query.limit is not None:
        results = results[: query.limit]
    if query.top is not None:
        results = results[: query.top]
    return results


def run(
    query: Select,
    docs: Iterable[dict[str, Any]],
    params: dict[str, Any],
    seconds: float,
) -> list[Any]:
    """The results of a query over documents, in their order, after GROUP BY, DISTINCT, ORDER BY and
    paging."""
    ctx = Ctx(params=params, deadline=time.monotonic() + seconds)
    return _run(query, ({query.alias: doc} for doc in docs), ctx)


def _sorted(query: Select, envs: list[dict[str, Any]], ctx: Ctx) -> list[dict[str, Any]]:
    """A stable sort on each ORDER BY item, from the last to the first."""
    keyed = [
        ([order_key(evaluate(expr, query.alias, env, ctx)) for expr, _ in query.order], env)
        for env in envs
    ]
    for position in range(len(query.order) - 1, -1, -1):
        keyed.sort(key=lambda pair: pair[0][position], reverse=query.order[position][1])
    return [env for _, env in keyed]


def _distinct(values: list[Any]) -> list[Any]:
    seen: set[str] = set()
    out: list[Any] = []
    for value in values:
        text = json.dumps(value, sort_keys=True, default=str)
        if text not in seen:
            seen.add(text)
            out.append(value)
    return out


def condition_holds(node: Expr, alias: str, doc: dict[str, Any], params: dict[str, Any]) -> bool:
    """True when a bare condition holds for one document, as a patch's condition is checked."""
    ctx = Ctx(params=params, deadline=time.monotonic() + 5.0)
    return _truthy(evaluate(node, alias, {alias: doc}, ctx))
