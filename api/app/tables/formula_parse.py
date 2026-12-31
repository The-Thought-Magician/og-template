"""Reads the text of a formula into a tree, by hand: tokens first, then the tree.

The text is `{Column title}` for a column, `"text"` with `\\"` and `\\\\` inside, numbers, TRUE and
FALSE, operators and function calls. Positions are 1-based character places in the text. Length
and depth are checked here in code, so no interpreter limit is ever hit.

Stored formulas hold column ids in braces, `{<uuid>}`, in place of titles. A column id is read
the same way as a title, and the places of each reference are kept so the text can be rewritten.
"""

import re
from dataclasses import dataclass
from decimal import Decimal

from app.inputs import storable
from app.tables.kinds import number_text

MAX_LENGTH = 5000
MAX_DEPTH = 30
FUNCTIONS: dict[str, tuple[int, int]] = {
    "IF": (3, 3),
    "AND": (1, 20),
    "OR": (1, 20),
    "NOT": (1, 1),
    "ROUND": (2, 2),
    "ABS": (1, 1),
    "MIN": (2, 20),
    "MAX": (2, 20),
    "LEN": (1, 1),
    "UPPER": (1, 1),
    "LOWER": (1, 1),
    "TRIM": (1, 1),
    "LEFT": (2, 2),
    "RIGHT": (2, 2),
    "CONTAINS": (2, 2),
    "TODAY": (0, 0),
    "NOW": (0, 0),
    "DATEADD": (3, 3),
    "DATEDIFF": (3, 3),
    "YEAR": (1, 1),
    "MONTH": (1, 1),
    "DAY": (1, 1),
    "BLANK": (0, 0),
}
COMPARISONS = ("<=", ">=", "!=", "<", ">", "=")
SYMBOLS = ("+", "-", "*", "/", "&", "(", ")", ",")
NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class FormulaError(ValueError):
    """A formula the code refuses, with a sentence for the person who wrote it."""


@dataclass(frozen=True)
class Num:
    value: Decimal
    at: int


@dataclass(frozen=True)
class Text:
    value: str
    at: int


@dataclass(frozen=True)
class Flag:
    value: bool
    at: int


@dataclass(frozen=True)
class Ref:
    """A column, by title as written or by id once stored. `span` is its place in the text."""

    name: str
    at: int
    span: tuple[int, int]


@dataclass(frozen=True)
class Call:
    name: str
    args: tuple["Expr", ...]
    at: int
    depth: int


@dataclass(frozen=True)
class Negate:
    operand: "Expr"
    at: int
    depth: int


@dataclass(frozen=True)
class Pair:
    op: str
    left: "Expr"
    right: "Expr"
    at: int
    depth: int


def depth_of(expr: "Expr") -> int:
    """How many levels of parts a part holds, counting itself: a number or a column is 1."""
    return expr.depth if isinstance(expr, Call | Negate | Pair) else 1


def within(at: int, *parts: "Expr") -> int:
    """The depth of a node made of these parts, refused past MAX_DEPTH levels."""
    depth = 1 + max((depth_of(part) for part in parts), default=0)
    if depth > MAX_DEPTH:
        raise fail(at, f"nest a formula at most {MAX_DEPTH} levels deep.")
    return depth


Expr = Num | Text | Flag | Ref | Call | Negate | Pair


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    at: int
    end: int


def fail(at: int, sentence: str) -> FormulaError:
    return FormulaError(f"Position {at}: {sentence}")


def read_braces(source: str, start: int) -> tuple[str, int]:
    """The title in braces that starts at `start`, and the place after its closing brace."""
    chars: list[str] = []
    place = start + 1
    while place < len(source):
        char = source[place]
        if char == "\\" and place + 1 < len(source) and source[place + 1] in "}\\":
            chars.append(source[place + 1])
            place += 2
            continue
        if char == "}":
            if not "".join(chars).strip():
                raise fail(start + 1, "a column name is empty.")
            return "".join(chars), place + 1
        chars.append(char)
        place += 1
    raise fail(start + 1, "a column name is not closed. Add a } after it.")


def read_text(source: str, start: int) -> tuple[str, int]:
    chars: list[str] = []
    place = start + 1
    while place < len(source):
        char = source[place]
        if char == "\\":
            if place + 1 >= len(source) or source[place + 1] not in '"\\':
                raise fail(place + 1, 'use \\" or \\\\ inside a text.')
            chars.append(source[place + 1])
            place += 2
            continue
        if char == '"':
            return "".join(chars), place + 1
        chars.append(char)
        place += 1
    raise fail(start + 1, 'a text is not closed. Add a " after it.')


def tokenize(source: str) -> list[Token]:
    tokens: list[Token] = []
    place = 0
    while place < len(source):
        char = source[place]
        if char.isspace():
            place += 1
            continue
        at = place + 1
        if char == "{":
            title, place = read_braces(source, place)
            tokens.append(Token("ref", title, at, place))
        elif char == '"':
            value, place = read_text(source, place)
            tokens.append(Token("text", value, at, place))
        elif number := NUMBER.match(source, place):
            tokens.append(Token("number", number.group(), at, number.end()))
            place = number.end()
        elif word := WORD.match(source, place):
            tokens.append(Token("word", word.group(), at, word.end()))
            place = word.end()
        else:
            symbol = next((s for s in COMPARISONS + SYMBOLS if source.startswith(s, place)), None)
            if symbol is None:
                raise fail(at, f"a {char} is not allowed here.")
            tokens.append(Token("symbol", symbol, at, place + len(symbol)))
            place += len(symbol)
    return tokens


