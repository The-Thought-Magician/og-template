"""How a column reads in SQL, and its family. Only this file says what a kind reads as.

`read` gives a cell's typed value, null when the cell is empty, for the row given: the table's own
row, or an alias of it for a linked row. `family` says which operators, sorts and searches apply.
Filters, sorts, searches and shapes all go through these two functions.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Boolean, Date, DateTime, Integer, Numeric, Uuid, cast, func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm.util import AliasedClass
from sqlalchemy.sql.elements import ColumnElement

from app.models import RowFile, RowLink, TableColumn, TableRow

Row = type[TableRow] | AliasedClass[TableRow]


@dataclass(frozen=True)
class Context:
    """What a read needs besides the row: the columns it may refer to by id, the zone of the
    request, today in that zone, and the moment of the request."""

    columns: dict[str, TableColumn]
    zone: str
    today: date
    now: datetime


FAMILIES: dict[str, str] = {
    "text": "text",
    "long_text": "text",
    "url": "text",
    "email": "text",
    "phone": "text",
    "number": "number",
    "rating": "number",
    "date": "date",
    "created_at": "moment",
    "updated_at": "moment",
    "checkbox": "checkbox",
    "choice": "choice",
    "choices": "choices",
    "person": "person",
    "created_by": "person",
    "link": "link",
    "file": "file",
}


def family(column: TableColumn, ctx: Context) -> str:
    """The family of a column's values: the operators, sorts and searches that apply to them."""
    if column.kind == "date" and column.options.get("time"):
        return "moment"
    return FAMILIES[column.kind]


def read(column: TableColumn, row: Row, ctx: Context) -> ColumnElement[Any]:
    """The typed SQL value of a column for a row, null when empty."""
    return READS[column.kind](column, row)


def _cell(column: TableColumn, row: Row) -> ColumnElement[Any]:
    return row.cells[str(column.id)]


def _text(column: TableColumn, row: Row) -> ColumnElement[Any]:
    return _cell(column, row).astext


def _number(column: TableColumn, row: Row) -> ColumnElement[Any]:
    return cast(_cell(column, row).astext, Numeric(21, 6))


def _date(column: TableColumn, row: Row) -> ColumnElement[Any]:
    if column.options.get("time"):
        return cast(_cell(column, row).astext, DateTime(timezone=True))
    return cast(_cell(column, row).astext, Date)


def _links(column: TableColumn, row: Row) -> ColumnElement[Any]:
    """The ids of the rows a link cell holds, in place order. Null when it holds none."""
    partner = UUID(column.options["partner"])
    if column.id < partner:
        return (
            select(func.array_agg(aggregate_order_by(RowLink.target_id, RowLink.position)))
            .where(RowLink.column_id == column.id, RowLink.row_id == row.id)
            .scalar_subquery()
        )
    return (
        select(func.array_agg(aggregate_order_by(RowLink.row_id, RowLink.position)))
        .where(RowLink.column_id == partner, RowLink.target_id == row.id)
        .scalar_subquery()
    )


def _files(column: TableColumn, row: Row) -> ColumnElement[Any]:
    return (
        select(func.array_agg(RowFile.file_id))
        .where(RowFile.column_id == column.id, RowFile.row_id == row.id)
        .scalar_subquery()
    )


READS: dict[str, Any] = {
    "text": _text,
    "long_text": _text,
    "url": _text,
    "email": _text,
    "phone": _text,
    "choice": _text,
    "choices": _cell,
    "number": _number,
    "checkbox": lambda column, row: cast(_cell(column, row).astext, Boolean),
    "date": _date,
    "person": lambda column, row: cast(_cell(column, row).astext, Uuid),
    "rating": lambda column, row: cast(_cell(column, row).astext, Integer),
    "link": _links,
    "file": _files,
    "created_at": lambda column, row: row.created_at.expression,
    "updated_at": lambda column, row: row.updated_at.expression,
    "created_by": lambda column, row: row.created_by.expression,
}
