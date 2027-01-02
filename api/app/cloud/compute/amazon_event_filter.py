"""Lambda event filters for the SQS mappings of this machine, in the EventBridge rule syntax that
Lambda uses.

A mapping keeps up to five filters, and a record goes to the function when one of them matches it.
A record that no filter matches is removed from the queue without a call, as Lambda does for SQS.
For SQS the body is read as JSON when it is JSON, so a rule can look inside it.
The patterns are parsed into a small tree with limits on size, depth and rules; nothing is evaluated
from them.
"""

from __future__ import annotations

import json
import math
from typing import Any

MAX_FILTERS = 5
MAX_PATTERN_CHARS = 4096
MAX_DEPTH = 8
MAX_RULES = 100
NUMERIC_OPS = ("=", ">", ">=", "<", "<=")
RULE_OPS = ("equals-ignore-case", "anything-but", "numeric", "exists", "prefix", "suffix")
_MISSING = object()


class FilterError(ValueError):
    """A filter this machine does not accept. The text is the sentence the caller shows."""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse(text: Any) -> dict[str, Any]:
    """One Pattern: a JSON object of field names. Raises FilterError with a plain sentence when it
    is not one."""
    if not isinstance(text, str) or not text or len(text) > MAX_PATTERN_CHARS:
        raise FilterError(f"A Pattern is a JSON string of 1 to {MAX_PATTERN_CHARS} characters.")
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        raise FilterError("A Pattern is not valid JSON.") from None
    _check_pattern(value, 0, [0])
    return value


def _check_pattern(node: Any, depth: int, counter: list[int]) -> None:
    if depth > MAX_DEPTH:
        raise FilterError(f"A Pattern is nested deeper than {MAX_DEPTH} levels.")
    if not isinstance(node, dict) or not node:
        raise FilterError("A Pattern is a JSON object whose keys are field names.")
    for key, value in node.items():
        if key == "$or":
            if not isinstance(value, list) or not value:
                raise FilterError("$or takes a list of patterns.")
            for sub in value:
                _check_pattern(sub, depth + 1, counter)
        elif isinstance(value, dict):
            _check_pattern(value, depth + 1, counter)
        elif isinstance(value, list) and value:
            for rule in value:
                _check_rule(rule, counter)
        else:
            raise FilterError(f"The rule for {key} is a non-empty list in square brackets.")


def _check_rule(rule: Any, counter: list[int]) -> None:
    counter[0] += 1
    if counter[0] > MAX_RULES:
        raise FilterError(f"A Pattern has more than {MAX_RULES} rules.")
    if rule is None or isinstance(rule, (str, bool)):
        return
    if _is_number(rule):
        if not math.isfinite(rule):
            raise FilterError("A number in a rule is finite.")
        return
    if isinstance(rule, dict) and len(rule) == 1:
        ((op, arg),) = rule.items()
        if op in ("prefix", "suffix", "equals-ignore-case") and isinstance(arg, str):
            return
        if op == "exists" and isinstance(arg, bool):
            return
        if op == "anything-but" and _scalars(arg):
            return
        if op == "numeric":
            _check_numeric(arg)
            return
    raise FilterError(f"A rule is a value, or one of these operators: {', '.join(RULE_OPS)}.")


def _scalars(arg: Any) -> bool:
    items = arg if isinstance(arg, list) else [arg]
    return bool(items) and all(
        isinstance(item, (str, int, float)) and not isinstance(item, bool) for item in items
    )


def _check_numeric(arg: Any) -> None:
    """numeric takes an operator and a number, or a lower and an upper bound of one range."""
    if not isinstance(arg, list) or len(arg) not in (2, 4):
        raise FilterError("numeric takes an operator and a number, or a range of two pairs.")
    for index in range(0, len(arg), 2):
        if arg[index] not in NUMERIC_OPS or not _is_number(arg[index + 1]):
            raise FilterError(
                "numeric takes operators from =, >, >=, < and <=, each with a number."
            )
    if len(arg) == 4 and (arg[0] not in (">", ">=") or arg[2] not in ("<", "<=")):
        raise FilterError(
            "A numeric range is a lower bound (> or >=) and then an upper bound (< or <=)."
        )


