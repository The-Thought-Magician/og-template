"""The SQL filter of a subscription rule, and the SQL action that follows it.

The grammar is the part of Azure's SQL filter that the client can use: predicates (AND, OR, NOT,
comparisons, IS NULL, IN, LIKE, EXISTS) over values (numbers, strings, TRUE, FALSE, NULL,
properties, + - * / %, newid(), property(name)). An action is SET name = value, separated by
commas or semicolons.

A value that is unknown is None. AND, OR and NOT then follow SQL's three-valued logic, and a rule
fits only when its filter is TRUE, never when it is UNKNOWN.

Property names are case-insensitive. `sys.Label` reads a system property, and `user.x` or a bare
name reads an application property. A system property the message does not have raises
FilterException, as the facts file gives (not confirmed against Azure). A missing application
property is unknown.

The parsed form is a tuple tree, so it can be cached: ("cmp", op, left, right) and so on.
"""

from __future__ import annotations

import math
import operator
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

__all__ = [
    "Bag",
    "FilterError",
    "FilterException",
    "assign",
    "evaluate",
    "matches",
    "parse",
    "parse_action",
]

INT_MIN = -(2**63)
INT_MAX = 2**63 - 1
KEYWORDS = frozenset(
    {"AND", "OR", "NOT", "IS", "NULL", "IN", "LIKE", "ESCAPE", "EXISTS", "TRUE", "FALSE", "SET"}
)
COMPARISONS = frozenset({"=", "<>", "!=", ">", ">=", "<", "<="})
FUNCTIONS = {"newid": 0, "property": 1, "p": 1}

_TOKEN = re.compile(
    r"""\s+
    |(?P<string>'(?:[^']|'')*')
    |(?P<delimited>\[(?:[^\]]|\]\])*\])
    |(?P<quoted>"[^"]*")
    |(?P<number>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
    |(?P<word>[A-Za-z_][A-Za-z0-9_]*)
    |(?P<op><>|!=|>=|<=|[=<>+*/%(),.;-])
    """,
    re.VERBOSE,
)


class FilterError(ValueError):
    """The text is not a filter or an action that the grammar accepts."""


class FilterException(Exception):
    """A filter reads a system property the message does not have. The rule does not fit."""


@dataclass
class Bag:
    """The values a filter reads. `system` holds only the system properties the message has,
    under lower-case names. `user` holds the application properties, lower-cased too."""

    system: dict[str, Any] = field(default_factory=dict)
    user: dict[str, Any] = field(default_factory=dict)


