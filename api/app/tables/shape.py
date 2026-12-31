"""What a row shows: each cell's value, the names of its linked rows and files, and the values of
its formulas, lookups and rollups.

The names of a link column come in one query for the whole column, and so do those of a file
column. The worked-out values of a page come in one query for the whole page, so the number of
queries does not grow with the number of rows or columns.
"""

from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy import func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.types import String

from app.files import ATTACHED
from app.models import BookTable, File, RowFile, RowLink, TableColumn, TableRow
from app.tables.computed import lookup_total, lookup_values, read_computed
from app.tables.computed_kinds import COMPUTED
from app.tables.formula_sql import as_text, reference, text_kind
from app.tables.kinds import LINK_ROWS_SHOWN, link_columns
from app.tables.reads import Context, family

UTC_ZONE = ZoneInfo("UTC")


class RowOut(BaseModel):
    id: UUID
    cells: dict[str, Any]


Listed = Callable[[AsyncSession, Context, TableColumn, list[UUID]], Awaitable[dict[UUID, Any]]]
WORKED_OUT: dict[str, Callable[[TableRow], object]] = {
    "created_at": lambda row: row.created_at.isoformat(),
    "updated_at": lambda row: row.updated_at.isoformat(),
    "created_by": lambda row: str(row.created_by) if row.created_by else None,
}


async def columns_of(session: AsyncSession, table_id: UUID) -> list[TableColumn]:
    found = await session.scalars(
        select(TableColumn)
        .where(TableColumn.table_id == table_id)
        .order_by(TableColumn.position, TableColumn.id)
    )
    return list(found)


async def context_for(session: AsyncSession, table_id: UUID, zone: ZoneInfo = UTC_ZONE) -> Context:
    """The read context of a table's book: every column of the book, by id, and the moment of
    the request in its zone."""
    book = select(BookTable.book_id).where(BookTable.id == table_id).scalar_subquery()
    found = await session.scalars(
        select(TableColumn)
        .join(BookTable, BookTable.id == TableColumn.table_id)
        .where(BookTable.book_id == book)
    )
    return context_of(list(found), zone)


def context_of(columns: list[TableColumn], zone: ZoneInfo = UTC_ZONE) -> Context:
    """The read context for columns that are already loaded, at the moment of the request."""
    now = datetime.now(zone)
    return Context({str(c.id): c for c in columns}, zone.key, now.date(), now)


async def link_names(
    session: AsyncSession, ctx: Context, column: TableColumn, row_ids: list[UUID]
) -> dict[UUID, dict[str, Any]]:
    """Each row's links: the first LINK_ROWS_SHOWN by place then id, with the name (the first
    column) of each linked row, and the number of links. The places are counted in the query."""
    key, owner, linked = link_columns(column)
    head = min(
        (c for c in ctx.columns.values() if c.table_id == UUID(column.options["table"])),
        key=lambda c: (c.position, c.id),
        default=None,
    )
    name: ColumnElement[Any] = literal("", String())
    if head is not None:
        name = as_text(reference(head, TableRow, ctx), text_kind(head, ctx), ctx)
    ranked = (
        select(
            owner.label("owner"),
            linked.label("linked"),
            func.row_number()
            .over(partition_by=owner, order_by=(RowLink.position, linked))
            .label("rank"),
            func.count().over(partition_by=owner).label("total"),
        )
        .where(RowLink.column_id == key, owner.in_(row_ids))
        .subquery()
    )
    found = await session.execute(
        select(ranked.c.owner, ranked.c.linked, name, ranked.c.total)
        .select_from(ranked)
        .join(TableRow, TableRow.id == ranked.c.linked)
        .where(ranked.c.rank <= LINK_ROWS_SHOWN)
        .order_by(ranked.c.owner, ranked.c.rank)
    )
    shown: dict[UUID, dict[str, Any]] = {}
    for row_id, target, label, total in found:
        entry = shown.setdefault(row_id, {"rows": [], "total": total})
        entry["rows"].append({"id": str(target), "name": label or ""})
    return shown


async def file_names(
    session: AsyncSession, ctx: Context, column: TableColumn, row_ids: list[UUID]
) -> dict[UUID, list[dict[str, str]]]:
    found = await session.execute(
        select(RowFile.row_id, File.id, File.name)
        .join(File, File.id == RowFile.file_id)
        .where(RowFile.column_id == column.id, RowFile.row_id.in_(row_ids), ATTACHED)
        .order_by(File.name, File.id)
    )
    shown: dict[UUID, list[dict[str, str]]] = {}
    for row_id, file, name in found:
        shown.setdefault(row_id, []).append({"id": str(file), "name": name})
    return shown


LISTED: dict[str, Listed] = {"link": link_names, "file": file_names}
EMPTY: dict[str, Callable[[], Any]] = {"link": lambda: {"rows": [], "total": 0}, "file": list}


def present(value_family: str, value: object) -> object:
    """A worked-out value as the page shows it: numbers as plain text, days and moments as ISO."""
    if value is None:
        return None
    if value_family == "number":
        return format(Decimal(str(value)).normalize(), "f")
    if value_family in ("date", "moment"):
        return value.isoformat()  # type: ignore[attr-defined]
    return value


async def worked_out(
    session: AsyncSession, ctx: Context, columns: list[TableColumn], ids: list[UUID]
) -> dict[UUID, dict[str, object]]:
    """The values of the formula, lookup and rollup columns of the rows, in one query."""
    parts: list[tuple[TableColumn, str, ColumnElement[Any]]] = []
    for column in columns:
        if column.kind not in COMPUTED:
            continue
        if column.kind == "lookup":
            parts.append((column, "values", lookup_values(column, TableRow, ctx)))
            parts.append((column, "total", lookup_total(column, TableRow, ctx)))
        else:
            parts.append((column, "value", read_computed(column, TableRow, ctx)))
    if not parts or not ids:
        return {}
    found = await session.execute(
        select(TableRow.id, *(expr for _, _, expr in parts)).where(TableRow.id.in_(ids))
    )
    shown: dict[UUID, dict[str, object]] = {}
    for row_id, *values in found:
        entry: dict[str, object] = {}
        for (column, part, _), value in zip(parts, values, strict=True):
            key = str(column.id)
            if part == "value":
                entry[key] = present(family(column, ctx), value)
            else:
                lookup = entry.setdefault(key, {"values": [], "total": 0})
                if part == "values":
                    lookup["values"] = list(value or [])  # type: ignore[index]
                else:
                    lookup["total"] = value  # type: ignore[index]
        shown[row_id] = entry
    return shown


def plain(column: TableColumn, row: TableRow) -> object:
    if column.kind in WORKED_OUT:
        return WORKED_OUT[column.kind](row)
    return row.cells.get(str(column.id))


async def shape(
    session: AsyncSession, ctx: Context, columns: list[TableColumn], rows: list[TableRow]
) -> list[RowOut]:
    """The rows in the order given, each with a value for every column of the table."""
    ids = [row.id for row in rows]
    worked = await worked_out(session, ctx, columns, ids)
    cells: dict[UUID, dict[str, object]] = {row.id: {} for row in rows}
    for column in columns:
        key = str(column.id)
        if column.kind in COMPUTED:
            for row in rows:
                cells[row.id][key] = worked.get(row.id, {}).get(key)
        elif column.kind in LISTED:
            found = await LISTED[column.kind](session, ctx, column, ids)
            for row in rows:
                cells[row.id][key] = found.get(row.id, EMPTY[column.kind]())
        else:
            for row in rows:
                cells[row.id][key] = plain(column, row)
    return [RowOut(id=row.id, cells=cells[row.id]) for row in rows]
