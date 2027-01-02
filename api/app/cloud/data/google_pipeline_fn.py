"""The expressions of Firestore pipelines: evaluation over one document, and the core functions.

A value is the stored form of google_values (one key, the type, with its body). An expression is
the JSON form of a pipeline Value: a field reference, a function call, a map or array of
expressions, or a constant. An absent value is None, and a function given an absent value, or a
value of the wrong type, gives None, as Firestore's absent result does. Expressions are parsed to a
tree of at most MAX_DEPTH levels; nothing from a client is run as code. The string, array, map,
type and timestamp functions are in google_pipeline_more, and the rest of the scalar ones in
google_pipeline_extra and the vector ones in google_pipeline_vec.
"""

import math
from collections.abc import Callable
from typing import Any

from app.cloud.call import Refused
from app.cloud.data import google_values as v
from app.cloud.data.google_filter import field_path, stored_at
from app.cloud.data.google_pipeline_base import (
    Env,
    Stored,
    _body,
    _bool,
    _int,
    _kind,
    _num,
    _order,
    _same,
    _truth,
    bad,
)
from app.cloud.data.google_pipeline_extra import EXTRA
from app.cloud.data.google_pipeline_more import MORE
from app.cloud.data.google_pipeline_vec import VEC

MAX_DEPTH = 20


# Boolean logic.


def _and(args: list[Stored]) -> Stored:
    values = [_truth(a) for a in args]
    if any(x is False for x in values):
        return _bool(False)
    return _bool(True) if all(x is True for x in values) else None


def _or(args: list[Stored]) -> Stored:
    values = [_truth(a) for a in args]
    if any(x is True for x in values):
        return _bool(True)
    return _bool(False) if all(x is False for x in values) else None


def _not(args: list[Stored]) -> Stored:
    flag = _truth(args[0])
    return None if flag is None else _bool(not flag)


def _xor(args: list[Stored]) -> Stored:
    values = [_truth(a) for a in args]
    if any(x is None for x in values):
        return None
    return _bool(sum(1 for x in values if x) % 2 == 1)


def _conditional(args: list[Stored]) -> Stored:
    flag = _truth(args[0])
    if flag is None:
        return args[2]
    return args[1] if flag else args[2]


def _if_absent(args: list[Stored]) -> Stored:
    return args[1] if args[0] is None else args[0]


def _coalesce(args: list[Stored]) -> Stored:
    return next((a for a in args if a is not None), None)


# Comparison.


def _comparison(test: Callable[[int], bool]) -> Callable[[list[Stored]], Stored]:
    def run(args: list[Stored]) -> Stored:
        order = _order(args[0], args[1])
        return None if order is None else _bool(test(order))

    return run


def _equal(args: list[Stored]) -> Stored:
    same = _same(args[0], args[1])
    return None if same is None else _bool(same)


def _not_equal(args: list[Stored]) -> Stored:
    same = _same(args[0], args[1])
    return None if same is None else _bool(not same)


def _membership(args: list[Stored], want: bool) -> Stored:
    """Whether the value is one of the array's values (`equal_any`, `not_equal_any`)."""
    if args[0] is None or args[1] is None or _kind(args[1]) != "arrayValue":
        return None
    found = any(_same(args[0], item) for item in _body(args[1]).get("values", []))
    return _bool(found == want)


def _cmp(args: list[Stored]) -> Stored:
    order = _order(args[0], args[1])
    return None if order is None else _int(order)


# Arithmetic.


def _arith(op: Callable[[Any, Any], Any], ints: bool) -> Callable[[list[Stored]], Stored]:
    """An operation on two numbers. Two integers stay exact when `ints` is set; any other pair
    is computed as doubles."""

    def run(args: list[Stored]) -> Stored:
        left, right = args[0], args[1]
        if left is None or right is None or _num(left) is None or _num(right) is None:
            return None
        if ints and _kind(left) == "integerValue" and _kind(right) == "integerValue":
            exact = op(int(_body(left)), int(_body(right)))
            return None if exact is None else _int(exact)
        result = op(_num(left), _num(right))
        return None if result is None else {"doubleValue": float(result)}

    return run


def _pow(a: float, b: float) -> float | None:
    try:
        return a**b
    except (ValueError, OverflowError, ZeroDivisionError):
        return None


def _div(a: float, b: float) -> float | None:
    return None if b == 0 else a / b


def _mod(a: float, b: float) -> float | None:
    return None if b == 0 else math.fmod(a, b)


def _unary_number(op: Callable[[float], float | None]) -> Callable[[list[Stored]], Stored]:
    def run(args: list[Stored]) -> Stored:
        a = _num(args[0])
        if a is None:
            return None
        result = op(a)
        return None if result is None else {"doubleValue": result}

    return run


