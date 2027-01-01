"""The `filter` and `orderBy` of the list calls: a small part of Google's filter language.

The facts file does not confirm the full syntax, so this takes what the official client sends and
what people write by hand: comparisons `field = value`, `!=`, `:` (contains, or `*` for set),
`<`, `<=`, `>`, `>=`, joined by AND (or a space) and OR, with NOT or `-` and parentheses. A word
with no comparison is refused. Times compare as times.
"""

import re
from collections.abc import Callable
from datetime import datetime
from typing import Any

from app.cloud.secrets.google_values import bad, parse_time

Record = dict[str, Any]
Predicate = Callable[[Record], bool]
TOKEN = re.compile(
    r"\s*(?:(?P<open>\()|(?P<close>\))|(?P<op>!=|<=|>=|=|:|<|>)"
    r"|(?P<text>\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*')"
    r"|(?P<neg>-(?=[A-Za-z_(]))|(?P<word>[^\s()=!<>\"']+))"
)
PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*")
OPERATORS: dict[str, Callable[[Any, Any], bool]] = {
    "=": lambda have, want: have == want,
    "!=": lambda have, want: have != want,
    "<": lambda have, want: have < want,
    "<=": lambda have, want: have <= want,
    ">": lambda have, want: have > want,
    ">=": lambda have, want: have >= want,
}


def _tokens(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    position = 0
    text = text.rstrip()
    while position < len(text):
        match = TOKEN.match(text, position)
        if match is None:
            raise bad("The filter is not valid.")
        position = match.end()
        kind, value = next((k, v) for k, v in match.groupdict().items() if v is not None)
        found.append((kind, value))
    return found


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.at = 0

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def _take(self) -> tuple[str, str]:
        token = self._peek()
        if token is None:
            raise bad("The filter is not valid.")
        self.at += 1
        return token

    def _take_kind(self, kind: str) -> tuple[str, str]:
        token = self._take()
        if token[0] != kind:
            raise bad("The filter is not valid.")
        return token

    def _keyword(self, word: str) -> bool:
        token = self._peek()
        if token is not None and token[0] == "word" and token[1].upper() == word:
            self.at += 1
            return True
        return False

    def expr(self) -> Predicate:
        parts = [self.term()]
        while self._keyword("OR"):
            parts.append(self.term())
        return lambda record: any(part(record) for part in parts)

    def term(self) -> Predicate:
        parts = [self.factor()]
        while self._starts_factor():
            self._keyword("AND")
            parts.append(self.factor())
        return lambda record: all(part(record) for part in parts)

    def _starts_factor(self) -> bool:
        token = self._peek()
        if token is None or token[0] == "close":
            return False
        return not (token[0] == "word" and token[1].upper() == "OR")

    def factor(self) -> Predicate:
        token = self._peek()
        if self._keyword("NOT") or (token is not None and token[0] == "neg"):
            if token is not None and token[0] == "neg":
                self.at += 1
            inner = self.factor()
            return lambda record: not inner(record)
        return self.atom()

    def atom(self) -> Predicate:
        token = self._take()
        if token[0] == "open":
            inner = self.expr()
            self._take_kind("close")
            return inner
        if token[0] != "word":
            raise bad("The filter is not valid.")
        if ":" in token[1]:
            # `field:value` written without spaces.
            field, _, wanted = token[1].partition(":")
            if PATH.fullmatch(field) is None or not wanted:
                raise bad("The filter is not valid.")
            return _comparison(field, ":", wanted)
        if PATH.fullmatch(token[1]) is None:
            raise bad("The filter is not valid.")
        operator = self._take_kind("op")
        value = self._take()
        if value[0] not in ("word", "text"):
            raise bad("The filter is not valid.")
        return _comparison(token[1], operator[1], _unquote(value))


def _unquote(token: tuple[str, str]) -> str:
    if token[0] == "text":
        return re.sub(r"\\(.)", r"\1", token[1][1:-1])
    return token[1]


def _comparison(field: str, operator: str, want: str) -> Predicate:
    def check(record: Record) -> bool:
        have = record.get(field)
        if have is None:
            return False
        if operator == ":":
            if want == "*":
                return True
            return isinstance(have, str) and want.lower() in have.lower()
        wanted: Any = want
        if isinstance(have, datetime):
            wanted = parse_time(want, "A filter time")
        elif isinstance(have, int):
            wanted = _number(want)
        return OPERATORS[operator](have, wanted)

    return check


def _number(text: str) -> int:
    try:
        return int(text)
    except ValueError:
        raise bad("The filter is not valid.") from None


def compile_filter(text: str | None) -> Predicate | None:
    """None when there is no filter; every record passes then."""
    if not text or not text.strip():
        return None
    parser = _Parser(_tokens(text))
    predicate = parser.expr()
    if parser.at != len(parser.tokens):
        raise bad("The filter is not valid.")
    return predicate


def compile_order(text: str | None, allowed: frozenset[str]) -> list[tuple[str, bool]]:
    """`field` or `field desc`, comma separated. Returns (field, descending) pairs."""
    if not text or not text.strip():
        return []
    order: list[tuple[str, bool]] = []
    for part in text.split(","):
        words = part.split()
        if not words or len(words) > 2 or words[0] not in allowed:
            raise bad(f"orderBy can only sort by {', '.join(sorted(allowed))}.")
        direction = words[1].lower() if len(words) == 2 else "asc"
        if direction not in ("asc", "desc"):
            raise bad("orderBy must say asc or desc after a field.")
        order.append((words[0], direction == "desc"))
    return order


def sort_records(records: list[Record], order: list[tuple[str, bool]]) -> list[Record]:
    """Stable, one key at a time from the last to the first; missing values sort last."""
    for field, descending in reversed(order):
        present = [item for item in records if field in item]
        absent = [item for item in records if field not in item]
        present.sort(key=lambda item: item[field], reverse=descending)
        records = present + absent
    return records
