"""CloudWatch filter patterns: plain terms, JSON selectors and space-delimited fields.

A pattern is read once into a `Test`, a pure function of one message. No regular expression is
read from a pattern, so a filter cannot run long. The forms, as CloudWatch writes them:

- Plain: words are AND-ed, a quoted phrase is one word, `?word` words are OR-ed together, and
  `-word` excludes a message that holds the word.
- JSON: `{ $.a.b = "x" && $.n > 3 || ... }`, with `=`, `!=`, `<`, `<=`, `>`, `>=`, and `*` in a
  string value as a wildcard. A message that is not JSON matches nothing. Parentheses are refused.
- Space-delimited: `[ip, user, ..., status = 500, size > 10]`, one condition per field in order.
  `...` may stand at the start or at the end of the list, and never in the middle.
"""

import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.cloud.monitor.common import Problem

MAX_PATTERN = 1024
Test = Callable[[str], bool]
_OPS = ("<=", ">=", "!=", "=", "<", ">")
_STEP = re.compile(r'(?:\.([A-Za-z0-9_\-]+)|\["([^"]*)"\]|\[(\d+)\])')


def compile_pattern(pattern: str) -> Test:
    """The test of a pattern. Refuses a pattern that is too long or is not of a form above."""
    text = pattern.strip()
    if len(text) > MAX_PATTERN:
        raise Problem("invalid", f"A filter pattern is at most {MAX_PATTERN} characters.")
    if not text:
        return lambda message: True
    if text.startswith("{"):
        return _json_test(text)
    if text.startswith("["):
        return _fields_test(text)
    return _plain_test(text)


def _words(text: str) -> list[tuple[str, bool]]:
    """(word, quoted) for each word; a quoted phrase is one word, with its quotes taken off."""
    words: list[tuple[str, bool]] = []
    index, size = 0, len(text)
    while index < size:
        if text[index].isspace():
            index += 1
            continue
        if text[index] == '"':
            end = text.find('"', index + 1)
            if end < 0:
                raise Problem("invalid", "A quoted phrase in a filter pattern is not closed.")
            words.append((text[index + 1 : end], True))
            index = end + 1
            continue
        end = index
        while end < size and not text[end].isspace():
            end += 1
        words.append((text[index:end], False))
        index = end
    return words


def _plain_test(text: str) -> Test:
    ands: list[str] = []
    ors: list[str] = []
    excluded: list[str] = []
    for word, quoted in _words(text):
        if quoted:
            ands.append(word)
        elif word.startswith("?") and len(word) > 1:
            ors.append(word[1:])
        elif word.startswith("-") and len(word) > 1:
            excluded.append(word[1:])
        elif word in ("?", "-"):
            raise Problem("invalid", "A filter pattern has an empty word.")
        else:
            ands.append(word)

    def test(message: str) -> bool:
        return (
            all(word in message for word in ands)
            and (not ors or any(word in message for word in ors))
            and not any(word in message for word in excluded)
        )

    return test


@dataclass(frozen=True)
class _Condition:
    path: tuple[str | int, ...]
    op: str
    value: Any


def _value_of(text: str) -> Any:
    if text.startswith('"') and text.endswith('"') and len(text) >= 2:
        return text[1:-1]
    if text in ("true", "false"):
        return text == "true"
    if text == "null":
        return None
    try:
        number = float(text)
    except ValueError:
        number = math.nan
    # NaN and infinity are not numbers a pattern may compare with.
    if not math.isfinite(number):
        raise Problem("invalid", "A filter pattern compares with a value it cannot read.")
    return number


def _split_op(text: str) -> tuple[str, str, str] | None:
    """The first comparison in the text, as (left, op, right). A value may hold any operator."""
    found = [(text.find(op), op) for op in _OPS if op in text]
    if not found:
        return None
    at, op = min(found, key=lambda pair: (pair[0], -len(pair[1])))
    return text[:at].strip(), op, text[at + len(op) :].strip()


def _condition(text: str) -> _Condition:
    """One `path op value`, or a `name op value` for a space-delimited field."""
    split = _split_op(text)
    if split is None:
        raise Problem("invalid", "A filter pattern condition has no comparison.")
    left, op, right = split
    return _Condition(_path_of(left), op, _value_of(right))


def _path_of(text: str) -> tuple[str | int, ...]:
    """The steps of `$.a.b`, `$["a b"]` or `$.list[0]`, after the `$`."""
    if not text.startswith("$"):
        raise Problem("invalid", "A filter pattern path must start with $.")
    steps: list[str | int] = []
    position = 1
    while position < len(text):
        found = _STEP.match(text, position)
        if found is None:
            raise Problem("invalid", "A filter pattern path has a step it cannot read.")
        name, quoted, index = found.groups()
        if index is not None:
            steps.append(int(index))
        else:
            steps.append(name if name is not None else quoted)
        position = found.end()
    if not steps:
        raise Problem("invalid", "A filter pattern path is empty.")
    return tuple(steps)


