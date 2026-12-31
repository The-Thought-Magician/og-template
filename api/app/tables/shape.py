"""What a row shows: each cell's value, and the names of the rows it links to and of its files.

The names of a link column come in one query for the whole column, and so do those of a file
column, so the number of queries does not grow with the number of rows.
"""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import String

from app.files import ATTACHED
from app.models import File, RowFile, RowLink, TableColumn, TableRow
from app.tables.columns import first_column
from app.tables.kinds import stores_links


class RowOut(BaseModel):
    id: UUID
    cells: dict[str, Any]


Listed = Callable[
    [AsyncSession, TableColumn, list[UUID]], Awaitable[dict[UUID, list[dict[str, str]]]]
]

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


async def link_names(
    session: AsyncSession, column: TableColumn, row_ids: list[UUID]
) -> dict[UUID, list[dict[str, str]]]:
    """Each row's links, in order, with the name (first column) of each linked row."""
    stores = stores_links(column)
    key = column.id if stores else UUID(column.options["partner"])
    owner, linked = (
        (RowLink.row_id, RowLink.target_id) if stores else (RowLink.target_id, RowLink.row_id)
    )
    head = await first_column(session, UUID(column.options["table"]))
    name = TableRow.cells[str(head.id)].astext if head else literal("", String)
    found = await session.execute(
        select(owner, linked, name)
        .select_from(RowLink)
        .join(TableRow, TableRow.id == linked)
        .where(RowLink.column_id == key, owner.in_(row_ids))
        .order_by(RowLink.position)
    )
    shown: dict[UUID, list[dict[str, str]]] = {}
    for row_id, target, label in found:
        shown.setdefault(row_id, []).append({"id": str(target), "name": label or ""})
    return shown


async def file_names(
    session: AsyncSession, column: TableColumn, row_ids: list[UUID]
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


def plain(column: TableColumn, row: TableRow) -> object:
    if column.kind in WORKED_OUT:
        return WORKED_OUT[column.kind](row)
    return row.cells.get(str(column.id))


async def shape(
    session: AsyncSession, columns: list[TableColumn], rows: list[TableRow]
) -> list[RowOut]:
    """The rows in the order given, each with a value for every column of the table."""
    cells: dict[UUID, dict[str, object]] = {row.id: {} for row in rows}
    ids = [row.id for row in rows]
    for column in columns:
        key = str(column.id)
        if column.kind in LISTED:
            found = await LISTED[column.kind](session, column, ids)
            for row in rows:
                cells[row.id][key] = found.get(row.id, [])
        else:
            for row in rows:
                cells[row.id][key] = plain(column, row)
    return [RowOut(id=row.id, cells=cells[row.id]) for row in rows]
