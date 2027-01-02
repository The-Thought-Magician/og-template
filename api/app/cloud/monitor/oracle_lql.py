"""Oracle's Logging query language, read into a tree. Nothing here runs a query.

A query is `search "stream", "stream" | op | op ...`. A stream is a double-quoted text of
`<compartment>[/<log group>[/<log>]]`. The operators are `where` (also bare), `top N by`,
`sort by ... [asc|desc]`, `dedup`, `select`, `extend ... as`, `count`, and
`summarize agg(...) as name [by ... as name]`. Field names are case sensitive, and a quoted name
is a field name where a field is expected. A double-quoted text after a comparison is a pattern,
where `*` matches any run of characters. Comments are `--` to the end of a line and `/* */`.
Parameters (`$name`) are not built, and are refused here.

The tree is tuples, so it can be kept and compared. Its shapes are listed by `_expr` and `_op`.
"""

import re
import string
from dataclasses import dataclass
from typing import Any

from app.cloud.monitor.common import Problem
from app.cloud.monitor.oracle_glob import MAX_WILDCARD

MAX_QUERY = 8192
MAX_DEPTH = 40
# A chain such as a + b + c builds a tree as deep as its count, so the token count is capped to keep
# the evaluator's recursion far below Python's limit.
MAX_TOKENS = 600
AGGREGATES = ("count", "sum", "avg", "min", "max")
TOKEN = re.compile(
    r"""
    (?P<skip>\s+|--[^\n]*|/\*.*?\*/)
    |(?P<sq>'(?:[^'\\]|\\.)*')
    |(?P<dq>"(?:[^"\\]|\\.)*")
    |(?P<num>\d+(?:\.\d+)?[A-Za-z]*)
    |(?P<id>[A-Za-z_][A-Za-z0-9_]*)
    |(?P<param>\$[A-Za-z_][A-Za-z0-9_]*)
    |(?P<op><=|>=|!=|==|[=<>+\-*/%(),|.\[\]])
    """,
    re.X | re.S,
)


@dataclass(frozen=True)
class Query:
    streams: tuple[str, ...]
    ops: tuple[tuple[Any, ...], ...]


def _fail(what: str, at: int = -1) -> Problem:
    where = f" at {at}" if at >= 0 else ""
    return Problem("invalid", f"The query is not valid: {what}{where}.")


def _tokens(text: str) -> list[tuple[str, str, int]]:
    found: list[tuple[str, str, int]] = []
    pos = 0
    while pos < len(text):
        match = TOKEN.match(text, pos)
        if match is None:
            raise _fail("unexpected character", pos)
        kind = match.lastgroup or "skip"
        if kind != "skip":
            if kind == "param":
                raise _fail("parameters are not built in this server", pos)
            found.append((kind, match.group(), pos))
        pos = match.end()
    return found


def _unquote(token: str) -> str:
    return re.sub(r"\\(.)", r"\1", token[1:-1])


class _Parser:
    def __init__(self, tokens: list[tuple[str, str, int]]) -> None:
        self.tokens = tokens
        self.at = 0
        self.depth = 0

    def peek(self, ahead: int = 0) -> tuple[str, str, int]:
        index = self.at + ahead
        return self.tokens[index] if index < len(self.tokens) else ("end", "", -1)

    def take(self) -> tuple[str, str, int]:
        token = self.peek()
        self.at += 1
        return token

    def is_op(self, text: str) -> bool:
        kind, value, _ = self.peek()
        return kind == "op" and value == text

    def is_word(self, word: str) -> bool:
        kind, value, _ = self.peek()
        return kind == "id" and value.lower() == word

    def eat_op(self, text: str) -> bool:
        if self.is_op(text):
            self.at += 1
            return True
        return False

    def eat_word(self, word: str) -> bool:
        if self.is_word(word):
            self.at += 1
            return True
        return False

    def need_op(self, text: str) -> None:
        if not self.eat_op(text):
            raise _fail(f"expected {text!r}", self.peek()[2])

    def need_word(self, word: str) -> None:
        if not self.eat_word(word):
            raise _fail(f"expected {word!r}", self.peek()[2])

    def enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise _fail("it nests too deeply", self.peek()[2])

    def leave(self) -> None:
        self.depth -= 1


