"""Checks that a change to a table's columns leaves each of its views what it was.

A view that filters by a column, or groups, charts or calendars by it, cannot lose that column or
change its kind: the change answers 409 and nothing changes. A column that a view only shows,
sorts, hides, orders or sizes is taken out of the view, without a fuss.
"""

from collections.abc import Set as AbstractSet
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import TableColumn, TableView
from app.tables.view_options import settle_view, without

IN_USE = 'The view "{title}" uses this column.'


async def table_columns(session: AsyncSession, table_id: UUID) -> list[TableColumn]:
    found = await session.scalars(
        select(TableColumn)
        .where(TableColumn.table_id == table_id)
        .order_by(TableColumn.position, TableColumn.id)
    )
    return list(found)


async def check_views(
    session: AsyncSession,
    team_id: UUID,
    table_id: UUID,
    columns: list[TableColumn],
    dropped: AbstractSet[str] = frozenset(),
) -> None:
    """Each view of the table, with the dropped columns taken out, must still be valid against
    `columns`, the table's columns after the change. Call with the table locked."""
    views = await session.scalars(
        select(TableView)
        .where(TableView.table_id == table_id)
        .order_by(TableView.position, TableView.id)
    )
    for view in views:
        kept = without(view.options, set(dropped))
        try:
            await settle_view(session, team_id, columns, view.kind, kept)
        except HTTPException:
            raise HTTPException(409, IN_USE.format(title=view.title)) from None
        view.options = kept


async def after_removal(
    session: AsyncSession,
    team_id: UUID,
    removed: list[UUID],
    *,
    skip_table: UUID | None = None,
) -> None:
    """Checks the views of every table that loses columns, the ones of `skip_table` aside (it is
    being deleted with its views). Call before the columns are deleted."""
    gone = {str(column) for column in removed}
    table_ids = set(
        await session.scalars(select(TableColumn.table_id).where(TableColumn.id.in_(removed)))
    )
    for table_id in table_ids - {skip_table}:
        columns = [c for c in await table_columns(session, table_id) if str(c.id) not in gone]
        await check_views(session, team_id, table_id, columns, gone)


def grid_view(table_id: UUID, position: int) -> TableView:
    """The view a table starts with: a grid, with nothing set."""
    return TableView(
        id=uuid4(), table_id=table_id, title="Grid", kind="grid", options={}, position=position
    )