class Parser:
    """Recursive descent over the tokens. The depth counts parentheses, calls and unary minus."""

    def __init__(self, source: str, tokens: list[Token]) -> None:
        self.source = source
        self.tokens = tokens
        self.place = 0
        self.depth = 0

    def peek(self) -> Token | None:
        return self.tokens[self.place] if self.place < len(self.tokens) else None

    def end_place(self) -> int:
        return len(self.source) + 1

    def take(self) -> Token:
        token = self.peek()
        if token is None:
            raise fail(self.end_place(), "the formula ends too early.")
        self.place += 1
        return token

    def is_symbol(self, *symbols: str) -> bool:
        token = self.peek()
        return token is not None and token.kind == "symbol" and token.value in symbols

    def expect_close(self) -> None:
        token = self.peek()
        if token is None or token.value != ")" or token.kind != "symbol":
            at = token.at if token is not None else self.end_place()
            raise fail(at, "a ) is missing.")
        self.place += 1

    def nested(self, at: int) -> None:
        """Counts a level of brackets, a call or a minus, so that the parser never recurses deeper
        than MAX_DEPTH levels."""
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise fail(at, f"nest a formula at most {MAX_DEPTH} levels deep.")

    def expression(self) -> Expr:
        return self.comparison()

    def comparison(self) -> Expr:
        left = self.joined()
        while self.is_symbol(*COMPARISONS):
            token = self.take()
            right = self.joined()
            left = Pair(token.value, left, right, token.at, within(token.at, left, right))
        return left

    def joined(self) -> Expr:
        left = self.sum()
        while self.is_symbol("&"):
            token = self.take()
            right = self.sum()
            left = Pair("&", left, right, token.at, within(token.at, left, right))
        return left

    def sum(self) -> Expr:
        left = self.product()
        while self.is_symbol("+", "-"):
            token = self.take()
            right = self.product()
            left = Pair(token.value, left, right, token.at, within(token.at, left, right))
        return left

    def product(self) -> Expr:
        left = self.unary()
        while self.is_symbol("*", "/"):
            token = self.take()
            right = self.unary()
            left = Pair(token.value, left, right, token.at, within(token.at, left, right))
        return left

    def unary(self) -> Expr:
        if self.is_symbol("-"):
            token = self.take()
            self.nested(token.at)
            operand = self.unary()
            self.depth -= 1
            return Negate(operand, token.at, within(token.at, operand))
        return self.primary()

    def primary(self) -> Expr:
        token = self.take()
        if token.kind == "number":
            return Num(number_value(token), token.at)
        if token.kind == "text":
            return Text(token.value, token.at)
        if token.kind == "ref":
            return Ref(token.value, token.at, (token.at - 1, token.end))
        if token.kind == "word":
            return self.word(token)
        if token.value == "(" and token.kind == "symbol":
            self.nested(token.at)
            inner = self.expression()
            self.expect_close()
            self.depth -= 1
            return inner
        raise fail(token.at, f"a {self.source[token.at - 1]} is not expected here.")

    def word(self, token: Token) -> Expr:
        upper = token.value.upper()
        following = self.peek()
        if following is None or following.value != "(" or following.kind != "symbol":
            if upper in ("TRUE", "FALSE"):
                return Flag(upper == "TRUE", token.at)
            raise fail(token.at, f"{token.value} is not a column. Put column names in braces.")
        if upper not in FUNCTIONS:
            raise fail(token.at, f"there is no function called {token.value}.")
        self.place += 1
        self.nested(token.at)
        args: list[Expr] = []
        if not self.is_symbol(")"):
            args.append(self.expression())
            while self.is_symbol(","):
                self.take()
                args.append(self.expression())
        self.expect_close()
        self.depth -= 1
        low, high = FUNCTIONS[upper]
        if not low <= len(args) <= high:
            takes = (
                f"{low} value{'s' if low != 1 else ''}"
                if low == high
                else f"{low} to {high} values"
            )
            raise fail(token.at, f"{upper} takes {takes}.")
        return Call(upper, tuple(args), token.at, within(token.at, *args))


def number_value(token: Token) -> Decimal:
    try:
        return Decimal(number_text(token.value))
    except ValueError as error:
        raise fail(token.at, str(error)) from None


def parse(source: str, *, typed: bool = True) -> Expr:
    """The tree of a formula text. Raises FormulaError with a place when the text is not valid.

    A typed text (with titles) is at most MAX_LENGTH characters. A stored text has column ids in
    braces, which are longer, so its length is not checked again: its size was checked when typed.
    """
    if typed and len(source) > MAX_LENGTH:
        raise FormulaError(f"A formula holds at most {MAX_LENGTH} characters.")
    if not source.strip():
        raise FormulaError("Write a formula.")
    try:
        storable(source)
    except ValueError as error:
        raise FormulaError(str(error)) from None
    parser = Parser(source, tokenize(source))
    tree = parser.expression()
    token = parser.peek()
    if token is not None:
        raise fail(token.at, f"a {source[token.at - 1 : token.end]} is not expected here.")
    return tree


def children(expr: Expr) -> tuple[Expr, ...]:
    """The parts of a node that are nodes too."""
    if isinstance(expr, Call):
        return expr.args
    if isinstance(expr, Negate):
        return (expr.operand,)
    if isinstance(expr, Pair):
        return (expr.left, expr.right)
    return ()