def _tokens(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if match is None:
            raise FilterError(f"Unexpected character at {pos}.")
        pos = match.end()
        if match.lastgroup is not None:
            found.append((match.lastgroup, match.group()))
    return found


class _Parser:
    def __init__(self, text: str) -> None:
        self._tokens = _tokens(text)
        self._at = 0

    def peek(self, ahead: int = 0) -> tuple[str, str] | None:
        index = self._at + ahead
        return self._tokens[index] if index < len(self._tokens) else None

    def at_end(self) -> bool:
        return self._at >= len(self._tokens)

    def _keyword(self, ahead: int = 0) -> str | None:
        token = self.peek(ahead)
        if token is not None and token[0] == "word" and token[1].upper() in KEYWORDS:
            return token[1].upper()
        return None

    def take_word(self, word: str) -> bool:
        if self._keyword() == word:
            self._at += 1
            return True
        return False

    def take_op(self, text: str) -> bool:
        token = self.peek()
        if token is not None and token[0] == "op" and token[1] == text:
            self._at += 1
            return True
        return False

    def expect_op(self, text: str) -> None:
        if not self.take_op(text):
            raise FilterError(f"Expected {text}.")

    def or_(self) -> tuple:
        node = self._and()
        while self.take_word("OR"):
            node = ("or", node, self._and())
        return node

    def _and(self) -> tuple:
        node = self._not()
        while self.take_word("AND"):
            node = ("and", node, self._not())
        return node

    def _not(self) -> tuple:
        if self.take_word("NOT"):
            return ("not", self._not())
        return self._comparison()

    def _comparison(self) -> tuple:
        left = self.sum_()
        token = self.peek()
        if token is not None and token[0] == "op" and token[1] in COMPARISONS:
            self._at += 1
            op = "<>" if token[1] == "!=" else token[1]
            return ("cmp", op, left, self.sum_())
        if self.take_word("IS"):
            negated = self.take_word("NOT")
            if not self.take_word("NULL"):
                raise FilterError("Expected NULL after IS.")
            return ("isnull", left, negated)
        negated = False
        if self._keyword() == "NOT" and self._keyword(1) in ("IN", "LIKE"):
            self._at += 1
            negated = True
        if self.take_word("IN"):
            self.expect_op("(")
            items = [self.sum_()]
            while self.take_op(","):
                items.append(self.sum_())
            self.expect_op(")")
            return ("in", left, tuple(items), negated)
        if self.take_word("LIKE"):
            pattern = self.sum_()
            escape = self.sum_() if self.take_word("ESCAPE") else None
            return ("like", left, pattern, escape, negated)
        return left

    def sum_(self) -> tuple:
        node = self._product()
        while True:
            token = self.peek()
            if token is None or token[0] != "op" or token[1] not in ("+", "-"):
                return node
            self._at += 1
            node = ("arith", token[1], node, self._product())

    def _product(self) -> tuple:
        node = self._unary()
        while True:
            token = self.peek()
            if token is None or token[0] != "op" or token[1] not in ("*", "/", "%"):
                return node
            self._at += 1
            node = ("arith", token[1], node, self._unary())

    def _unary(self) -> tuple:
        if self.take_op("-"):
            return ("neg", self._unary())
        if self.take_op("+"):
            return self._unary()
        return self._primary()

    def _primary(self) -> tuple:
        token = self.peek()
        if token is None:
            raise FilterError("The text ends too soon.")
        kind, text = token
        if kind == "number":
            self._at += 1
            return ("lit", _number(text))
        if kind == "string":
            self._at += 1
            return ("lit", text[1:-1].replace("''", "'"))
        if kind == "op" and text == "(":
            self._at += 1
            node = self.or_()
            self.expect_op(")")
            return node
        if kind == "word" and text.upper() in ("TRUE", "FALSE", "NULL"):
            self._at += 1
            return ("lit", {"TRUE": True, "FALSE": False, "NULL": None}[text.upper()])
        if kind == "word" and text.upper() == "EXISTS":
            self._at += 1
            self.expect_op("(")
            scope, name = self.name()
            self.expect_op(")")
            return ("exists", scope, name)
        if kind == "word" and self.peek(1) == ("op", "(") and text.lower() in FUNCTIONS:
            return self._call()
        if kind in ("word", "delimited", "quoted"):
            scope, name = self.name()
            return ("prop", scope, name)
        raise FilterError("A value is not right.")

    def _call(self) -> tuple:
        name = self._tokens[self._at][1].lower()
        self._at += 2
        args: list[tuple] = []
        if not self.take_op(")"):
            args.append(self.or_())
            while self.take_op(","):
                args.append(self.or_())
            self.expect_op(")")
        if len(args) != FUNCTIONS[name]:
            raise FilterError(f"{name}() takes {FUNCTIONS[name]} arguments.")
        return ("func", name, tuple(args))

    def name(self) -> tuple[str, str]:
        """A property reference: an optional sys. or user. scope, then the name."""
        token = self.peek()
        if token is None:
            raise FilterError("A property name is missing.")
        is_scope = token[0] == "word" and token[1].lower() in ("sys", "user")
        if is_scope and self.peek(1) == ("op", "."):
            self._at += 2
            return token[1].lower(), self._plain_name()
        return "user", self._plain_name()

    def _plain_name(self) -> str:
        token = self.peek()
        if token is None:
            raise FilterError("A property name is missing.")
        kind, text = token
        if kind == "word" and text.upper() not in KEYWORDS:
            self._at += 1
            return text
        if kind == "delimited":
            self._at += 1
            return text[1:-1].replace("]]", "]")
        if kind == "quoted":
            self._at += 1
            return text[1:-1]
        raise FilterError("A property name is not right.")


def _number(text: str) -> int | float:
    if re.fullmatch(r"\d+", text):
        value = int(text)
        if value > INT_MAX:
            raise FilterError("A whole number is too big.")
        return value
    return float(text)


def _is_condition(node: tuple) -> bool:
    if node[0] == "lit":
        return node[1] is None or isinstance(node[1], bool)
    return node[0] in ("cmp", "isnull", "in", "like", "exists", "and", "or", "not")


@lru_cache(maxsize=1024)
def parse(text: str) -> tuple:
    """Parses a filter. The result is a condition, or FilterError says why it is not one."""
    parser = _Parser(text)
    node = parser.or_()
    if not parser.at_end():
        raise FilterError("Text is left over at the end.")
    if not _is_condition(node):
        raise FilterError("The filter is not a condition.")
    return node


@lru_cache(maxsize=1024)
def parse_action(text: str) -> tuple[tuple[str, tuple], ...]:
    """Parses an action: SET name = value, one or more, as (name, value) pairs in order."""
    parser = _Parser(text)
    assignments: list[tuple[str, tuple]] = []
    while not parser.at_end():
        if not parser.take_word("SET"):
            raise FilterError("An action starts with SET.")
        while True:
            scope, name = parser.name()
            if scope == "sys":
                raise FilterError("An action sets application properties only.")
            parser.expect_op("=")
            assignments.append((name, parser.or_()))
            if not parser.take_op(","):
                break
        parser.take_op(";")
    if not assignments:
        raise FilterError("The action sets nothing.")
    return tuple(assignments)


def evaluate(node: tuple, bag: Bag) -> Any:
    """The value of a parsed node against a bag. None is unknown."""
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "prop":
        return _read(node[1], node[2], bag)
    if kind == "exists":
        return _present(node[1], node[2], bag)
    if kind == "func":
        return _call(node[1], node[2], bag)
    if kind == "neg":
        return _negate(evaluate(node[1], bag))
    if kind == "arith":
        return _arith(node[1], evaluate(node[2], bag), evaluate(node[3], bag))
    if kind == "cmp":
        return _compare(node[1], evaluate(node[2], bag), evaluate(node[3], bag))
    if kind == "isnull":
        return (evaluate(node[1], bag) is None) != node[2]
    if kind == "in":
        value = evaluate(node[1], bag)
        verdict = _any_equal(value, [evaluate(item, bag) for item in node[2]])
        return _not(verdict) if node[3] else verdict
    if kind == "like":
        value = evaluate(node[1], bag)
        pattern = evaluate(node[2], bag)
        escape = None if node[3] is None else evaluate(node[3], bag)
        verdict = _like(value, pattern, escape)
        return _not(verdict) if node[4] else verdict
    if kind == "and":
        return _and(_truth(evaluate(node[1], bag)), _truth(evaluate(node[2], bag)))
    if kind == "or":
        return _or(_truth(evaluate(node[1], bag)), _truth(evaluate(node[2], bag)))
    return _not(_truth(evaluate(node[1], bag)))


def matches(node: tuple, bag: Bag) -> bool:
    """Whether a filter fits: only a TRUE result counts, so UNKNOWN does not fit."""
    return evaluate(node, bag) is True


def assign(assignments: tuple[tuple[str, tuple], ...], bag: Bag) -> list[tuple[str, Any]]:
    """The new values of an action. Every value is read from the bag as it was, as in SQL UPDATE."""
    return [(name, evaluate(expr, bag)) for name, expr in assignments]


def _read(scope: str, name: str, bag: Bag) -> Any:
    key = name.lower()
    if scope == "sys":
        if key not in bag.system:
            raise FilterException(f"The message has no system property {name}.")
        return bag.system[key]
    return bag.user.get(key)


def _present(scope: str, name: str, bag: Bag) -> bool:
    key = name.lower()
    if scope == "sys":
        return key in bag.system
    return bag.user.get(key) is not None


def _call(name: str, args: tuple, bag: Bag) -> Any:
    if name == "newid":
        return str(uuid.uuid4())
    wanted = evaluate(args[0], bag)
    if not isinstance(wanted, str):
        return None
    return bag.user.get(wanted.lower())


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _int_or_none(value: int | float) -> int | float | None:
    if isinstance(value, int) and not INT_MIN <= value <= INT_MAX:
        return None
    return value


def _negate(value: Any) -> Any:
    if not _is_number(value):
        return None
    return _int_or_none(-value)


def _arith(op: str, left: Any, right: Any) -> Any:
    if not (_is_number(left) and _is_number(right)):
        return None
    if op == "+":
        return _int_or_none(left + right)
    if op == "-":
        return _int_or_none(left - right)
    if op == "*":
        return _int_or_none(left * right)
    if right == 0:
        # A division by zero is unknown here. The client's filter does not say what Azure does.
        return None
    if op == "/":
        return _int_or_none(_divide(left, right))
    if isinstance(left, int) and isinstance(right, int):
        return left - right * _divide(left, right)
    return math.fmod(left, right)


def _divide(left: int | float, right: int | float) -> int | float:
    """Integer division rounds toward zero, as SQL does. Other numbers divide as they are."""
    if isinstance(left, int) and isinstance(right, int):
        quotient = abs(left) // abs(right)
        return -quotient if (left < 0) != (right < 0) else quotient
    return left / right


_COMPARISONS: dict[str, Callable[[Any, Any], bool]] = {
    "=": operator.eq,
    "<>": operator.ne,
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
}


def _compare(op: str, left: Any, right: Any) -> bool | None:
    if left is None or right is None:
        return None
    if _is_number(left) and _is_number(right):
        pass
    elif isinstance(left, str) and isinstance(right, str):
        pass
    elif isinstance(left, bool) and isinstance(right, bool) and op in ("=", "<>"):
        pass
    else:
        # Values of different kinds do not compare: the answer is unknown.
        return None
    return _COMPARISONS[op](left, right)


def _any_equal(value: Any, items: list[Any]) -> bool | None:
    if value is None:
        return None
    unknown = False
    for item in items:
        verdict = _compare("=", value, item)
        if verdict is True:
            return True
        if verdict is None:
            unknown = True
    return None if unknown else False


def _like(value: Any, pattern: Any, escape: Any) -> bool | None:
    if value is None or pattern is None:
        return None
    if not isinstance(value, str) or not isinstance(pattern, str):
        return None
    if escape is not None and (not isinstance(escape, str) or len(escape) != 1):
        return None
    return _pattern(pattern, escape).fullmatch(value) is not None


@lru_cache(maxsize=256)
def _pattern(text: str, escape: str | None) -> re.Pattern[str]:
    """A LIKE pattern as a regular expression: % is any run, _ is one character."""
    parts: list[str] = []
    at = 0
    while at < len(text):
        char = text[at]
        if escape is not None and char == escape and at + 1 < len(text):
            parts.append(re.escape(text[at + 1]))
            at += 2
            continue
        parts.append(".*" if char == "%" else "." if char == "_" else re.escape(char))
        at += 1
    return re.compile("".join(parts), re.DOTALL)


def _truth(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _and(left: bool | None, right: bool | None) -> bool | None:
    if left is False or right is False:
        return False
    if left is None or right is None:
        return None
    return True


def _or(left: bool | None, right: bool | None) -> bool | None:
    if left is True or right is True:
        return True
    if left is None or right is None:
        return None
    return False


def _not(value: bool | None) -> bool | None:
    return None if value is None else not value
