"""The $filter of a Table Storage query: parsed to a tree, then run on each entity in Python.

Grammar: comparisons (eq, ne, gt, ge, lt, le) between a property or a literal, joined by and, or,
not and parentheses. Literals are 'text', whole numbers (an L suffix makes Int64), decimals
(Double), true and false, datetime'...', guid'...' and X'hex' for Binary. Nothing from the text
reaches SQL: the tree is checked, then each entity is compared in Python. Depth and length are
limited, so a long filter is refused before it is walked.
"""

import base64
import binascii
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.cloud.data import azure_codec as codec
from app.cloud.data.azure_errors import Failure, table

MAX_TEXT = 8 * 1024
MAX_DEPTH = 40
TOKEN = re.compile(
    r"""\s*(?:
    (?P<text>'(?:[^']|'')*')
  | (?P<binary>[Xx]'[0-9A-Fa-f]*')
  | (?P<typed>(?:datetime|guid)'[^']*')
  | (?P<number>-?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?[LlDd]?)
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<mark>[()])
    )""",
    re.VERBOSE,
)
COMPARE = {"eq": "==", "ne": "!=", "gt": ">", "ge": ">=", "lt": "<", "le": "<="}
WORDS = frozenset({"and", "or", "not", "true", "false", *COMPARE})
NUMERIC = frozenset({codec.INT32, codec.INT64, codec.DOUBLE})
INT64_TEXT = re.compile(r"-?\d+[Ll]")
DOUBLE_TEXT = re.compile(r"-?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?[Dd]?")
INT32_TEXT = re.compile(r"-?\d+")


@dataclass(frozen=True)
class Literal:
    kind: str
    value: Any


@dataclass(frozen=True)
class Prop:
    name: str


@dataclass(frozen=True)
class Compare:
    op: str
    left: Prop | Literal
    right: Prop | Literal


@dataclass(frozen=True)
class Join:
    op: str  # "and", "or" or "not"
    parts: tuple["Node", ...]


Node = Compare | Join


def _refuse(message: str) -> Failure:
    return table("InvalidInput", message, 400)


def _tokens(text: str) -> list[str]:
    if len(text.encode()) > MAX_TEXT:
        raise _refuse("The $filter is longer than 8 KB.")
    out: list[str] = []
    pos = 0
    while text[pos:].strip():
        found = TOKEN.match(text, pos)
        if found is None or found.end() == pos:
            raise _refuse("The $filter has a part it cannot read.")
        out.append(found.group().strip())
        pos = found.end()
    return out


def _number(token: str) -> Literal:
    if INT64_TEXT.fullmatch(token):
        return Literal(codec.INT64, codec.normal(codec.INT64, token[:-1]))
    # Digits alone are an Int32 (DOUBLE_TEXT also matches them, so this check comes first).
    if INT32_TEXT.fullmatch(token):
        return Literal(codec.INT32, codec.normal(codec.INT32, int(token)))
    if DOUBLE_TEXT.fullmatch(token):
        return Literal(codec.DOUBLE, float(token.rstrip("Dd")))
    raise _refuse("A number in the $filter is not one the tables keep.")


def _literal(token: str) -> Literal:
    if token.startswith("'"):
        return Literal(codec.STRING, token[1:-1].replace("''", "'"))
    if token in ("true", "false"):
        return Literal(codec.BOOLEAN, token == "true")
    if token[:2] in ("X'", "x'"):
        try:
            raw = base64.b16decode(token[2:-1].upper())
        except binascii.Error:
            raise _refuse("A binary literal is not hex.") from None
        return Literal(codec.BINARY, base64.b64encode(raw).decode())
    if token.startswith(("datetime'", "guid'")):
        inner = token[token.index("'") + 1 : -1]
        if token.startswith("guid'"):
            try:
                return Literal(codec.GUID, str(uuid.UUID(inner)))
            except ValueError:
                raise _refuse("A guid literal is not a GUID.") from None
        return Literal(codec.DATETIME, codec.stamp_text(codec.parse_stamp(inner)))
    return _number(token)