def from_criteria(raw: Any) -> list[str]:
    """The Pattern strings of a FilterCriteria value. An empty object means no filters."""
    if raw is None or raw == {}:
        return []
    if not isinstance(raw, dict) or set(raw) != {"Filters"} or not isinstance(raw["Filters"], list):
        raise FilterError("FilterCriteria is an object with one key, Filters, which is a list.")
    if len(raw["Filters"]) > MAX_FILTERS:
        raise FilterError(f"A mapping takes up to {MAX_FILTERS} filters.")
    out: list[str] = []
    for item in raw["Filters"]:
        if not isinstance(item, dict) or set(item) != {"Pattern"}:
            raise FilterError("Each filter is an object with one key, Pattern.")
        parse(item["Pattern"])
        out.append(item["Pattern"])
    return out


def view_of(texts: list[str]) -> dict[str, Any] | None:
    """FilterCriteria as Lambda shows it, or None when the mapping has no filters."""
    if not texts:
        return None
    return {"Filters": [{"Pattern": text} for text in texts]}


def compile_all(texts: list[str]) -> list[dict[str, Any]]:
    """The parsed patterns of a mapping, read once per batch."""
    return [parse(text) for text in texts]


def sqs_event(record: dict[str, Any]) -> dict[str, Any]:
    """The record as the filters read it: a body that is JSON is read as JSON, the rest stays as it
    is."""
    out = dict(record)
    body = record.get("body")
    if isinstance(body, str):
        try:
            out["body"] = json.loads(body)
        except (ValueError, RecursionError):
            pass
    return out


def keep(compiled: list[dict[str, Any]], record: dict[str, Any]) -> bool:
    """True when the record goes to the function: with no filters every record does."""
    if not compiled:
        return True
    event = sqs_event(record)
    return any(matches(pattern, event) for pattern in compiled)


def matches(pattern: dict[str, Any], event: Any) -> bool:
    return isinstance(event, dict) and _match_pattern(pattern, event)


def _match_pattern(pattern: dict[str, Any], event: dict[str, Any]) -> bool:
    for key, rule in pattern.items():
        if key == "$or":
            if not any(_match_pattern(sub, event) for sub in rule):
                return False
        elif isinstance(rule, dict):
            value = event.get(key, _MISSING)
            if not isinstance(value, dict) or not _match_pattern(rule, value):
                return False
        elif not any(_match_rule(item, event.get(key, _MISSING)) for item in rule):
            return False
    return True


def _match_rule(rule: Any, value: Any) -> bool:
    if isinstance(rule, dict):
        ((op, arg),) = rule.items()
        return _match_op(op, arg, value)
    return value is not _MISSING and _same(rule, value)


def _same(rule: Any, value: Any) -> bool:
    """Exact matching. Strings are compared character by character, and numbers by their text, so
    300 and 300.0 differ."""
    if rule is None:
        return value is None
    if isinstance(rule, bool) or isinstance(value, bool):
        return type(rule) is type(value) and rule == value
    if isinstance(rule, str):
        return isinstance(value, str) and value == rule
    return _is_number(value) and repr(value) == repr(rule)


def _match_op(op: str, arg: Any, value: Any) -> bool:
    if op == "exists":
        if arg:
            return value is not _MISSING and not isinstance(value, dict)
        return value is _MISSING
    if value is _MISSING or isinstance(value, dict):
        return False
    if op == "prefix":
        return isinstance(value, str) and value.startswith(arg)
    if op == "suffix":
        return isinstance(value, str) and value.endswith(arg)
    if op == "equals-ignore-case":
        return isinstance(value, str) and value.lower() == arg.lower()
    if op == "anything-but":
        options = arg if isinstance(arg, list) else [arg]
        return not any(_same(option, value) for option in options)
    return _is_number(value) and _in_range(arg, value)


def _in_range(arg: list[Any], value: float) -> bool:
    for index in range(0, len(arg), 2):
        if not _compare(arg[index], value, arg[index + 1]):
            return False
    return True


def _compare(op: str, value: float, bound: float) -> bool:
    if op == "=":
        return value == bound
    if op == ">":
        return value > bound
    if op == ">=":
        return value >= bound
    if op == "<":
        return value < bound
    return value <= bound
