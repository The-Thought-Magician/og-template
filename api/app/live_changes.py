"""Tells the open pages of a team's members that a board or a book changed."""

import asyncio
import logging
from collections.abc import Callable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import BackgroundTasks, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.live import Live
from app.models import TeamMember

logger = logging.getLogger(__name__)


async def announce(
    live: Live,
    sessions: async_sessionmaker[AsyncSession],
    team_id: UUID,
    kind: Literal["board", "book"],
    ids: tuple[UUID, ...],
) -> None:
    try:
        async with sessions() as session:
            members = list(
                await session.scalars(
                    select(TeamMember.user_id).where(TeamMember.team_id == team_id)
                )
            )
        await asyncio.gather(*(live.changed(user, kind, id) for user in members for id in ids))
    except Exception as error:  # The work is already saved, whatever went wrong here.
        logger.warning("Live update not sent: %s", type(error).__name__)


Tell = Callable[..., None]


def teller_for(kind: Literal["board", "book"]) -> Callable[[Request, BackgroundTasks], Tell]:
    """A dependency that tells the open pages of one kind. Call after the commit."""

    def teller(request: Request, background: BackgroundTasks) -> Tell:
        def tell(team_id: UUID, *ids: UUID) -> None:
            live: Live = request.app.state.live
            if live.platform is not None and ids:
                background.add_task(announce, live, request.app.state.sessions, team_id, kind, ids)

        return tell

    return teller


Teller = Annotated[Tell, Depends(teller_for("board"))]
BookTeller = Annotated[Tell, Depends(teller_for("book"))]
