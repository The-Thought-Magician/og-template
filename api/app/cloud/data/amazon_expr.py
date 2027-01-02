"""DynamoDB's expression language, read into a tree and never run as code.

Condition, filter and key condition expressions become nodes such as ("and", left, right),
("cmp", "=", operand, operand) and ("fn", "begins_with", [operand, operand]). Update expressions
become a list of actions, and projections a list of paths. A path is a tuple of steps, where a
step is ("name", text) or ("index", number). Names start with `#` and values with `:`; both are
looked up in the request's ExpressionAttributeNames and ExpressionAttributeValues, and a lookup
that fails or a name that is never used is refused, as DynamoDB refuses it.
"""

import re
from dataclasses import dataclass, field
from typing import Any

from app.cloud.call import Refused

MAX_LENGTH = 4 * 1024
MAX_OPERATORS = 300
MAX_DEPTH = 64
MAX_REFERENCE_BYTES = 255
CONDITION_FUNCTIONS = {
    "attribute_exists",
    "attribute_not_exists",
    "attribute_type",
    "begins_with",
    "contains",
}
OPERAND_FUNCTIONS = {"size"}
UPDATE_FUNCTIONS = {"if_not_exists", "list_append"}
COMPARISONS = {"=", "<>", "<", "<=", ">", ">="}
KEYWORDS = {"AND", "OR", "NOT", "BETWEEN", "IN"}
TOKEN = re.compile(
    r"\s*(?:(?P<ref>[#:][A-Za-z0-9_]+)|(?P<word>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<num>\d+)|(?P<op><>|<=|>=|[=<>(),.\[\]+\-]))"
)


def invalid(message: str) -> Refused:
    return Refused("ValidationException", message, 400)


@dataclass
class Names:
    """The request's name and value maps, with the references used so far."""

    names: dict[str, str] = field(default_factory=dict)
    values: dict[str, dict[str, Any]] = field(default_factory=dict)
    used: set[str] = field(default_factory=set)

    def name(self, ref: str) -> str:
        if ref not in self.names:
            raise invalid(
                f"An expression attribute name used in the document is not defined; "
                f"attribute name: {ref}"
            )
        self.used.add(ref)
        return self.names[ref]

    def value(self, ref: str) -> dict[str, Any]:
        if ref not in self.values:
            raise invalid(
                f"An expression attribute value used in expression is not defined; "
                f"attribute value: {ref}"
            )
        self.used.add(ref)
        return self.values[ref]

    def check_all_used(self) -> None:
        """A name or value that no expression uses is refused, as DynamoDB refuses it."""
        unused_names = sorted(set(self.names) - self.used)
        if unused_names:
            raise invalid(
                "Value provided in ExpressionAttributeNames unused in expressions: "
                f"keys: {{{', '.join(unused_names)}}}"
            )
        unused_values = sorted(set(self.values) - self.used)
        if unused_values:
            raise invalid(
                "Value provided in ExpressionAttributeValues unused in expressions: "
                f"keys: {{{', '.join(unused_values)}}}"
            )


def check_map_references(names: dict[str, str], values: dict[str, Any]) -> None:
    """Names start with `#` and values with `:`, and each is at most 255 bytes."""
    for key in names:
        if not key.startswith("#") or len(key) > MAX_REFERENCE_BYTES:
            raise invalid("ExpressionAttributeNames must begin with #, and be at most 255 bytes")
    for key in values:
        if not key.startswith(":") or len(key) > MAX_REFERENCE_BYTES:
            raise invalid("ExpressionAttributeValues must begin with :, and be at most 255 bytes")


def tokenize(text: str) -> list[tuple[str, str]]:
    if len(text.encode()) > MAX_LENGTH:
        raise invalid("Expression size has exceeded the maximum allowed size: 4096 bytes")
    tokens: list[tuple[str, str]] = []
    position = 0
    text = text.rstrip()
    while position < len(text):
        found = TOKEN.match(text, position)
        if found is None:
            raise invalid(f"Invalid expression: unexpected character at {position + 1}")
        position = found.end()
        # One group always matches: the pattern's alternatives cover every token.
        kind = next(k for k in ("ref", "word", "num", "op") if found.group(k) is not None)
        tokens.append((kind, found.group(kind)))
    return tokens