def _name(p: _Parser) -> str:
    kind, value, pos = p.take()
    if kind == "id":
        return value
    if kind == "dq":
        return _unquote(value)
    raise _fail("expected a name", pos)


def _path(p: _Parser, first: str) -> tuple[str, ...]:
    parts = [first]
    while p.is_op(".") and p.peek(1)[0] in ("id", "dq"):
        p.take()
        parts.append(_name(p))
    return tuple(parts)


def _number(text: str, pos: int) -> tuple[Any, ...]:
    # The tokenizer takes a number as digits with an optional fraction, then letters.
    digits = text.rstrip(string.ascii_letters)
    unit = text[len(digits) :]
    if not unit:
        return ("lit", float(digits) if "." in digits else int(digits))
    if unit not in ("s", "m", "h", "d"):
        raise _fail("an interval is a number and one of s, m, h, d", pos)
    return ("interval", text)


def _array(p: _Parser) -> tuple[Any, ...]:
    p.enter()
    items: list[tuple[Any, ...]] = []
    if not p.eat_op("]"):
        while True:
            items.append(_expr(p))
            if p.eat_op("]"):
                break
            p.need_op(",")
    p.leave()
    return ("array", tuple(items))


def _call(p: _Parser, word: str) -> tuple[Any, ...]:
    p.enter()
    args: list[tuple[Any, ...]] = []
    if not p.eat_op(")"):
        while True:
            args.append(_expr(p))
            if p.eat_op(")"):
                break
            p.need_op(",")
    p.leave()
    return ("call", word, tuple(args))


def _primary(p: _Parser) -> tuple[Any, ...]:
    kind, value, pos = p.take()
    if kind == "sq":
        return ("lit", _unquote(value))
    if kind == "dq":
        return ("field", _path(p, _unquote(value)))
    if kind == "num":
        return _number(value, pos)
    if kind == "id":
        word = value.lower()
        if word in ("true", "false"):
            return ("lit", word == "true")
        if word == "null":
            return ("lit", None)
        if p.is_op("("):
            p.take()
            return _call(p, word)
        return ("field", _path(p, value))
    if kind == "op" and value == "(":
        p.enter()
        inner = _expr(p)
        p.need_op(")")
        p.leave()
        return inner
    if kind == "op" and value == "[":
        return _array(p)
    raise _fail("expected a value", pos)


def _unary(p: _Parser) -> tuple[Any, ...]:
    if p.eat_op("-"):
        p.enter()
        operand = _unary(p)
        p.leave()
        return ("neg", operand)
    return _primary(p)


def _mul(p: _Parser) -> tuple[Any, ...]:
    left = _unary(p)
    while p.is_op("*") or p.is_op("/") or p.is_op("%"):
        op = p.take()[1]
        left = ("arith", op, left, _unary(p))
    return left


def _add(p: _Parser) -> tuple[Any, ...]:
    left = _mul(p)
    while p.is_op("+") or p.is_op("-"):
        op = p.take()[1]
        left = ("arith", op, left, _mul(p))
    return left


def _cmp(p: _Parser) -> tuple[Any, ...]:
    left = _add(p)
    kind, value, pos = p.peek()
    if kind != "op" or value not in ("=", "==", "!=", "<", "<=", ">", ">="):
        return left
    p.take()
    equal = value in ("=", "==")
    if p.peek()[0] == "dq":
        if not equal and value != "!=":
            raise _fail("a pattern is compared with = or !=", pos)
        return ("like", left, _pattern(_unquote(p.take()[1])), value == "!=")
    right = _add(p)
    if equal or value == "!=":
        if right[0] == "lit" and isinstance(right[1], str) and "*" in right[1]:
            return ("like", left, _pattern(right[1]), value == "!=")
        return ("cmp", "==" if equal else "!=", left, right)
    return ("cmp", value, left, right)


def _not(p: _Parser) -> tuple[Any, ...]:
    if p.eat_word("not"):
        p.enter()
        operand = _not(p)
        p.leave()
        return ("not", operand)
    return _cmp(p)


def _pattern(text: str) -> str:
    """A pattern compared with `=`: its size is capped, as its match is a loop over it."""
    if len(text) > MAX_WILDCARD:
        raise _fail(f"a pattern is at most {MAX_WILDCARD} characters")
    return text


