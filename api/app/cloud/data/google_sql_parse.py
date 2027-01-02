"""The GoogleSQL for Bigtable queries this server reads: a parser to a small tree, with limits.

The parser takes the text of one SELECT and gives a Query. It never runs text: the tree is evaluated
by google_sql_eval. Supported: SELECT of _key, family['qualifier'] and named columns; FROM a table
or a logical view, with an as_of argument; WHERE with =, !=, <>, <, <=, >, >=, IS [NOT] NULL, AND,
OR and NOT; CAST to STRING; TIMESTAMP('...') and TIMESTAMP_FROM_UNIX_MILLIS(n); parameters @name;
and LIMIT. Anything else is refused by name with a plain sentence (UNIMPLEMENTED), and a text that
is not SQL at all is INVALID_ARGUMENT.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.cloud.call import Refused

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MAX_QUERY_BYTES = 10_000
MAX_TOKENS = 2_000
MAX_DEPTH = 24
MAX_ITEMS = 100

TOKEN = re.compile(
    r"""
    (?P<skip>\s+|--[^\n]*|/\*.*?\*/)
  | (?P<bytes>[bB]'(?:[^'\\]|\\.)*')
  | (?P<str>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
  | (?P<param>@[A-Za-z_][A-Za-z0-9_]*)
  | (?P<float>\d+\.\d*|\.\d+)
  | (?P<num>\d+)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<quoted>`[^`\n]{1,256}`)
  | (?P<op>=>|<=|>=|!=|<>|[=<>()\[\],.*;+\-/])
    """,
    re.X | re.S,
)
KEYWORDS = {
    "SELECT",
    "FROM",
    "WHERE",
    "AND",
    "OR",
    "NOT",
    "IS",
    "NULL",
    "TRUE",
    "FALSE",
    "AS",
    "CAST",
    "LIMIT",
    "ORDER",
    "GROUP",
    "BY",
    "HAVING",
    "JOIN",
    "UNION",
    "WITH",
    "DISTINCT",
    "ON",
}
CAST_TYPES = {"STRING", "BYTES", "INT64", "BOOL", "TIMESTAMP"}
COMPARE = {"=", "!=", "<>", "<", "<=", ">", ">="}
HISTORY_ARGS = {"with_history", "after", "after_or_equal", "before", "latest_n"}


def syntax(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", f"The query is not valid: {message}", 400)


def unbuilt(what: str) -> Refused:
    return Refused("UNIMPLEMENTED", f"{what} is not built on this server.", 501)


@dataclass(frozen=True)
class Token:
    kind: str  # kw, ident, quoted, str, bytes, num, param, op, eof
    text: str
    value: Any = None


@dataclass(frozen=True)
class Item:
    expr: tuple
    alias: str | None
    text: str


@dataclass(frozen=True)
class Query:
    items: tuple[Item, ...]
    source: str
    as_of: tuple | None
    where: tuple | None
    limit: tuple | None


def _unescape(body: str, raw_bytes: bool) -> str | bytes:
    out: list[str] = []
    index = 0
    while index < len(body):
        char = body[index]
        if char == "\\" and index + 1 < len(body):
            nxt = body[index + 1]
            if nxt == "x" and raw_bytes and index + 4 <= len(body):
                try:
                    out.append(chr(int(body[index + 2 : index + 4], 16)))
                except ValueError:
                    raise syntax("a \\x escape takes two hex digits") from None
                index += 4
                continue
            out.append({"n": "\n", "t": "\t", "r": "\r", "0": "\0"}.get(nxt, nxt))
            index += 2
            continue
        out.append(char)
        index += 1
    text = "".join(out)
    return text.encode("latin-1") if raw_bytes else text


def tokenize(text: str) -> list[Token]:
    if len(text.encode()) > MAX_QUERY_BYTES:
        raise Refused("INVALID_ARGUMENT", "A query is at most 10,000 bytes here.", 400)
    tokens: list[Token] = []
    pos = 0
    while pos < len(text):
        found = TOKEN.match(text, pos)
        if found is None:
            raise syntax(f"unexpected character {text[pos]!r}")
        pos = found.end()
        kind = found.lastgroup or ""
        raw = found.group(kind)
        if kind == "skip":
            continue
        if len(tokens) >= MAX_TOKENS:
            raise Refused("INVALID_ARGUMENT", "A query has at most 2,000 tokens here.", 400)
        if kind == "ident" and raw.upper() in KEYWORDS:
            tokens.append(Token("kw", raw.upper(), raw.upper()))
        elif kind == "ident":
            tokens.append(Token("ident", raw, raw))
        elif kind == "quoted":
            tokens.append(Token("ident", raw[1:-1], raw[1:-1]))
        elif kind == "str":
            tokens.append(Token("str", raw, _unescape(raw[1:-1], False)))
        elif kind == "bytes":
            tokens.append(Token("bytes", raw, _unescape(raw[2:-1], True)))
        elif kind == "num":
            tokens.append(Token("num", raw, int(raw)))
        elif kind == "float":
            raise unbuilt("Float literals")
        elif kind == "param":
            tokens.append(Token("param", raw, raw[1:]))
        else:
            tokens.append(Token("op", raw, raw))
    tokens.append(Token("eof", "", None))
    return tokens


class Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> Token:
        return self.tokens[self.pos]

    def take(self) -> Token:
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def is_op(self, text: str) -> bool:
        return self.peek().kind == "op" and self.peek().text == text

    def is_kw(self, word: str) -> bool:
        return self.peek().kind == "kw" and self.peek().text == word

    def expect_op(self, text: str) -> None:
        if not self.is_op(text):
            raise syntax(f"expected {text}")
        self.take()

    def expect_kw(self, word: str) -> None:
        if not self.is_kw(word):
            raise syntax(f"expected {word}")
        self.take()

    def query(self) -> Query:
        if self.is_kw("WITH"):
            raise unbuilt("WITH (common table expressions)")
        self.expect_kw("SELECT")
        if self.is_kw("DISTINCT"):
            raise unbuilt("SELECT DISTINCT")
        if self.is_op("*"):
            raise unbuilt("SELECT * (name the columns you want)")
        items = [self.item()]
        while self.is_op(","):
            self.take()
            if len(items) >= MAX_ITEMS:
                raise Refused("INVALID_ARGUMENT", "A query selects at most 100 columns here.", 400)
            items.append(self.item())
        self.expect_kw("FROM")
        source, as_of = self.source()
        where = None
        if self.is_kw("WHERE"):
            self.take()
            where = self.expr(0)
        for word in ("GROUP", "HAVING", "ORDER", "JOIN", "UNION"):
            if self.is_kw(word):
                raise unbuilt(f"{word} in a query")
        limit = None
        if self.is_kw("LIMIT"):
            self.take()
            limit = self.constant()
        if self.is_op(";"):
            self.take()
        if self.peek().kind == "op" and self.peek().text in ("+", "-", "*", "/"):
            raise unbuilt("Arithmetic")
        if self.peek().kind != "eof":
            raise syntax(f"unexpected {self.peek().text!r}")
        return Query(tuple(items), source, as_of, where, limit)

    def item(self) -> Item:
        start = self.pos
        expr = self.expr(0)
        text = " ".join(t.text for t in self.tokens[start : self.pos])
        alias = None
        if self.is_kw("AS"):
            self.take()
            token = self.take()
            if token.kind not in ("ident", "kw"):
                raise syntax("expected a column name after AS")
            alias = str(token.value)
        return Item(expr, alias, text)

    def source(self) -> tuple[str, tuple | None]:
        token = self.take()
        if token.kind != "ident":
            raise syntax("expected a table or logical view name after FROM")
        as_of = None
        if self.is_op("("):
            self.take()
            while not self.is_op(")"):
                name = self.take()
                if name.kind not in ("ident", "kw"):
                    raise syntax("expected a table argument name")
                key = str(name.value).lower()
                if key in HISTORY_ARGS:
                    raise unbuilt("Temporal history (with_history, after, before, latest_n)")
                if key != "as_of":
                    raise unbuilt(f"The table argument {name.text}")
                self.expect_op("=>")
                as_of = self.constant()
                if not self.is_op(")"):
                    self.expect_op(",")
            self.take()
        return str(token.value), as_of

    def constant(self) -> tuple:
        """A value that needs no row: a literal, a parameter, or a timestamp constructor."""
        expr = self.expr(0)
        if expr[0] not in ("lit", "param"):
            raise syntax("expected a literal or a parameter here")
        return expr

    def expr(self, depth: int) -> tuple:
        if depth > MAX_DEPTH:
            raise Refused(
                "INVALID_ARGUMENT", "An expression is nested at most 24 levels here.", 400
            )
        return self._or(depth)

    def _or(self, depth: int) -> tuple:
        left = self._and(depth)
        while self.is_kw("OR"):
            self.take()
            left = ("or", left, self._and(depth + 1))
        return left

    def _and(self, depth: int) -> tuple:
        left = self._not(depth)
        while self.is_kw("AND"):
            self.take()
            left = ("and", left, self._not(depth + 1))
        return left

    def _not(self, depth: int) -> tuple:
        if self.is_kw("NOT"):
            self.take()
            return ("not", self._not(depth + 1))
        return self._cmp(depth)

    def _cmp(self, depth: int) -> tuple:
        left = self._primary(depth)
        token = self.peek()
        if token.kind == "op" and token.text in COMPARE:
            self.take()
            op = "!=" if token.text == "<>" else token.text
            return ("cmp", op, left, self._primary(depth + 1))
        if self.is_kw("IS"):
            self.take()
            negate = False
            if self.is_kw("NOT"):
                self.take()
                negate = True
            self.expect_kw("NULL")
            return ("isnull", left, negate)
        return left

    def _primary(self, depth: int) -> tuple:
        token = self.peek()
        if token.kind in ("op",) and token.text in ("+", "-", "*", "/"):
            raise unbuilt("Arithmetic")
        if token.kind == "op" and token.text == "(":
            self.take()
            inner = self.expr(depth + 1)
            self.expect_op(")")
            return inner
        if token.kind in ("str", "bytes", "num"):
            self.take()
            kind = {"str": "STRING", "bytes": "BYTES", "num": "INT64"}[token.kind]
            return ("lit", kind, token.value)
        if token.kind == "kw" and token.text in ("TRUE", "FALSE"):
            self.take()
            return ("lit", "BOOL", token.text == "TRUE")
        if token.kind == "kw" and token.text == "NULL":
            self.take()
            return ("lit", "NULL", None)
        if token.kind == "param":
            self.take()
            return ("param", token.value)
        if token.kind == "kw" and token.text == "CAST":
            return self._cast(depth)
        if token.kind == "ident":
            return self._name(depth)
        if token.kind == "kw":
            raise syntax(f"unexpected keyword {token.text}")
        raise syntax(f"unexpected {token.text!r}")

    def _cast(self, depth: int) -> tuple:
        self.take()
        self.expect_op("(")
        inner = self.expr(depth + 1)
        self.expect_kw("AS")
        target = self.take()
        if target.kind not in ("ident", "kw") or str(target.value).upper() not in CAST_TYPES:
            raise unbuilt("This cast")
        self.expect_op(")")
        to = str(target.value).upper()
        if to != "STRING":
            raise unbuilt(f"CAST to {to}")
        return ("cast", inner, to)

    def _name(self, depth: int) -> tuple:
        token = self.take()
        name = str(token.value)
        if self.is_op("("):
            return self._call(name, depth)
        if self.is_op("["):
            self.take()
            key = self.take()
            if key.kind not in ("str", "bytes"):
                raise syntax("a map key is a string or bytes literal")
            self.expect_op("]")
            qualifier = key.value if isinstance(key.value, bytes) else key.value.encode()
            return ("cell", name, qualifier)
        if name == "_key":
            return ("key",)
        return ("ident", name)

    def _call(self, name: str, depth: int) -> tuple:
        upper = name.upper()
        self.take()
        if upper == "TIMESTAMP":
            value = self.take()
            self.expect_op(")")
            if value.kind != "str":
                raise syntax("TIMESTAMP takes one string")
            return ("lit", "TIMESTAMP", _iso_micros(value.value))
        if upper == "TIMESTAMP_FROM_UNIX_MILLIS":
            value = self.take()
            self.expect_op(")")
            if value.kind != "num":
                raise syntax("TIMESTAMP_FROM_UNIX_MILLIS takes one integer")
            return ("lit", "TIMESTAMP", value.value * 1000)
        raise unbuilt(f"The function {upper}")


def _iso_micros(text: str) -> int:
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise syntax("TIMESTAMP takes an ISO 8601 time") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return (moment - EPOCH) // timedelta(microseconds=1)


def parse(text: str) -> Query:
    """One SELECT, as a tree. Raises Refused for text this server does not read."""
    return Parser(tokenize(text)).query()