def _fetch(document: Any, path: tuple[str | int, ...]) -> tuple[bool, Any]:
    node = document
    for step in path:
        if isinstance(step, int):
            if not isinstance(node, list) or step >= len(node):
                return False, None
            node = node[step]
        else:
            if not isinstance(node, dict) or step not in node:
                return False, None
            node = node[step]
    return True, node


def _wild(value: str, pattern: str) -> bool:
    """Whether the text matches the pattern, where `*` stands for any text. Linear, no regex."""
    parts = pattern.split("*")
    if not (value.startswith(parts[0]) and value.endswith(parts[-1])):
        return False
    if len(value) < len(parts[0]) + len(parts[-1]):
        return False
    position = len(parts[0])
    last = len(value) - len(parts[-1])
    for middle in parts[1:-1]:
        found = value.find(middle, position, last)
        if found < 0:
            return False
        position = found + len(middle)
    return position <= last


def _holds(found: bool, actual: Any, condition: _Condition) -> bool:
    if not found:
        return condition.op == "!=" and condition.value is not None
    expected = condition.value
    if isinstance(expected, str) and isinstance(actual, str) and condition.op in ("=", "!="):
        equal = _wild(actual, expected) if "*" in expected else actual == expected
        return equal if condition.op == "=" else not equal
    if (
        isinstance(expected, float)
        and isinstance(actual, (int, float))
        and not isinstance(actual, bool)
    ):
        left, right = float(actual), expected
    elif expected is None or isinstance(expected, bool):
        equal = actual == expected
        return equal if condition.op == "=" else (not equal if condition.op == "!=" else False)
    else:
        return condition.op == "!=" if not isinstance(actual, type(expected)) else False
    return {
        "=": left == right,
        "!=": left != right,
        "<": left < right,
        "<=": left <= right,
        ">": left > right,
        ">=": left >= right,
    }[condition.op]


def _json_test(text: str) -> Test:
    if not text.endswith("}"):
        raise Problem("invalid", "A JSON filter pattern must end with }.")
    inner = text[1:-1].strip()
    if "(" in inner or ")" in inner:
        raise Problem("invalid", "Parentheses are not allowed in a JSON filter pattern.")
    clauses: list[list[_Condition]] = []
    for alternative in inner.split("||"):
        clauses.append([_condition(part.strip()) for part in alternative.split("&&")])

    def test(message: str) -> bool:
        try:
            document = json.loads(message)
        except (ValueError, RecursionError):
            # A message that is not JSON, or nests too deep to read, matches nothing.
            return False
        return any(all(_holds(*_fetch(document, c.path), c) for c in clause) for clause in clauses)

    return test


def _fields(message: str) -> list[str]:
    fields: list[str] = []
    index, size = 0, len(message)
    while index < size:
        if message[index].isspace():
            index += 1
            continue
        if message[index] in '"[':
            close = '"' if message[index] == '"' else "]"
            end = message.find(close, index + 1)
            end = size if end < 0 else end
            fields.append(message[index + 1 : end])
            index = end + 1
            continue
        end = index
        while end < size and not message[end].isspace():
            end += 1
        fields.append(message[index:end])
        index = end
    return fields


def _fields_test(text: str) -> Test:
    if not text.endswith("]"):
        raise Problem("invalid", "A space-delimited filter pattern must end with ].")
    items = [item.strip() for item in text[1:-1].split(",")]
    wildcard = [index for index, item in enumerate(items) if item == "..."]
    if len(wildcard) > 1 or (wildcard and wildcard[0] not in (0, len(items) - 1)):
        raise Problem(
            "invalid", "... may only stand at the start or at the end of a space-delimited pattern."
        )
    conditions: list[_Condition | None] = []
    for item in items:
        if item == "...":
            continue
        split = _split_op(item)
        conditions.append(None if split is None else _Condition((), split[1], _value_of(split[2])))
    at_start = bool(wildcard) and wildcard[0] == 0

    def test(message: str) -> bool:
        fields = _fields(message)
        if not wildcard:
            if len(fields) != len(conditions):
                return False
            chosen = fields
        elif len(fields) < len(conditions):
            return False
        elif at_start:
            chosen = fields[len(fields) - len(conditions) :]
        else:
            chosen = fields[: len(conditions)]
        return all(
            c is None or _field_holds(value, c) for value, c in zip(chosen, conditions, strict=True)
        )

    return test


def _field_holds(value: str, condition: _Condition) -> bool:
    expected = condition.value
    if isinstance(expected, float):
        try:
            actual = float(value)
        except ValueError:
            return condition.op == "!="
        return _holds(True, actual, condition)
    return _holds(True, value, condition)