def _safe(op: Callable[[float], float]) -> Callable[[float], float | None]:
    def run(a: float) -> float | None:
        try:
            return op(a)
        except (ValueError, OverflowError):
            return None

    return run


def _abs(args: list[Stored]) -> Stored:
    if args[0] is not None and _kind(args[0]) == "integerValue":
        return _int(abs(int(_body(args[0]))))
    a = _num(args[0])
    return None if a is None else {"doubleValue": abs(a)}


FUNCTIONS: dict[str, Callable[..., Any]] = {
    "and": _and,
    "or": _or,
    "not": _not,
    "xor": _xor,
    "nor": lambda args: _not([_or(args)]),
    "conditional": _conditional,
    "if_absent": _if_absent,
    "coalesce": _coalesce,
    "if_null": lambda args: (
        args[1] if args[0] is None or _kind(args[0]) == "nullValue" else args[0]
    ),
    "exists": lambda args: _bool(args[0] is not None),
    "is_absent": lambda args: _bool(args[0] is None),
    "is_error": lambda args: _bool(False),
    "equal": _equal,
    "not_equal": _not_equal,
    "cmp": _cmp,
    "greater_than": _comparison(lambda o: o > 0),
    "greater_than_or_equal": _comparison(lambda o: o >= 0),
    "less_than": _comparison(lambda o: o < 0),
    "less_than_or_equal": _comparison(lambda o: o <= 0),
    "equal_any": lambda args: _membership(args, True),
    "not_equal_any": lambda args: _membership(args, False),
    "add": _arith(lambda a, b: a + b, True),
    "subtract": _arith(lambda a, b: a - b, True),
    "multiply": _arith(lambda a, b: a * b, True),
    "divide": _arith(_div, False),
    "mod": _arith(_mod, False),
    "pow": _arith(_pow, False),
    "abs": _abs,
    "ceil": _unary_number(lambda a: float(math.ceil(a)) if math.isfinite(a) else a),
    "floor": _unary_number(lambda a: float(math.floor(a)) if math.isfinite(a) else a),
    "round": _unary_number(lambda a: float(round(a)) if math.isfinite(a) else a),
    "trunc": _unary_number(lambda a: float(math.trunc(a)) if math.isfinite(a) else a),
    "sqrt": _unary_number(_safe(math.sqrt)),
    "exp": _unary_number(_safe(math.exp)),
    "ln": _unary_number(_safe(math.log)),
    "log10": _unary_number(_safe(math.log10)),
    **MORE,
    **EXTRA,
    **VEC,
}
# Functions whose value is the document's own name, read from the item's name.
NAMED = {"collection_id", "document_id"}
# Functions the client names that this server does not run; each is refused by name. Geo distance,
# score and document matching belong to the search stage, which needs a search service; the two
# maximum and minimum forms are aggregates, which the aggregate stage runs instead.
NOT_BUILT = {
    "geo_distance",
    "score",
    "document_matches",
    "maximum",
    "minimum",
    "maximum_n",
    "minimum_n",
}
# Functions whose argument is an expression over each element, with the element bound to a name.
LAMBDAS = {"array_filter", "array_transform"}
# How many arguments the functions of google_pipeline_extra and google_pipeline_vec take; a call
# with another number is refused before the function reads its arguments.
ARITY: dict[str, tuple[int, int]] = {
    "map_set": (3, 3),
    "map_remove": (2, 2),
    "map_merge": (1, 50),
    "map_entries": (1, 1),
    "array_first": (1, 1),
    "array_last": (1, 1),
    "array_first_n": (2, 2),
    "array_last_n": (2, 2),
    "array_slice": (3, 3),
    "array_index_of": (2, 2),
    "array_index_of_all": (2, 2),
    "split": (2, 2),
    "string_index_of": (2, 2),
    "regex_find": (2, 2),
    "regex_find_all": (2, 2),
    "is_nan": (1, 1),
    "storage_size": (1, 1),
    "rand": (0, 0),
    "timestamp_to_unix_millis": (1, 1),
    "timestamp_to_unix_seconds": (1, 1),
    "timestamp_trunc": (2, 3),
    "timestamp_extract": (2, 3),
    "timestamp_diff": (3, 3),
    "cosine_distance": (2, 2),
    "euclidean_distance": (2, 2),
    "dot_product": (2, 2),
    "vector_length": (1, 1),
}
MAX_ARGS = 50


