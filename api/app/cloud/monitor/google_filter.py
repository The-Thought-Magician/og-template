"""Google's filter language: the advanced logs filter of Cloud Logging, and the `filter` of
Cloud Monitoring's timeSeries, sinks, exclusions, log metrics and alert log matches.

A filter is a list of restrictions joined by AND, OR, NOT (or `-`), with parentheses. A restriction
is `field OP value`, where OP is one of = != < <= > >= : =~ !~, or a bare value, which matches any
string field. The text is read once into a tree (`parse`), and the tree is run over rows as a
list of flags (`evaluate`). Text from a client never goes into SQL. A regular expression runs in
its own process, through `patterns.Matcher`, with its time limit.
"""

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from app.cloud.monitor import patterns
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem

MAX_LENGTH = 20_000
MAX_DEPTH = 20

_TOKEN = re.compile(
    r'\s*(?:(?P<text>"(?:[^"\\]|\\.)*")|(?P<op>!=|<=|>=|=~|!~|[=<>:()\-])'
    r"|(?P<word>[A-Za-z0-9_*@+/][A-Za-z0-9_.\-/*@+]*)|(?P<bad>\S))"
)
_OPERATORS = ("=", "!=", "<", "<=", ">", ">=", ":", "=~", "!~")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}")
# Severity is an ordered scale, so `severity >= ERROR` compares the scale, not the letters.
SEVERITY = {
    "DEFAULT": 0,
    "DEBUG": 100,
    "INFO": 200,
    "NOTICE": 300,
    "WARNING": 400,
    "ERROR": 500,
    "CRITICAL": 600,
    "ALERT": 700,
    "EMERGENCY": 800,
}


