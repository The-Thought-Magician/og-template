"""The statement language of our Oracle NoSQL tables: the DDL and SELECT subset, parsed to a tree.

Nothing from a client is run as SQL. A statement is read token by token into the dataclasses
below, and only those are used afterwards, so a quote or a semicolon in a value cannot change what
runs. Depth, length and token count are capped before parsing goes deep.
"""

import re
from dataclasses import dataclass
from typing import Any

MAX_CHARS = 10_000
MAX_TOKENS = 4_000
MAX_DEPTH = 32

SCALARS = frozenset(
    {"INTEGER", "LONG", "FLOAT", "DOUBLE", "NUMBER", "BOOLEAN", "STRING", "BINARY", "JSON"}
)
# Words that cannot be a name, so that a missing name fails early with a plain sentence.
RESERVED = frozenset(
    {
        "SELECT",
        "FROM",
        "WHERE",
        "ORDER",
        "BY",
        "LIMIT",
        "OFFSET",
        "CREATE",
        "DROP",
        "ALTER",
        "TABLE",
        "INDEX",
        "ON",
        "AND",
        "OR",
        "NOT",
        "NULL",
        "IS",
        "IN",
        "PRIMARY",
        "KEY",
        "USING",
        "TTL",
        "DAYS",
        "ADD",
        "AS",
        "DEFAULT",
        "IF",
        "EXISTS",
        "SHARD",
        "ASC",
        "DESC",
    }
)
TOKEN = re.compile(
    r"""(?P<ws>\s+)|(?P<comment>--[^\n]*)|(?P<string>'(?:[^']|'')*')"""
    r"""|(?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|(?P<var>\$[A-Za-z_]\w*)"""
    r"""|(?P<name>[A-Za-z_]\w*)|(?P<op><=|>=|<>|!=|[=<>(),;*.+\-])"""
)


class SqlError(ValueError):
    """A statement we cannot read. The message is a plain sentence that may be shown."""


@dataclass(frozen=True)
class TypeSpec:
    name: str
    # Inner types for ARRAY and MAP, enum values, FIXED_BINARY and TIMESTAMP sizes, RECORD fields.
    args: tuple[Any, ...] = ()


@dataclass(frozen=True)
class ColumnDef:
    name: str
    type: TypeSpec
    nullable: bool = True
    has_default: bool = False
    default: Any = None


@dataclass(frozen=True)
class Field:
    name: str


@dataclass(frozen=True)
class Literal:
    value: Any


@dataclass(frozen=True)
class Var:
    name: str


@dataclass(frozen=True)
class Compare:
    op: str
    left: Any
    right: Any


@dataclass(frozen=True)
class Logic:
    op: str
    items: tuple[Any, ...]


@dataclass(frozen=True)
class Not:
    item: Any


@dataclass(frozen=True)
class IsNull:
    name: str
    negated: bool


@dataclass(frozen=True)
class InList:
    name: str
    values: tuple[Any, ...]
    negated: bool


@dataclass(frozen=True)
class IndexField:
    column: str
    path: str | None
    type: TypeSpec | None


@dataclass(frozen=True)
class CreateTable:
    name: str
    if_not_exists: bool
    columns: tuple[ColumnDef, ...]
    primary: tuple[str, ...]
    shard: tuple[str, ...]
    ttl_days: int | None


@dataclass(frozen=True)
class DropTable:
    name: str
    if_exists: bool


@dataclass(frozen=True)
class AlterTable:
    name: str
    add: tuple[ColumnDef, ...]
    drop: tuple[str, ...]
    ttl_days: int | None


@dataclass(frozen=True)
class CreateIndex:
    name: str
    if_not_exists: bool
    table: str
    fields: tuple[IndexField, ...]


@dataclass(frozen=True)
class DropIndex:
    name: str
    if_exists: bool
    table: str


@dataclass(frozen=True)
class Select:
    table: str
    # None means every column.
    fields: tuple[str, ...] | None
    where: Any
    order: tuple[tuple[str, bool], ...]
    limit: int | None
    offset: int


Statement = CreateTable | DropTable | AlterTable | CreateIndex | DropIndex | Select

OPERATIONS = {
    CreateTable: "CREATE_TABLE",
    DropTable: "DROP_TABLE",
    AlterTable: "ALTER_TABLE",
    CreateIndex: "CREATE_INDEX",
    DropIndex: "DROP_INDEX",
    Select: "SELECT",
}


def operation_of(statement: Statement) -> str:
    return OPERATIONS[type(statement)]


def type_text(spec: TypeSpec) -> str:
    """The type as the DDL writes it. `type_of` reads it back to the same tree."""
    if spec.name in ("ARRAY", "MAP"):
        return f"{spec.name}({type_text(spec.args[0])})"
    if spec.name == "ENUM":
        quoted = ", ".join("'" + value.replace("'", "''") + "'" for value in spec.args)
        return f"ENUM({quoted})"
    if spec.name == "RECORD":
        fields = ", ".join(f"{name} {type_text(kind)}" for name, kind in spec.args)
        return f"RECORD({fields})"
    if spec.args:
        return f"{spec.name}({spec.args[0]})"
    return spec.name
