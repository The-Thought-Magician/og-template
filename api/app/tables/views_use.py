"""Checks that a change to a table's columns leaves each of its views what it was.

A view that filters by a column, or groups, charts or calendars by it, cannot lose that column or
change what it means: the change answers 409 and nothing changes. A column that a view only shows,
sorts, hides, orders or sizes is taken out of the view, without a fuss. Each check reads the book's
columns as they will be after the change, so a worked-out column is checked as it would then read.
"""

from collections.abc import Set as AbstractSet
from dataclasses import replace
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import TableView
from app.tables.reads import Context
from app.tables.view_options import settle_view, without

IN_USE = 'The view "{title}" uses this column.'


async def check_views(
    session: AsyncSession,
    team_id: UUID,
    table_id: UUID,
    ctx: Context,
    dropped: AbstractSet[str] = frozenset(),
) -> None:
    """Each view of the table, with the dropped columns taken out, must still be valid against the
    book's columns in `ctx`, as they are after the change. Call with the table locked."""
    views = await session.scalars(
        select(TableView)
        .where(TableView.table_id == table_id)
        .order_by(TableView.position, TableView.id)
    )
    for view in views:
        kept = without(view.options, set(dropped))
        try:
            await settle_view(session, team_id, ctx, table_id, view.kind, kept)
        except HTTPException:
            raise HTTPException(409, IN_USE.format(title=view.title)) from None
        if kept != view.options:
            view.options = kept


async def after_removal(
    session: AsyncSession,
    team_id: UUID,
    ctx: Context,
    removed: list[UUID],
    *,
    skip_table: UUID | None = None,
) -> None:
    """Checks the views of every table that loses columns, the ones of `skip_table` aside (it is
    being deleted with its views). `ctx` is the book before the removal. Call before the columns
    are deleted."""
    gone = {str(column) for column in removed}
    after = replace(ctx, columns={k: c for k, c in ctx.columns.items() if k not in gone})
    table_ids = {c.table_id for k, c in ctx.columns.items() if k in gone} - {skip_table}
    for table_id in table_ids:
        await check_views(session, team_id, table_id, after, gone)


def grid_view(table_id: UUID, position: int) -> TableView:
    """The view a table starts with: a grid, with nothing set."""
    return TableView(
        id=uuid4(), table_id=table_id, title="Grid", kind="grid", options={}, position=position
    )
