"""Tells the open pages of a team's members that a board changed."""

import asyncio
import logging
from collections.abc import Callable
from typing import Annotated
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
    board_ids: tuple[UUID, ...],
) -> None:
    try:
        async with sessions() as session:
            members = list(
                await session.scalars(
                    select(TeamMember.user_id).where(TeamMember.team_id == team_id)
                )
            )
        await asyncio.gather(
            *(live.changed(user, "board", board) for user in members for board in board_ids)
        )
    except Exception as error:  # The work is already saved, whatever went wrong here.
        logger.warning("Live update not sent: %s", type(error).__name__)


Tell = Callable[..., None]


def teller(request: Request, background: BackgroundTasks) -> Tell:
    """Call after the commit, with the team and the boards that changed."""

    def tell(team_id: UUID, *board_ids: UUID) -> None:
        live: Live = request.app.state.live
        if live.platform is not None and board_ids:
            background.add_task(announce, live, request.app.state.sessions, team_id, board_ids)

    return tell


Teller = Annotated[Tell, Depends(teller)]
