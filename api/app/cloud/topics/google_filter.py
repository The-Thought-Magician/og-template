"""Pub/Sub subscription filters: the whole language the docs give, over the message attributes.

A filter is read once into a small tree and checked against each message's attributes. Forms:
`attributes:KEY` (the key is there), `attributes.KEY = "v"` and `!=`, `hasPrefix(attributes.KEY,
"v")`, `NOT`, unary `-`, `AND`, `OR`, and parentheses. A key in quotes takes any text, as in
`attributes:"iana.org/language_tag"`. `NOT` and `-` bind tightest, then `AND`, then `OR`.
"""

import functools
import json
import re
from typing import Any

MAX_DEPTH = 64
TOKEN = re.compile(
    r'\s*(?:(?P<string>"(?:[^"\\]|\\.)*")|(?P<word>[A-Za-z_][A-Za-z0-9_]*)|(?P<op>!=|[=:.(),-]))'
)


class FilterError(ValueError):
    """A filter that the docs' language does not allow. The message says where."""


def _tokens(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    pos = 0
    text = text.rstrip()
    while pos < len(text):
        found = TOKEN.match(text, pos)
        if found is None:
            raise FilterError(f"The filter has a character it does not know at {pos + 1}.")
        pos = found.end()
        kind = found.lastgroup or ""
        value = found.group(kind)
        if kind == "string":
            try:
                value = json.loads(value)
            except ValueError:
                raise FilterError("A string in the filter is not valid.") from None
        out.append((kind, value))
    return out


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.at = 0
        self.depth = 0

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def _next(self) -> tuple[str, str]:
        found = self._peek()
        if found is None:
            raise FilterError("The filter ends too early.")
        self.at += 1
        return found

    def _take(self, kind: str, value: str | None = None) -> str:
        found = self._next()
        if found[0] != kind or (value is not None and found[1] != value):
            raise FilterError(f"The filter needs {value or kind} here.")
        return found[1]

    def _is(self, value: str) -> bool:
        found = self._peek()
        return found is not None and found[1] == value and found[0] in ("word", "op")

    def parse(self) -> tuple[Any, ...] | None:
        if not self.tokens:
            return None
        node = self._or()
        if self._peek() is not None:
            raise FilterError("The filter has text after its end.")
        return node

    def _or(self) -> tuple[Any, ...]:
        node = self._and()
        while self._is("OR"):
            self.at += 1
            node = ("or", node, self._and())
        return node

    def _and(self) -> tuple[Any, ...]:
        node = self._unary()
        while self._is("AND"):
            self.at += 1
            node = ("and", node, self._unary())
        return node

    def _unary(self) -> tuple[Any, ...]:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise FilterError("The filter is nested too deeply.")
        try:
            if self._is("NOT") or self._is("-"):
                self.at += 1
                return ("not", self._unary())
            return self._primary()
        finally:
            self.depth -= 1

    def _primary(self) -> tuple[Any, ...]:
        if self._is("("):
            self.at += 1
            node = self._or()
            self._take("op", ")")
            return node
        if self._is("hasPrefix"):
            self.at += 1
            self._take("op", "(")
            key = self._attribute()
            self._take("op", ",")
            value = self._take("string")
            self._take("op", ")")
            return ("prefix", key, value)
        key = self._attribute_with_compare()
        return key

    def _key(self) -> str:
        kind, value = self._next()
        if kind in ("word", "string"):
            return value
        raise FilterError("An attribute needs a key after it.")

    def _attribute(self) -> str:
        self._take("word", "attributes")
        sep = self._next()
        if sep not in (("op", "."), ("op", ":")):
            raise FilterError("An attribute is written attributes.KEY or attributes:KEY.")
        return self._key()

    def _attribute_with_compare(self) -> tuple[Any, ...]:
        self._take("word", "attributes")
        sep = self._next()
        if sep == ("op", ":"):
            return ("has", self._key())
        if sep != ("op", "."):
            raise FilterError("An attribute is written attributes.KEY or attributes:KEY.")
        key = self._key()
        op = self._next()
        if op not in (("op", "="), ("op", "!=")):
            raise FilterError("A comparison needs = or != after attributes.KEY.")
        value = self._take("string")
        return ("eq" if op[1] == "=" else "ne", key, value)


@functools.lru_cache(maxsize=256)
def compile_filter(text: str) -> tuple[Any, ...] | None:
    """The tree of a filter, or None for an empty filter, which takes every message."""
    if text == "":
        return None
    return _Parser(_tokens(text)).parse()


def check(text: str) -> None:
    """Raises FilterError when the filter is not in the language."""
    compile_filter(text)


def _holds(node: tuple[Any, ...], attributes: dict[str, str]) -> bool:
    kind = node[0]
    if kind == "and":
        return _holds(node[1], attributes) and _holds(node[2], attributes)
    if kind == "or":
        return _holds(node[1], attributes) or _holds(node[2], attributes)
    if kind == "not":
        return not _holds(node[1], attributes)
    key = node[1]
    if kind == "has":
        return key in attributes
    if key not in attributes:
        # A comparison on a missing key is false, and so is its != (the key must be there).
        return False
    value = attributes[key]
    if kind == "eq":
        return value == node[2]
    if kind == "ne":
        return value != node[2]
    return value.startswith(node[2])  # kind == "prefix"


def matches(text: str, attributes: dict[str, str]) -> bool:
    """Whether a message with these attributes passes the subscription's filter."""
    node = compile_filter(text)
    return node is None or _holds(node, attributes)