class Parser:
    """Recursive descent over the tokens. Each node is a tuple, so it can be compared in tests."""

    def __init__(self, text: str, names: Names) -> None:
        self.tokens = tokenize(text)
        self.position = 0
        self.names = names
        self.operators = 0
        self.depth = 0

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.position] if self.position < len(self.tokens) else None

    def _next(self) -> tuple[str, str]:
        token = self._peek()
        if token is None:
            raise invalid("Invalid expression: unexpected end of expression")
        self.position += 1
        return token

    def _is(self, text: str, upper: bool = True) -> bool:
        token = self._peek()
        if token is None:
            return False
        value = token[1].upper() if upper and token[0] == "word" else token[1]
        return token[0] in ("word", "op") and value == text

    def _expect(self, text: str) -> None:
        if not self._is(text):
            raise invalid(f"Invalid expression: expected {text}")
        self.position += 1

    def _count(self) -> None:
        self.operators += 1
        if self.operators > MAX_OPERATORS:
            raise invalid("Operand and operator count exceeds the maximum allowed: 300")

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise invalid("Expression nesting is too deep")

    def finish(self) -> None:
        if self.position != len(self.tokens):
            raise invalid("Invalid expression: unexpected token at the end")

    # Conditions

    def condition(self) -> tuple[Any, ...]:
        node = self._or()
        self.finish()
        return node

    def _or(self) -> tuple[Any, ...]:
        node = self._and()
        while self._is("OR"):
            self._count()
            self.position += 1
            node = ("or", node, self._and())
        return node

    def _and(self) -> tuple[Any, ...]:
        node = self._not()
        while self._is("AND"):
            self._count()
            self.position += 1
            node = ("and", node, self._not())
        return node

    def _not(self) -> tuple[Any, ...]:
        if self._is("NOT"):
            self._count()
            self.position += 1
            self._enter()
            node = ("not", self._not())
            self.depth -= 1
            return node
        return self._primary()

    def _primary(self) -> tuple[Any, ...]:
        if self._is("("):
            self.position += 1
            self._enter()
            node = self._or()
            self._expect(")")
            self.depth -= 1
            return node
        token = self._peek()
        if token is not None and token[0] == "word" and token[1].lower() in CONDITION_FUNCTIONS:
            if self._function_follows():
                return self._function_condition()
        left = self.operand()
        if self._is("BETWEEN"):
            self._count()
            self.position += 1
            low = self.operand()
            self._expect("AND")
            high = self.operand()
            return ("between", left, low, high)
        if self._is("IN"):
            self._count()
            self.position += 1
            return ("in", left, self._list())
        token = self._peek()
        if token is None or token[1] not in COMPARISONS:
            raise invalid("Invalid expression: a comparison or a function is expected")
        self._count()
        self.position += 1
        return ("cmp", token[1], left, self.operand())

    def _function_follows(self) -> bool:
        following = self.tokens[self.position + 1] if self.position + 1 < len(self.tokens) else None
        return following == ("op", "(")

    def _function_condition(self) -> tuple[Any, ...]:
        name = self._next()[1].lower()
        self._count()
        args = self._arguments()
        expected = {
            "attribute_exists": 1,
            "attribute_not_exists": 1,
            "attribute_type": 2,
            "begins_with": 2,
            "contains": 2,
        }[name]
        if len(args) != expected:
            raise invalid(f"Invalid number of argument(s) for function: {name}")
        return ("fn", name, args)

    def _arguments(self) -> list[tuple[Any, ...]]:
        self._expect("(")
        args: list[tuple[Any, ...]] = []
        if self._is(")"):
            self.position += 1
            return args
        while True:
            args.append(self.operand())
            if self._is(","):
                self.position += 1
                continue
            self._expect(")")
            return args

    def _list(self) -> list[tuple[Any, ...]]:
        self._expect("(")
        items = [self.operand()]
        while self._is(","):
            self.position += 1
            items.append(self.operand())
        self._expect(")")
        if len(items) > 100:
            raise invalid("Invalid expression: IN list has more than 100 members")
        return items

    # Operands

    def operand(self) -> tuple[Any, ...]:
        token = self._next()
        if token[0] == "ref" and token[1].startswith(":"):
            # Checked now, as DynamoDB checks it, even when no item is read to evaluate it.
            self.names.value(token[1])
            return ("value", token[1])
        if token[0] == "word" and token[1].lower() == "size" and self._is("("):
            self._count()
            args = self._arguments()
            if len(args) != 1:
                raise invalid("Invalid number of argument(s) for function: size")
            return ("size", args[0])
        if token[0] in ("ref", "word") and not token[1].startswith(":"):
            return self._path(token)
        raise invalid(f"Invalid expression: unexpected {token[1]}")

    def _path(self, first: tuple[str, str]) -> tuple[Any, ...]:
        steps: list[tuple[str, Any]] = [self._step(first)]
        while True:
            token = self._peek()
            if token == ("op", "."):
                self.position += 1
                steps.append(self._step(self._next()))
            elif token == ("op", "["):
                self.position += 1
                index = self._next()
                if index[0] != "num":
                    raise invalid("Invalid expression: a list index must be a number")
                self._expect("]")
                steps.append(("index", int(index[1])))
            else:
                return ("path", tuple(steps))

    def _step(self, token: tuple[str, str]) -> tuple[str, str]:
        if token[0] == "ref" and token[1].startswith("#"):
            return ("name", self.names.name(token[1]))
        if token[0] == "word" and token[1].upper() not in KEYWORDS:
            return ("name", token[1])
        raise invalid(f"Invalid expression: {token[1]} is not an attribute name")


