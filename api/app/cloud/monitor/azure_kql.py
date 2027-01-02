"""The Kusto Query Language of Azure's log queries, as far as this server runs it.

A query is one tabular expression: a table name, then operators joined by `|`, and an optional `;`.
The operators run here are `where`, `project`, `take`, `limit`, `top`, `sort by`, `order by` and
`count`. A `let` or `set` statement, a management command (it starts with `.`), and any other
operator are refused, with the operator's name, because they are not built here.

An expression is a tree of plain tuples, so the evaluator needs no class for each node:
`("lit", value)`, `("col", name)`, `("call", name, args)`, `("bin", op, left, right)`,
`("cmp", op, left, right)`, `("in", left, items)`, `("between", left, low, high)`,
`("match", left, pattern)`, `("and", left, right)`, `("or", left, right)`, and `("not", node)`.
Text operators (`has`, `contains`, `startswith`, `endswith`, and their `_cs` forms) are `cmp` nodes.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from app.cloud.monitor.common import Problem

# The most rows a `take` may name, and the most names in one `project`.
MAX_TAKE = 500_000
MAX_NAMES = 100
# Limits this server sets, not facts: the characters of one query, the characters of one number,
# and how deep expressions may nest (each parenthesis or unary minus is one level).
MAX_TEXT = 16 * 1024
MAX_NUMBER = 30
MAX_DEPTH = 64
COMPARE = frozenset({"==", "!=", "<>", "<", "<=", ">", ">=", "=~", "!~"})
TEXT_WORDS = frozenset(
    {
        "has",
        "contains",
        "startswith",
        "endswith",
        "has_cs",
        "contains_cs",
        "startswith_cs",
        "endswith_cs",
    }
)
UNITS = {"ms": "milliseconds", "d": "days", "h": "hours", "m": "minutes", "s": "seconds"}

TOKEN = re.compile(
    r"""
      (?P<space>\s+|//[^\n]*)
    | (?P<string>"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*')
    | (?P<timespan>\d+(?:\.\d+)?(?:ms|d|h|m|s)(?![A-Za-z0-9_]))
    | (?P<number>\d+(?:\.\d+)?)
    | (?P<bang>!(?:in|has|contains|startswith|endswith|between)\b)
    | (?P<bracket>\[\s*'(?:[^'\\\n]|\\.)*'\s*\])
    | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
    | (?P<op>==|!=|<>|<=|>=|=~|!~|\.\.|[<>|(),;+\-*/\[\].=:])
    """,
    re.VERBOSE,
)


@dataclass(frozen=True)
class Query:
    """A table and the operators that run over its rows, in order."""

    table: str
    ops: tuple[tuple[Any, ...], ...]


def _syntax(detail: str) -> Problem:
    return Problem("invalid", f"Syntax error: {detail}")


def _unescape(text: str) -> str:
    """The text of a quoted string, with its escapes read."""
    body = text[1:-1]
    return re.sub(
        r"\\(.)", lambda found: {"n": "\n", "t": "\t"}.get(found.group(1), found.group(1)), body
    )


def _lex(text: str) -> list[tuple[str, str]]:
    """The tokens of a query, as (kind, text). Blanks and comments are dropped."""
    tokens: list[tuple[str, str]] = []
    position = 0
    while position < len(text):
        found = TOKEN.match(text, position)
        if found is None:
            raise _syntax(f"unexpected character at {position + 1}.")
        position = found.end()
        kind = found.lastgroup or ""
        if kind == "space":
            continue
        if kind in ("number", "timespan") and len(found.group()) > MAX_NUMBER:
            raise Problem("invalid", "A number in the query is too long.")
        tokens.append((kind, found.group()))
    tokens.append(("end", ""))
    return tokens


class _Parser:
    def __init__(self, text: str) -> None:
        self.tokens = _lex(text)
        self.at = 0
        self.depth = 0

    def nested(self, part: Callable[[], Any]) -> Any:
        """Runs one level of a nested expression, refused when the nesting is deeper than
        allowed."""
        self.depth += 1
        try:
            if self.depth > MAX_DEPTH:
                raise Problem(
                    "invalid", f"The expression is nested more than {MAX_DEPTH} levels deep."
                )
            return part()
        finally:
            self.depth -= 1

    def peek(self, offset: int = 0) -> tuple[str, str]:
        return self.tokens[min(self.at + offset, len(self.tokens) - 1)]

    def take(self) -> tuple[str, str]:
        token = self.peek()
        self.at = min(self.at + 1, len(self.tokens) - 1)
        return token

    def want(self, text: str) -> None:
        kind, found = self.take()
        if found != text or kind not in ("op", "name"):
            raise _syntax(f"expected {text!r}.")

    def query(self) -> Query:
        kind, text = self.peek()
        if text in ("let", "set"):
            raise Problem("invalid", f"The '{text}' statement is not built here.")
        if kind == "op" and text == ".":
            raise Problem(
                "invalid", "Management commands are not queries, so this server refuses them."
            )
        table = self.table_name()
        ops: list[tuple[Any, ...]] = []
        while self.peek() == ("op", "|"):
            self.take()
            ops.append(self.operator())
        if self.peek() == ("op", ";"):
            self.take()
        if self.peek()[0] != "end":
            raise _syntax("the statement has more text than this server reads.")
        return Query(table, tuple(ops))

    def table_name(self) -> str:
        kind, text = self.take()
        if kind == "name":
            return text
        if kind == "bracket":
            return text[1:-1].strip().strip("'")
        raise _syntax("a query starts with a table name.")

    def operator(self) -> tuple[Any, ...]:
        kind, word = self.peek()
        if kind != "name":
            raise _syntax("an operator after '|' must be a word.")
        if word == "where":
            self.take()
            return ("where", self.expression())
        if word == "project":
            self.take()
            return ("project", self.names())
        if word in ("take", "limit"):
            self.take()
            return ("take", self.count_value())
        if word == "count":
            self.take()
            return ("count",)
        if word == "top":
            self.take()
            count = self.count_value()
            self.want("by")
            return ("top", count, self.orderings())
        if word in ("sort", "order"):
            self.take()
            self.want("by")
            return ("sort", self.orderings())
        raise Problem("invalid", f"The operator '{word}' is not built here.")

    def count_value(self) -> int:
        kind, text = self.take()
        if kind != "number" or "." in text or int(text) > MAX_TAKE:
            raise _syntax(f"a row count must be a whole number up to {MAX_TAKE}.")
        return int(text)

    def names(self) -> tuple[str, ...]:
        found: list[str] = []
        while True:
            kind, text = self.take()
            if kind == "bracket":
                found.append(text[1:-1].strip().strip("'"))
            elif kind == "name":
                if self.peek() == ("op", "="):
                    raise Problem("invalid", "Projecting a new name is not built here.")
                found.append(text)
            else:
                raise _syntax("a column name is expected in project.")
            if len(found) > MAX_NAMES:
                raise Problem("invalid", f"A project may name at most {MAX_NAMES} columns.")
            if self.peek() != ("op", ","):
                return tuple(found)
            self.take()

    def orderings(self) -> tuple[tuple[Any, bool], ...]:
        found: list[tuple[Any, bool]] = []
        while True:
            expression = self.expression()
            descending = False
            if self.peek() in (("name", "desc"), ("name", "asc")):
                descending = self.take()[1] == "desc"
            found.append((expression, descending))
            if self.peek() != ("op", ","):
                return tuple(found)
            self.take()

    def expression(self) -> tuple[Any, ...]:
        return self.nested(self._expression)

    def _expression(self) -> tuple[Any, ...]:
        left = self.conjunction()
        while self.peek() == ("name", "or"):
            self.take()
            left = ("or", left, self.conjunction())
        return left

    def conjunction(self) -> tuple[Any, ...]:
        left = self.predicate()
        while self.peek() == ("name", "and"):
            self.take()
            left = ("and", left, self.predicate())
        return left

    def predicate(self) -> tuple[Any, ...]:
        left = self.sum()
        kind, word = self.peek()
        if kind == "op" and word in COMPARE:
            self.take()
            return ("cmp", word, left, self.sum())
        if kind == "bang":
            self.take()
            return ("not", self.tail(word[1:], left))
        if kind == "name" and (word in TEXT_WORDS or word in ("in", "between", "matches")):
            self.take()
            return self.tail(word, left)
        return left

    def tail(self, word: str, left: tuple[Any, ...]) -> tuple[Any, ...]:
        if word == "in":
            return ("in", left, self.items())
        if word == "between":
            self.want("(")
            low = self.sum()
            self.want("..")
            high = self.sum()
            self.want(")")
            return ("between", left, low, high)
        if word in TEXT_WORDS:
            return ("cmp", word, left, self.sum())
        # The only words left are `matches`: predicate passes on no other name.
        self.want("regex")
        kind, text = self.take()
        if kind != "string":
            raise _syntax("the pattern after 'matches regex' must be a string.")
        return ("match", left, _unescape(text))

    def items(self) -> tuple[tuple[Any, ...], ...]:
        self.want("(")
        found: list[tuple[Any, ...]] = [self.sum()]
        while self.peek() == ("op", ","):
            self.take()
            found.append(self.sum())
        self.want(")")
        return tuple(found)

    def sum(self) -> tuple[Any, ...]:
        left = self.product()
        while self.peek() in (("op", "+"), ("op", "-")):
            op = self.take()[1]
            left = ("bin", op, left, self.product())
        return left

    def product(self) -> tuple[Any, ...]:
        left = self.term()
        while self.peek() in (("op", "*"), ("op", "/")):
            op = self.take()[1]
            left = ("bin", op, left, self.term())
        return left

    def term(self) -> tuple[Any, ...]:
        return self.nested(self._term)

    def _term(self) -> tuple[Any, ...]:
        kind, text = self.take()
        if kind == "number":
            return ("lit", float(text) if "." in text else int(text))
        if kind == "timespan":
            parts = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|d|h|m|s)", text)
            assert parts is not None, "the lexer takes a time span only in this shape"
            amount, unit = parts.groups()
            try:
                return ("lit", timedelta(**{UNITS[unit]: float(amount)}))
            except OverflowError:
                raise Problem("invalid", "A time span in the query is too long.") from None
        if kind == "string":
            return ("lit", _unescape(text))
        if kind == "bracket":
            return ("col", text[1:-1].strip().strip("'"))
        if (kind, text) == ("op", "-"):
            return ("bin", "-", ("lit", 0), self.term())
        if (kind, text) == ("op", "("):
            inner = self.expression()
            self.want(")")
            return inner
        if kind == "name":
            if text in ("true", "false"):
                return ("lit", text == "true")
            if text == "null":
                return ("lit", None)
            if self.peek() == ("op", "("):
                return ("call", text, self.arguments())
            return ("col", text)
        raise _syntax("an expression is expected here.")

    def arguments(self) -> tuple[tuple[Any, ...], ...]:
        self.want("(")
        found: list[tuple[Any, ...]] = []
        if self.peek() != ("op", ")"):
            found.append(self.expression())
            while self.peek() == ("op", ","):
                self.take()
                found.append(self.expression())
        self.want(")")
        return tuple(found)


def parse(text: str) -> Query:
    """The query's tree. Refused with a plain reason when the text is not a query this server
    runs."""
    if not isinstance(text, str) or not text.strip():
        raise Problem("invalid", "The query must be text.")
    if len(text) > MAX_TEXT:
        raise Problem("invalid", f"The query is longer than {MAX_TEXT} characters.")
    return _Parser(text).query()


def match_nodes(node: Any) -> list[tuple[Any, ...]]:
    """Every `match` node in an expression, at any depth. A tuple that starts with a word is a node;
    any other tuple is a list of nodes, such as the arguments of a call or the items of `in`."""
    found: list[tuple[Any, ...]] = []
    if isinstance(node, tuple) and node and isinstance(node[0], str):
        if node[0] == "match":
            found.append(node)
        children: tuple[Any, ...] = node[1:]
    else:
        children = node if isinstance(node, tuple) else ()
    for child in children:
        if isinstance(child, tuple):
            found.extend(match_nodes(child))
    return found


def expressions_of(query: Query) -> list[Any]:
    """The expressions of a query's `where` operators, where a regular expression may stand. A
    regular expression in a sort or a top is refused when the query runs, so none is opened for
    it."""
    return [op[1] for op in query.ops if op[0] == "where"]