def evaluate(
    expr: dict[str, Any],
    fields: dict[str, Any],
    name: str | None,
    depth: int = 0,
    env: Env | None = None,
) -> Stored:
    """The value of an expression for one document, or None when it is absent."""
    env = env or Env()
    if depth > MAX_DEPTH:
        raise bad("An expression is nested deeper than this server allows.")
    if "fieldReferenceValue" in expr:
        return stored_at(fields, name or "", field_path(expr["fieldReferenceValue"]))
    if "variableReferenceValue" in expr:
        key = expr["variableReferenceValue"]
        if key not in env.variables:
            raise bad(f"The variable {key} is used before it is defined.")
        return env.variables[key]
    if "functionValue" in expr:
        return _call(expr["functionValue"], fields, name, depth, env)
    if "mapValue" in expr:
        out = {}
        for key, item in (expr["mapValue"].get("fields") or {}).items():
            value = evaluate(item, fields, name, depth + 1, env)
            if value is not None:
                out[key] = value
        return {"mapValue": {"fields": out}}
    if "arrayValue" in expr:
        items = [
            evaluate(item, fields, name, depth + 1, env)
            for item in expr["arrayValue"].get("values", [])
        ]
        return {"arrayValue": {"values": [item for item in items if item is not None]}}
    if "pipelineValue" in expr:
        raise Refused("UNIMPLEMENTED", "A pipeline is used only by the union stage here.", 501)
    return v.stored(expr)


def _call(
    call: dict[str, Any], fields: dict[str, Any], name: str | None, depth: int, env: Env
) -> Stored:
    fn_name = call.get("name", "")
    args_expr = call.get("args") or []
    if len(args_expr) > MAX_ARGS:
        raise bad("A function takes at most 50 arguments on this server.")
    if fn_name in NAMED:
        if not name:
            return None
        parts = name.rsplit("/", 2)
        return {"stringValue": parts[-2] if fn_name == "collection_id" else parts[-1]}
    if fn_name in NOT_BUILT:
        raise Refused("UNIMPLEMENTED", f"The function {fn_name} is not built on this server.", 501)
    if fn_name in LAMBDAS:
        return _array_lambda(fn_name, args_expr, fields, name, depth, env)
    if fn_name == "switch_on":
        return _switch(args_expr, fields, name, depth, env)
    if fn_name == "current_timestamp":
        if env.now is None:
            raise bad("This expression needs the clock of the call, which is not set.")
        return {"timestampValue": v.time_text(env.now)}
    if fn_name == "current_document":
        return {"mapValue": {"fields": fields}}
    fn = FUNCTIONS.get(fn_name)
    if fn is None:
        raise Refused("UNIMPLEMENTED", f"The function {fn_name} is not known here.", 501)
    low, high = ARITY.get(fn_name, (0, MAX_ARGS))
    if not low <= len(args_expr) <= high:
        raise bad(f"The function {fn_name} takes {low} to {high} arguments here.")
    args = [evaluate(arg, fields, name, depth + 1, env) for arg in args_expr]
    return fn(args)


def _switch(
    args_expr: list[dict[str, Any]], fields: dict[str, Any], name: str | None, depth: int, env: Env
) -> Stored:
    """Conditions and results in pairs, the first true one wins; an odd last argument is the
    default. The conditions are read in order and stop at the first true one."""
    for index in range(0, len(args_expr) - 1, 2):
        if _truth(evaluate(args_expr[index], fields, name, depth + 1, env)) is True:
            return evaluate(args_expr[index + 1], fields, name, depth + 1, env)
    if len(args_expr) % 2 == 1:
        return evaluate(args_expr[-1], fields, name, depth + 1, env)
    return None


def _alias(expr: dict[str, Any]) -> str:
    if "stringValue" not in expr:
        raise bad("A lambda names its element by a string.")
    return expr["stringValue"]


def _array_lambda(
    kind: str,
    args_expr: list[dict[str, Any]],
    fields: dict[str, Any],
    name: str | None,
    depth: int,
    env: Env,
) -> Stored:
    """array_filter(array, element, predicate) and array_transform(array, element, index,
    expression): the element (and index) are bound as variables for the expression."""
    arity = 3 if kind == "array_filter" else 4
    if len(args_expr) != arity:
        raise bad(f"{kind} takes {arity} arguments.")
    array = evaluate(args_expr[0], fields, name, depth + 1, env)
    if array is None or "arrayValue" not in array:
        return None
    alias = _alias(args_expr[1])
    out: list[Stored] = []
    for position, element in enumerate(array["arrayValue"].get("values", [])):
        bound = {alias: element}
        if kind == "array_transform":
            bound[_alias(args_expr[2])] = {"integerValue": str(position)}
        inner = Env(env.now, {**env.variables, **bound})
        if kind == "array_filter":
            if truthy(evaluate(args_expr[2], fields, name, depth + 1, inner)):
                out.append(element)
            continue
        value = evaluate(args_expr[3], fields, name, depth + 1, inner)
        out.append(value if value is not None else {"nullValue": None})
    return {"arrayValue": {"values": out}}


def truthy(value: Stored) -> bool:
    """A where stage keeps a document only when its condition is true."""
    return _truth(value) is True
