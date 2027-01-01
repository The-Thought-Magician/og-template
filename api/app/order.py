"""Integer positions. Call these with the board or book locked."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import ARRAY, ColumnElement, Uuid, cast, func, literal, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    BoardList,
    BookTable,
    Card,
    Checklist,
    ChecklistItem,
    MoneyCategory,
    TableColumn,
    TableRow,
    TableView,
)

BAD_BEFORE = "You cannot move it in front of that one."

Ordered = (
    type[BoardList]
    | type[Card]
    | type[Checklist]
    | type[ChecklistItem]
    | type[BookTable]
    | type[TableColumn]
    | type[TableRow]
    | type[TableView]
    | type[MoneyCategory]
)


async def end_of(session: AsyncSession, model: Ordered, among: ColumnElement[bool]) -> int:
    return (await session.scalar(select(func.max(model.position)).where(among)) or 0) + 1


async def ids_in_order(
    session: AsyncSession, model: Ordered, among: ColumnElement[bool]
) -> list[UUID]:
    query = select(model.id).where(among).order_by(model.position, model.id)
    return list(await session.scalars(query))


async def renumber(session: AsyncSession, model: Ordered, ids: list[UUID]) -> None:
    """Gives the rows the positions 1, 2, 3 in this order, in one statement. Only the rows whose
    position changes are written."""
    listed = (
        func.unnest(cast(literal(ids, ARRAY(Uuid)), ARRAY(Uuid)))
        .table_valued("id", with_ordinality="place")
        .render_derived()
    )
    await session.execute(
        update(model)
        .where(model.id == listed.c.id, model.position != listed.c.place)
        .values(position=listed.c.place)
    )


def arrange(ids: list[UUID], moved: UUID, before: UUID | None) -> list[UUID]:
    """The ids in their new order, with the moved one in front of `before` or at the end."""
    rest = [id for id in ids if id != moved]
    if before is not None and before not in rest:
        raise HTTPException(422, BAD_BEFORE)
    rest.insert(len(rest) if before is None else rest.index(before), moved)
    return rest


async def place(
    session: AsyncSession,
    model: Ordered,
    among: ColumnElement[bool],
    moved: UUID,
    before: UUID | None,
) -> None:
    """Puts the moved row in front of `before`, or at the end."""
    ids = await ids_in_order(session, model, among)
    await renumber(session, model, arrange(ids, moved, before))


async def check_not_archived(
    session: AsyncSession, model: type[BoardList] | type[Card], id: UUID | None
) -> None:
    """Archived rows keep their place, so nothing can be put in front of one."""
    if id is not None and await session.scalar(
        select(model.id).where(model.id == id, model.archived_at.is_not(None))
    ):
        raise HTTPException(422, BAD_BEFORE)
