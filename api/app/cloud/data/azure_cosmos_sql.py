"""The SQL of Cosmos queries, parsed to a tree. Nothing from the text reaches a database.

The part built here is the one most clients use: SELECT with DISTINCT, TOP, VALUE, aliases, WHERE,
ORDER BY, OFFSET and LIMIT; GROUP BY, where each selected item is a group expression or an
aggregate; JOIN over arrays (`JOIN x IN p.arr`, several in a row, a cross product per item); the
subqueries of an expression (scalar, EXISTS and ARRAY, each over an array with `alias IN path`);
BETWEEN and IN; @ parameters; arrays and objects; and the functions in azure_cosmos_eval.
Subqueries in FROM or JOIN, UNION, HAVING, stored procedures and the ? operator are refused by name.
The tree is in azure_cosmos_tree and the expression rules in azure_cosmos_expr.
"""

import re

from app.cloud.data.azure_cosmos_expr import ExprParser
from app.cloud.data.azure_cosmos_tree import (
    AGGREGATES,
    COMPARE,
    MAX_NEST,
    UNDEFINED,
    ArrayOf,
    Between,
    Binary,
    Call,
    Expr,
    InList,
    Item,
    Lit,
    ObjectOf,
    Param,
    Path,
    Select,
    SubqueryOf,
    Unary,
    has_aggregate,
    refuse,
    to_int,
)

__all__ = [
    "AGGREGATES",
    "COMPARE",
    "UNDEFINED",
    "ArrayOf",
    "Between",
    "Binary",
    "Call",
    "Expr",
    "InList",
    "Item",
    "Lit",
    "ObjectOf",
    "Param",
    "Path",
    "Select",
    "SubqueryOf",
    "Unary",
    "parse_condition",
    "parse_query",
    "tokens",
]

TOKEN = re.compile(
    r"""\s*(?:
      (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
    | (?P<number>\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)
    | (?P<param>@[A-Za-z_][A-Za-z0-9_]*)
    | (?P<word>[A-Za-z_][A-Za-z0-9_]*)
    | (?P<op>\|\||!=|<>|<=|>=|[=<>+\-*/%(),.\[\]{}:?])
    )""",
    re.VERBOSE,
)
WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Words that end a FROM source, so they are never read as its alias.
SOURCE_STOPS = frozenset({"WHERE", "GROUP", "ORDER", "OFFSET", "LIMIT", "JOIN", "HAVING", "UNION"})


def tokens(text: str, limit: int) -> list[str]:
    if len(text.encode()) > limit:
        raise refuse("The query is longer than the server allows.")
    out: list[str] = []
    pos = 0
    while text[pos:].strip():
        found = TOKEN.match(text, pos)
        if found is None or found.end() == pos:
            raise refuse("The query has a character the server does not read.")
        out.append(found.group().strip())
        pos = found.end()
    return out


