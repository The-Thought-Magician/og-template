"""The rules for one expression of a Cosmos query: operators, values, paths, calls and subqueries.

The statement parser in azure_cosmos_sql holds the token position and calls these rules. Each
rule returns a tree node from azure_cosmos_tree, so nothing is run while parsing.
"""

from collections.abc import Callable

from app.cloud.data.azure_cosmos_tree import (
    COMPARE,
    MAX_DEPTH,
    REFUSED,
    UNDEFINED,
    ArrayOf,
    Between,
    Binary,
    Call,
    Expr,
    InList,
    Lit,
    ObjectOf,
    Param,
    Path,
    Select,
    SubqueryOf,
    Unary,
    refuse,
    to_int,
    unescape,
)


class ExprParser:
    """Expression rules. The class that mixes this in supplies the token helpers and _sub_select."""

    toks: list[str]
    at: int
    _sub_select: Callable[[], Select]

    def _peek(self, ahead: int = 0) -> str | None:
        index = self.at + ahead
        return self.toks[index] if index < len(self.toks) else None

    def _kw(self, word: str) -> bool:
        token = self._peek()
        return token is not None and token.upper() == word

    def _eat(self, word: str) -> bool:
        if self._kw(word):
            self.at += 1
            return True
        return False

    def _want(self, word: str) -> None:
        if not self._eat(word):
            raise refuse(f"The query needs {word} here.")

    def _take(self) -> str:
        token = self._peek()
        if token is None:
            raise refuse("The query ends too early.")
        self.at += 1
        return token

    def expr(self, depth: int) -> Expr:
        if depth > MAX_DEPTH:
            raise refuse("The query is nested too deeply.")
        return self._or(depth)

    def _or(self, depth: int) -> Expr:
        left = self._and(depth)
        while self._eat("OR"):
            left = Binary("OR", left, self._and(depth + 1))
        return left

    def _and(self, depth: int) -> Expr:
        left = self._not(depth)
        while self._eat("AND"):
            left = Binary("AND", left, self._not(depth + 1))
        return left

    def _not(self, depth: int) -> Expr:
        # A chain of NOTs recurses here, so its depth is checked here too.
        if depth > MAX_DEPTH:
            raise refuse("The query is nested too deeply.")
        if self._eat("NOT"):
            return Unary("NOT", self._not(depth + 1))
        return self._compare(depth)

    def _compare(self, depth: int) -> Expr:
        left = self._concat(depth)
        negated = self._eat("NOT")
        if self._eat("BETWEEN"):
            low = self._concat(depth + 1)
            self._want("AND")
            return Between(left, low, self._concat(depth + 1), negated)
        if self._eat("IN"):
            self._want("(")
            items = [self.expr(depth + 1)]
            while self._eat(","):
                items.append(self.expr(depth + 1))
            self._want(")")
            return InList(left, tuple(items), negated)
        if negated:
            raise refuse("NOT here needs BETWEEN or IN.")
        op = self._peek()
        if op in COMPARE:
            self.at += 1
            return Binary("!=" if op == "<>" else op, left, self._concat(depth + 1))
        return left

    def _concat(self, depth: int) -> Expr:
        left = self._sum(depth)
        while self._peek() == "||":
            self.at += 1
            left = Binary("||", left, self._sum(depth + 1))
        return left

    def _sum(self, depth: int) -> Expr:
        left = self._product(depth)
        while self._peek() in ("+", "-"):
            op = self._take()
            left = Binary(op, left, self._product(depth + 1))
        return left

    def _product(self, depth: int) -> Expr:
        left = self._unary(depth)
        while self._peek() in ("*", "/", "%"):
            op = self._take()
            left = Binary(op, left, self._unary(depth + 1))
        return left

    def _unary(self, depth: int) -> Expr:
        if depth > MAX_DEPTH:
            raise refuse("The query is nested too deeply.")
        if self._peek() == "-":
            self.at += 1
            return Unary("-", self._unary(depth + 1))
        return self._primary(depth)

    def _primary(self, depth: int) -> Expr:
        token = self._take()
        if token[0] in "'\"":
            return Lit(unescape(token))
        if token[0].isdigit():
            return Lit(float(token) if "." in token or "e" in token.lower() else to_int(token))
        if token.startswith("@"):
            return Param(token[1:])
        if token == "(":
            if self._kw("SELECT"):
                return SubqueryOf(self._sub_select(), "scalar")
            inner = self.expr(depth + 1)
            self._want(")")
            return inner
        if token.upper() in ("EXISTS", "ARRAY") and (self._peek() or "") == "(":
            if (self._peek(1) or "").upper() == "SELECT":
                self.at += 1
                form = "exists" if token.upper() == "EXISTS" else "array"
                return SubqueryOf(self._sub_select(), form)
        if token == "[":
            return ArrayOf(self._list("]", depth))
        if token == "{":
            return self._object(depth)
        if token == "?":
            raise refuse("The ? operator is not built on this server.")
        if token.upper() in ("TRUE", "FALSE"):
            return Lit(token.upper() == "TRUE")
        if token.upper() == "NULL":
            return Lit(None)
        if token.upper() == "UNDEFINED":
            return Lit(UNDEFINED)
        if token.upper() in REFUSED:
            raise refuse(REFUSED[token.upper()])
        if self._peek() == "(":
            return self._call(token, depth)
        return self._path(token)

    def _call(self, name: str, depth: int) -> Call:
        self.at += 1
        args = self._list(")", depth)
        return Call(name.upper(), args)

    def _list(self, close: str, depth: int) -> tuple[Expr, ...]:
        items: list[Expr] = []
        if self._peek() == close:
            self.at += 1
            return ()
        items.append(self.expr(depth + 1))
        while self._eat(","):
            items.append(self.expr(depth + 1))
        self._want(close)
        return tuple(items)

    def _object(self, depth: int) -> ObjectOf:
        pairs: list[tuple[str, Expr]] = []
        if self._peek() == "}":
            self.at += 1
            return ObjectOf(())
        while True:
            key = self._take()
            if key[0] in "'\"":
                key = unescape(key)
            self._want(":")
            pairs.append((key, self.expr(depth + 1)))
            if self._eat(","):
                continue
            self._want("}")
            return ObjectOf(tuple(pairs))

    def _path(self, first: str) -> Path:
        steps: list[str | int] = []
        while True:
            if self._peek() == ".":
                self.at += 1
                steps.append(self._take())
            elif self._peek() == "[":
                self.at += 1
                token = self._take()
                if token[0] in "'\"":
                    steps.append(unescape(token))
                elif token.isdigit():
                    steps.append(int(token))
                else:
                    raise refuse("A bracket in a path takes a name in quotes or a number.")
                self._want("]")
            else:
                break
        return Path(first, tuple(steps))
