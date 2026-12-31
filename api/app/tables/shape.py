"""What a row shows: each cell's value, and the names of the rows it links to and of its files.

The names of a link column come in one query for the whole column, and so do those of a file
column, so the number of queries does not grow with the number of rows.
"""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import String

from app.files import ATTACHED
from app.models import File, RowFile, RowLink, TableColumn, TableRow
from app.tables.columns import first_column
from app.tables.kinds import LINK_ROWS_SHOWN, link_columns


class RowOut(BaseModel):
    id: UUID
    cells: dict[str, Any]


Listed = Callable[[AsyncSession, TableColumn, list[UUID]], Awaitable[dict[UUID, Any]]]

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
) -> dict[UUID, dict[str, Any]]:
    """Each row's links: the first LINK_ROWS_SHOWN by place then id, with the name (first column)
    of each linked row, and the number of links. The places are counted in the query, not here."""
    key, owner, linked = link_columns(column)
    head = await first_column(session, UUID(column.options["table"]))
    name = TableRow.cells[str(head.id)].astext if head else literal("", String)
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
EMPTY: dict[str, Callable[[], Any]] = {"link": lambda: {"rows": [], "total": 0}, "file": list}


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
                cells[row.id][key] = found.get(row.id, EMPTY[column.kind]())
        else:
            for row in rows:
                cells[row.id][key] = plain(column, row)
    return [RowOut(id=row.id, cells=cells[row.id]) for row in rows]
