"""Activity lines on a card: what happened, kept to the newest ones on each board."""

from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import BoardActivity, Card

ACTIVITY_KEPT = 1000


async def record(
    session: AsyncSession,
    card: Card,
    user_id: UUID,
    kind: str,
    *,
    name: str | None = None,
    person_id: UUID | None = None,
) -> None:
    """Call with the board locked."""
    session.add(
        BoardActivity(
            board_id=card.board_id,
            card_id=card.id,
            user_id=user_id,
            kind=kind,
            name=name,
            person_id=person_id,
        )
    )
    await session.flush()
    await trim(session, card.board_id)


async def trim(session: AsyncSession, board_id: UUID) -> None:
    old = (
        select(BoardActivity.id)
        .where(BoardActivity.board_id == board_id)
        .order_by(BoardActivity.id.desc())
        .offset(ACTIVITY_KEPT)
    )
    await session.execute(delete(BoardActivity).where(BoardActivity.id.in_(old)))