class _Parser:
    def __init__(self, tokens: list[str]) -> None:
        self.tokens = tokens
        self.at = 0

    def _peek(self) -> str | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def _take(self) -> str:
        token = self._peek()
        if token is None:
            raise _refuse("The $filter ends too early.")
        self.at += 1
        return token

    def expression(self, depth: int = 0) -> Node:
        if depth > MAX_DEPTH:
            raise _refuse("The $filter is nested too deeply.")
        parts = [self._and(depth)]
        while self._peek() == "or":
            self.at += 1
            parts.append(self._and(depth))
        return parts[0] if len(parts) == 1 else Join("or", tuple(parts))

    def _and(self, depth: int) -> Node:
        parts = [self._not(depth)]
        while self._peek() == "and":
            self.at += 1
            parts.append(self._not(depth))
        return parts[0] if len(parts) == 1 else Join("and", tuple(parts))

    def _not(self, depth: int) -> Node:
        # A chain of nots recurses here, so its depth is checked here too.
        if depth > MAX_DEPTH:
            raise _refuse("The $filter is nested too deeply.")
        if self._peek() == "not":
            self.at += 1
            return Join("not", (self._not(depth + 1),))
        if self._peek() == "(":
            self.at += 1
            inner = self.expression(depth + 1)
            if self._take() != ")":
                raise _refuse("The $filter is missing a closing parenthesis.")
            return inner
        return self._compare()

    def _compare(self) -> Compare:
        left = self._operand()
        op = self._take()
        if op not in COMPARE:
            raise _refuse("The $filter needs eq, ne, gt, ge, lt or le between two values.")
        return Compare(op, left, self._operand())

    def _operand(self) -> Prop | Literal:
        token = self._take()
        literal = token[0] in "'-.0123456789" or token.startswith(("datetime'", "guid'"))
        if literal or token[:2] in ("X'", "x'") or token in ("true", "false"):
            return _literal(token)
        if token in WORDS or token in ("(", ")"):
            raise _refuse(f"The $filter has {token} where a value is needed.")
        return Prop(token)


def parse(text: str) -> Node:
    """The tree of a $filter. A refusal names what it cannot read."""
    parser = _Parser(_tokens(text))
    if not parser.tokens:
        raise _refuse("The $filter is empty.")
    tree = parser.expression()
    if parser._peek() is not None:
        raise _refuse("The $filter has extra text at the end.")
    return tree


def _kind(part: Prop | Literal, props: codec.Stored) -> str | None:
    if isinstance(part, Literal):
        return part.kind
    if part.name in ("PartitionKey", "RowKey"):
        return codec.STRING
    if part.name == "Timestamp":
        return codec.DATETIME
    pair = props.get(part.name)
    return None if pair is None else pair[0]


def _value(
    part: Prop | Literal, keys: tuple[str, str], stamp: datetime, props: codec.Stored
) -> Any:
    if isinstance(part, Literal):
        return codec.typed([part.kind, part.value])
    if part.name == "PartitionKey":
        return keys[0]
    if part.name == "RowKey":
        return keys[1]
    if part.name == "Timestamp":
        return stamp
    return codec.typed(props[part.name])


def _compare(node: Compare, keys: tuple[str, str], stamp: datetime, props: codec.Stored) -> bool:
    left_kind, right_kind = _kind(node.left, props), _kind(node.right, props)
    if left_kind is None or right_kind is None:
        # A property the entity lacks matches no comparison.
        return False
    if left_kind != right_kind and not (left_kind in NUMERIC and right_kind in NUMERIC):
        raise _refuse("The $filter compares two values of different types.")
    left = _value(node.left, keys, stamp, props)
    right = _value(node.right, keys, stamp, props)
    return bool(_apply(node.op, left, right))


def _apply(op: str, left: Any, right: Any) -> bool:
    if op == "eq":
        return left == right
    if op == "ne":
        return left != right
    if op == "gt":
        return left > right
    if op == "ge":
        return left >= right
    if op == "lt":
        return left < right
    return left <= right


def matches(node: Node, partition: str, row: str, stamp: datetime, props: codec.Stored) -> bool:
    """Whether an entity passes the filter."""
    keys = (partition, row)
    if isinstance(node, Compare):
        return _compare(node, keys, stamp, props)
    if node.op == "not":
        return not matches(node.parts[0], partition, row, stamp, props)
    if node.op == "and":
        return all(matches(part, partition, row, stamp, props) for part in node.parts)
    return any(matches(part, partition, row, stamp, props) for part in node.parts)
