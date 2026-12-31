"""Finds a meeting for a person: its owner, or a member of the team it is shared with.

An outsider and an unknown id get the same 404.
"""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Meeting, TeamMember

NOT_FOUND = "That meeting does not exist."
OWNER_ONLY = "Only the owner of this meeting can do that."


async def find(
    session: AsyncSession,
    meeting_id: UUID,
    user_id: UUID,
    *,
    owner: bool = False,
    lock: bool = False,
) -> Meeting:
    """The meeting. With `owner`, a member who is not its owner is refused with 403."""
    in_my_team = select(TeamMember.team_id).where(TeamMember.user_id == user_id)
    query = select(Meeting).where(
        Meeting.id == meeting_id,
        or_(Meeting.owner_id == user_id, Meeting.team_id.in_(in_my_team)),
    )
    if lock:
        query = query.with_for_update()
    meeting = await session.scalar(query.execution_options(populate_existing=True))
    if meeting is None:
        raise HTTPException(404, NOT_FOUND)
    if owner and meeting.owner_id != user_id:
        raise HTTPException(403, OWNER_ONLY)
    return meeting