def condition(text: str, names: Names) -> tuple[Any, ...]:
    """A condition or filter expression, read into a tree."""
    parser = Parser(text, names)
    return parser.condition()


def projection(text: str, names: Names) -> list[tuple[Any, ...]]:
    """A projection: paths separated by commas."""
    parser = Parser(text, names)
    paths = [parser.operand()]
    while parser._is(","):
        parser.position += 1
        paths.append(parser.operand())
    parser.finish()
    for path in paths:
        if path[0] != "path":
            raise invalid("Invalid ProjectionExpression: only attribute paths can be projected")
    return paths


def key_condition(text: str, names: Names) -> tuple[Any, ...]:
    """A key condition is a condition; the caller checks its shape for the table's keys."""
    return condition(text, names)


UPDATE_WORDS = {"SET", "REMOVE", "ADD", "DELETE"}


def update(text: str, names: Names) -> list[tuple[str, Any, Any]]:
    """An update expression as (action, path, operand) triples; REMOVE has no operand."""
    parser = Parser(text, names)
    actions: list[tuple[str, Any, Any]] = []
    seen: set[str] = set()
    while parser._peek() is not None:
        word = parser._next()
        if word[0] != "word" or word[1].upper() not in UPDATE_WORDS:
            raise invalid("Invalid UpdateExpression: expected SET, REMOVE, ADD or DELETE")
        action = word[1].upper()
        if action in seen:
            raise invalid(f'The "{action}" section can only be used once in an update expression;')
        seen.add(action)
        while True:
            actions.extend(_update_action(parser, action))
            if parser._is(","):
                parser.position += 1
                continue
            break
    parser.finish()
    return actions


def _update_action(parser: Parser, action: str) -> list[tuple[str, Any, Any]]:
    target = parser.operand()
    if target[0] != "path":
        raise invalid("Invalid UpdateExpression: an update target must be a path")
    if action == "REMOVE":
        return [("REMOVE", target, None)]
    if action == "SET":
        parser._expect("=")
        return [("SET", target, _set_value(parser))]
    value = parser.operand()
    if value[0] != "value":
        raise invalid(f"Invalid UpdateExpression: {action} takes a value")
    return [(action, target, value)]


def _set_value(parser: Parser) -> tuple[Any, ...]:
    """The right side of SET: a value, a path, `a + b`, `a - b`, if_not_exists or list_append."""
    left = _set_operand(parser)
    token = parser._peek()
    if token in (("op", "+"), ("op", "-")):
        parser.position += 1
        parser._count()
        return ("arith", token[1], left, _set_operand(parser))
    return left


def _set_operand(parser: Parser) -> tuple[Any, ...]:
    token = parser._peek()
    if token is not None and token[0] == "word" and token[1].lower() in UPDATE_FUNCTIONS:
        parser.position += 1
        parser._count()
        args = parser._arguments()
        expected = 2
        if len(args) != expected:
            raise invalid(f"Invalid number of argument(s) for function: {token[1].lower()}")
        return ("fn", token[1].lower(), args)
    return parser.operand()