def _tokens(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    # Every character that is not a space is a token (the last alternative takes any other), so
    # the matches follow one another through the text.
    for match in _TOKEN.finditer(text.rstrip()):
        if match.group("text") is not None:
            raw = match.group("text")[1:-1]
            found.append(("text", re.sub(r"\\(.)", r"\1", raw)))
        elif match.group("op") is not None:
            found.append(("op", match.group("op")))
        elif match.group("word") is not None:
            found.append(("word", match.group("word")))
        else:
            raise Problem("invalid", "The filter has a character it does not know.")
    return found


class _Reader:
    """A recursive-descent reader over the tokens. `depth` counts the nesting, for the limit."""

    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.at = 0

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def take(self) -> tuple[str, str]:
        token = self.peek()
        if token is None:
            raise Problem("invalid", "The filter ends too soon.")
        self.at += 1
        return token

    def or_expr(self, depth: int) -> tuple[Any, ...]:
        _check_depth(depth)
        parts = [self.and_expr(depth)]
        while self.peek() == ("word", "OR"):
            self.take()
            parts.append(self.and_expr(depth))
        return parts[0] if len(parts) == 1 else ("or", parts)

    def and_expr(self, depth: int) -> tuple[Any, ...]:
        parts = [self.unary(depth)]
        while True:
            token = self.peek()
            if token is None or token in (("word", "OR"), ("op", ")")):
                break
            if token == ("word", "AND"):
                self.take()
            parts.append(self.unary(depth))
        return parts[0] if len(parts) == 1 else ("and", parts)

    def unary(self, depth: int) -> tuple[Any, ...]:
        # A chain of NOT or - nests as deep as any parenthesis, so it is counted the same way.
        _check_depth(depth)
        token = self.peek()
        if token in (("word", "NOT"), ("op", "-")):
            self.take()
            return ("not", self.unary(depth + 1))
        return self.primary(depth)

    def primary(self, depth: int) -> tuple[Any, ...]:
        token = self.take()
        if token == ("op", "("):
            inner = self.or_expr(depth + 1)
            # Looked at, not taken: take() at the end would say the filter ends too soon.
            if self.peek() != ("op", ")"):
                raise Problem("invalid", "A parenthesis is not closed.")
            self.take()
            return inner
        if token[0] not in ("word", "text"):
            raise Problem("invalid", "The filter has a word where a value should be.")
        following = self.peek()
        if following is not None and following[0] == "op" and following[1] in _OPERATORS:
            self.take()
            value = self.take()
            if value[0] not in ("word", "text"):
                raise Problem("invalid", "The filter has an operator with no value.")
            return ("cmp", token[1], following[1], value[1])
        return ("global", token[1])


def _check_depth(depth: int) -> None:
    if depth > MAX_DEPTH:
        raise Problem("invalid", f"The filter nests deeper than {MAX_DEPTH}.")


def parse(text: str) -> tuple[Any, ...] | None:
    """The tree of a filter. An empty filter is None, which keeps every row."""
    if text is None:
        return None
    if not isinstance(text, str):
        raise Problem("invalid", "The filter must be text.")
    if len(text) > MAX_LENGTH:
        raise Problem("too_large", f"The filter is longer than {MAX_LENGTH} characters.")
    tokens = _tokens(text)
    if not tokens:
        return None
    reader = _Reader(tokens)
    tree = reader.or_expr(0)
    if reader.peek() is not None:
        raise Problem("invalid", "The filter has words after its end.")
    return tree


def field(row: Mapping[str, Any], path: str) -> Any:
    """The value at a dotted path, None when a step is missing or runs into a list. A list is
    returned as it is, and `_compare` tests each of its items."""
    value: Any = row
    for step in path.split("."):
        if isinstance(value, Mapping):
            value = value.get(step)
        else:
            return None
    return value


def _values(row: Mapping[str, Any]) -> list[str]:
    """Every string, number and boolean in the row, for a bare value."""
    found: list[str] = []
    stack: list[Any] = [row]
    while stack:
        item = stack.pop()
        if isinstance(item, Mapping):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
        elif item is not None:
            found.append(str(item))
    return found


def _moment(text: str) -> datetime | None:
    """A date or a time as an aware moment. A date with no zone is read as UTC, so it can be
    compared with a time that has one."""
    if not _ISO.match(text):
        return None
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _compare(found: Any, op: str, text: str) -> bool:
    """One comparison of one value. Numbers compare as numbers, timestamps as moments."""
    if isinstance(found, list):
        return any(_compare(item, op, text) for item in found)
    if isinstance(found, Mapping):
        return False
    if op == ":":
        # The has operator: the text is found inside the value, in any case.
        return text == "*" or text.lower() in str(found).lower()
    if isinstance(found, bool):
        left, right = str(found).lower(), text.lower()
    elif isinstance(found, int | float):
        try:
            left, right = float(found), float(text)
        except ValueError:
            left, right = str(found), text
    else:
        left, right = str(found), text
        if _ISO.match(left) and _moment(left) is not None and _moment(text) is not None:
            left_moment, right_moment = _moment(left), _moment(text)
            return _order(left_moment, op, right_moment)
    return _order(left, op, right)


def _order(left: Any, op: str, right: Any) -> bool:
    if op == "=":
        return left == right
    if op == "!=":
        return left != right
    if op == "<":
        return left < right
    if op == "<=":
        return left <= right
    if op == ">":
        return left > right
    return left >= right


def _leaf(node: tuple[Any, ...], row: Mapping[str, Any]) -> bool:
    if node[0] == "global":
        return any(node[1] in value for value in _values(row))
    _, path, op, text = node
    if op == ":" and text == "*":
        return field(row, path) is not None
    found = field(row, path)
    if found is None:
        return op == "!="
    scale = op in ("=", "!=", "<", "<=", ">", ">=") and path == "severity"
    if scale and str(found).upper() in SEVERITY and text.upper() in SEVERITY:
        return _order(SEVERITY[str(found).upper()], op, SEVERITY[text.upper()])
    return _compare(found, op, text)


def regex_leaves(tree: tuple[Any, ...] | None) -> list[tuple[str, str, bool]]:
    """Each `=~` or `!~` restriction in the tree: (path, pattern, negated)."""
    found: list[tuple[str, str, bool]] = []
    stack: list[tuple[Any, ...]] = [tree] if tree is not None else []
    while stack:
        node = stack.pop()
        if node[0] in ("and", "or"):
            stack.extend(node[1])
        elif node[0] == "not":
            stack.append(node[1])
        elif node[0] == "cmp" and node[2] in ("=~", "!~"):
            found.append((node[1], node[3], node[2] == "!~"))
    return found


def _text_of(found: Any) -> str:
    """The text a regular expression is matched with. A missing value is empty; 0 and false are
    kept as their text, not dropped."""
    if found is None:
        return ""
    return str(found)


async def evaluate(
    tree: tuple[Any, ...] | None, rows: Sequence[Mapping[str, Any]], budget: Budget
) -> list[bool]:
    """Whether each row passes the filter, in the same order as the rows."""
    if tree is None:
        return [True] * len(rows)
    budget.check_time()
    regex: dict[tuple[str, str], list[bool]] = {}
    for path, source, _ in regex_leaves(tree):
        if (path, source) not in regex:
            subjects = [_text_of(field(row, path)) for row in rows]
            async with patterns.Matcher(source) as matcher:
                regex[(path, source)] = await matcher.matches(subjects, budget)
    return [_eval(tree, index, rows, regex) for index in range(len(rows))]


def _eval(
    node: tuple[Any, ...],
    index: int,
    rows: Sequence[Mapping[str, Any]],
    regex: Mapping[tuple[str, str], list[bool]],
) -> bool:
    kind = node[0]
    if kind == "and":
        return all(_eval(part, index, rows, regex) for part in node[1])
    if kind == "or":
        return any(_eval(part, index, rows, regex) for part in node[1])
    if kind == "not":
        return not _eval(node[1], index, rows, regex)
    if kind == "cmp" and node[2] in ("=~", "!~"):
        hit = regex[(node[1], node[3])][index]
        return hit if node[2] == "=~" else not hit
    return _leaf(node, rows[index])