def _and(p: _Parser) -> tuple[Any, ...]:
    left = _not(p)
    while p.eat_word("and"):
        left = ("and", left, _not(p))
    return left


def _expr(p: _Parser) -> tuple[Any, ...]:
    left = _and(p)
    while p.eat_word("or"):
        left = ("or", left, _and(p))
    return left


def _items(p: _Parser, need_alias: bool) -> tuple[tuple[Any, str], ...]:
    """`expr [as name]`, separated by commas. An alias is required where `extend` needs one."""
    found: list[tuple[Any, str]] = []
    while True:
        expr = _expr(p)
        if p.eat_word("as"):
            alias = _name(p)
        elif need_alias:
            raise _fail("expected 'as' and a name", p.peek()[2])
        else:
            alias = expr[1][-1] if expr[0] == "field" else "expr"
        found.append((expr, alias))
        if not p.eat_op(","):
            return tuple(found)


def _int(p: _Parser) -> int:
    kind, value, pos = p.take()
    if kind != "num" or not value.isdigit():
        raise _fail("expected a whole number", pos)
    return int(value)


def _summarize(p: _Parser) -> tuple[Any, ...]:
    kind, word, pos = p.take()
    if kind != "id" or word.lower() not in AGGREGATES:
        raise _fail("expected count, sum, avg, min or max", pos)
    p.need_op("(")
    arg: tuple[Any, ...] | None = None if p.is_op(")") else _expr(p)
    p.need_op(")")
    if arg is None and word.lower() != "count":
        raise _fail(f"{word.lower()} needs a field", pos)
    p.need_word("as")
    alias = _name(p)
    groups: tuple[tuple[Any, str], ...] = ()
    if p.eat_word("by"):
        groups = _items(p, need_alias=False)
    return ("summarize", word.lower(), arg, alias, groups)


def _op(p: _Parser) -> tuple[Any, ...]:
    kind, value, pos = p.peek()
    word = value.lower() if kind == "id" else ""
    if word == "where":
        p.take()
        return ("where", _expr(p))
    if word == "top":
        p.take()
        count = _int(p)
        p.need_word("by")
        return ("top", count, _expr(p))
    if word == "sort":
        p.take()
        p.need_word("by")
        expr = _expr(p)
        desc = p.eat_word("desc")
        if not desc:
            p.eat_word("asc")
        return ("sort", expr, desc)
    if word == "dedup":
        p.take()
        return ("dedup", tuple(item[0] for item in _items(p, need_alias=False)))
    if word == "select":
        p.take()
        return ("select", _items(p, need_alias=False))
    if word == "extend":
        p.take()
        return ("extend", _items(p, need_alias=True))
    if word == "count":
        p.take()
        return ("count",)
    if word == "summarize":
        p.take()
        return _summarize(p)
    if kind == "end":
        raise _fail("a pipe must be followed by an operator", pos)
    return ("where", _expr(p))


def parse(text: str) -> Query:
    """Reads a Logging query, or refuses it with a Problem that says where it is not valid."""
    if not text.strip() or len(text) > MAX_QUERY:
        raise Problem("invalid", f"A query must be 1 to {MAX_QUERY} characters.")
    tokens = _tokens(text)
    if len(tokens) > MAX_TOKENS:
        raise _fail(f"a query has at most {MAX_TOKENS} tokens")
    p = _Parser(tokens)
    if not p.eat_word("search"):
        raise _fail('the query must start with "search"')
    streams: list[str] = []
    while True:
        kind, value, pos = p.take()
        if kind != "dq":
            raise _fail("a stream is a double-quoted text", pos)
        streams.append(_unquote(value))
        if not p.eat_op(","):
            break
    ops: list[tuple[Any, ...]] = []
    while p.eat_op("|"):
        ops.append(_op(p))
    if p.peek()[0] != "end":
        raise _fail("unexpected text", p.peek()[2])
    return Query(tuple(streams), tuple(ops))


def split_filter(query: Query) -> tuple[list[tuple[Any, ...]], tuple[tuple[Any, ...], ...]]:
    """The leading `where` filters, which a scan checks while it reads, and the operators after
    them, which run over the rows that are kept."""
    leading: list[tuple[Any, ...]] = []
    for op in query.ops:
        if op[0] != "where":
            break
        leading.append(op[1])
    return leading, query.ops[len(leading) :]
