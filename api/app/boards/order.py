"""Integer positions. Call these with the board locked."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import ARRAY, ColumnElement, Uuid, cast, func, literal, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import BoardList, Card, Checklist, ChecklistItem

BAD_BEFORE = "You cannot move it in front of that one."

Ordered = type[BoardList] | type[Card] | type[Checklist] | type[ChecklistItem]


async def end_of(session: AsyncSession, model: Ordered, among: ColumnElement[bool]) -> int:
    return (await session.scalar(select(func.max(model.position)).where(among)) or 0) + 1


async def ids_in_order(
    session: AsyncSession, model: Ordered, among: ColumnElement[bool]
) -> list[UUID]:
    query = select(model.id).where(among).order_by(model.position, model.id)
    return list(await session.scalars(query))


async def renumber(session: AsyncSession, model: Ordered, ids: list[UUID]) -> None:
    """Gives the rows the positions 1, 2, 3 in this order, in one statement."""
    order = cast(literal(ids, ARRAY(Uuid)), ARRAY(Uuid))
    await session.execute(
        update(model).where(model.id.in_(ids)).values(position=func.array_position(order, model.id))
    )


async def place(
    session: AsyncSession,
    model: Ordered,
    among: ColumnElement[bool],
    moved: UUID,
    before: UUID | None,
) -> None:
    """Puts the moved row in front of `before`, or at the end."""
    ids = [id for id in await ids_in_order(session, model, among) if id != moved]
    if before is not None and before not in ids:
        raise HTTPException(422, BAD_BEFORE)
    ids.insert(len(ids) if before is None else ids.index(before), moved)
    await renumber(session, model, ids)


async def check_not_archived(
    session: AsyncSession, model: type[BoardList] | type[Card], id: UUID | None
) -> None:
    """Archived rows keep their place, so nothing can be put in front of one."""
    if id is not None and await session.scalar(
        select(model.id).where(model.id == id, model.archived_at.is_not(None))
    ):
        raise HTTPException(422, BAD_BEFORE)