class _Parser(ExprParser):
    def __init__(self, toks: list[str]) -> None:
        self.toks = toks
        self.at = 0
        self.nest = 0

    def _int(self) -> int:
        token = self._take()
        if not token.isdigit():
            raise refuse("TOP, OFFSET and LIMIT take a whole number.")
        return to_int(token)

    def _refused_word(self) -> None:
        token = self._peek()
        if token is not None and token.upper() in ("UNION", "HAVING"):
            raise refuse(f"The query names {token.upper()}, a clause this server does not build.")

    def _sub_select(self) -> Select:
        query = self.select(sub=True)
        self._want(")")
        return query

    def select(self, sub: bool = False) -> Select:
        """One SELECT. A subquery (sub) may leave out FROM, and ends before its closing bracket."""
        if sub:
            self.nest += 1
            if self.nest > MAX_NEST:
                raise refuse("Subqueries are nested too deeply.")
        try:
            return self._select(sub)
        finally:
            if sub:
                self.nest -= 1

    def _select(self, sub: bool) -> Select:
        self._want("SELECT")
        distinct = self._eat("DISTINCT")
        top = None
        if self._eat("TOP"):
            top = self._int()
        value = self._eat("VALUE")
        star = False
        items: tuple[Item, ...] | None = None
        if self._peek() == "*":
            self.at += 1
            star = True
        else:
            items = self._items()
            if value and len(items) != 1:
                raise refuse("SELECT VALUE takes exactly one expression.")
        alias = ""
        joins: list[tuple[str, Expr]] = []
        has_from = not sub or self._kw("FROM")
        if has_from:
            self._want("FROM")
            alias, first = self._source(sub)
            if first is not None:
                joins.append((alias, first))
            while self._eat("JOIN"):
                joins.append(self._join())
        where = self.expr(0) if self._eat("WHERE") else None
        group = self._group()
        order = self._order(group)
        offset = limit = None
        if self._eat("OFFSET"):
            offset = self._int()
            self._want("LIMIT")
            limit = self._int()
        elif self._eat("LIMIT"):
            limit = self._int()
        self._refused_word()
        if not sub and self._peek() is not None:
            raise refuse("The query has extra text at the end.")
        if star and (joins or not has_from or group):
            raise refuse("SELECT * needs a plain FROM, without JOIN, subquery FROM or GROUP BY.")
        if group:
            self._check_grouped(items or (), group)
        aggregate = items is not None and any(has_aggregate(item.expr) for item in items)
        return Select(
            items=items,
            value=value,
            star=star,
            distinct=distinct,
            top=top,
            alias=alias,
            where=where,
            order=tuple(order),
            offset=offset,
            limit=limit,
            aggregate=aggregate and not group,
            joins=tuple(joins),
            group=group,
        )

    def _items(self) -> tuple[Item, ...]:
        out = [self._item()]
        while self._eat(","):
            out.append(self._item())
        return tuple(out)

    def _item(self) -> Item:
        expr = self.expr(0)
        name = ""
        if self._eat("AS"):
            name = self._take()
        elif isinstance(expr, Path) and expr.steps:
            last = expr.steps[-1]
            name = last if isinstance(last, str) else ""
        elif isinstance(expr, Call):
            name = expr.name.lower()
        return Item(expr, name)

    def _source(self, sub: bool) -> tuple[str, Expr | None]:
        """A FROM. At top level it names the container; in a subquery it is `alias IN path`."""
        self._refused_word()
        if self._peek() == "(":
            raise refuse("Subqueries in FROM are not built on this server.")
        name = self._take()
        if sub:
            if not self._eat("IN"):
                raise refuse("A subquery's FROM reads a field: write alias IN field.")
            return name, self.expr(0)
        if name.upper() != "ROOT" and self._peek() == ".":
            raise refuse("Iterating a field in FROM is only built inside a subquery.")
        alias = "root" if name.upper() == "ROOT" else name
        self._eat("AS")
        nxt = self._peek()
        if nxt is not None and WORD.fullmatch(nxt) and nxt.upper() not in SOURCE_STOPS:
            alias = self._take()
        if self._peek() == ",":
            raise refuse("Several sources in FROM are not built on this server.")
        return alias, None

    def _join(self) -> tuple[str, Expr]:
        """`JOIN name IN path`: one row per value of the array, for each row before it."""
        if self._peek() == "(":
            raise refuse("Subqueries in JOIN are not built on this server.")
        name = self._take()
        if not WORD.fullmatch(name):
            raise refuse("A JOIN names its value with a word.")
        self._want("IN")
        return name, self.expr(0)

    def _group(self) -> tuple[Expr, ...]:
        if not self._eat("GROUP"):
            return ()
        self._want("BY")
        out = [self.expr(0)]
        while self._eat(","):
            out.append(self.expr(0))
        return tuple(out)

    def _check_grouped(self, items: tuple[Item, ...], group: tuple[Expr, ...]) -> None:
        for item in items:
            is_aggregate = isinstance(item.expr, Call) and item.expr.name in AGGREGATES
            if not is_aggregate and item.expr not in group:
                raise refuse(
                    "With GROUP BY, each selected item must be a group expression or an aggregate."
                )

    def _order(self, group: tuple[Expr, ...]) -> list[tuple[Expr, bool]]:
        out: list[tuple[Expr, bool]] = []
        if not self._eat("ORDER"):
            return out
        if group:
            raise refuse("ORDER BY with GROUP BY is not built on this server.")
        self._want("BY")
        out.append(self._order_item())
        while self._eat(","):
            out.append(self._order_item())
        return out

    def _order_item(self) -> tuple[Expr, bool]:
        expr = self.expr(0)
        if self._eat("DESC"):
            return expr, True
        self._eat("ASC")
        return expr, False


def parse_query(text: str, limit: int) -> Select:
    """The tree of a SELECT. A refusal names what the query uses that is not built here."""
    parser = _Parser(tokens(text, limit))
    return parser.select()


def parse_condition(text: str, limit: int) -> Expr:
    """The tree of a bare condition, such as a patch's condition."""
    parser = _Parser(tokens(text, limit))
    expr = parser.expr(0)
    if parser._peek() is not None:
        raise refuse("The condition has extra text at the end.")
    return expr
