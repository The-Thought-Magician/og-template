"""Duplicates: a FIFO topic or queue drops a message whose dedup id it saw inside the window.

The record is kept apart from the message, because a message that was settled leaves no row
behind. `owner` names the topic or the feed the id was sent to, so two of them never share one.
One statement decides it, so two senders at once cannot both take the same id.
"""

from datetime import datetime

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CloudDuplicate


async def seen(
    session: AsyncSession,
    cloud: str,
    owner: str,
    dedup_id: str,
    until: datetime,
    now: datetime,
) -> bool:
    """True when this id was seen for this owner and its window is still open. Otherwise the id
    is recorded until `until`, and False is returned."""
    statement = (
        insert(CloudDuplicate)
        .values(cloud=cloud, owner=owner, dedup_id=dedup_id, until=until)
        .on_conflict_do_update(
            index_elements=["cloud", "owner", "dedup_id"],
            set_={"until": until},
            where=CloudDuplicate.until <= now,
        )
        .returning(CloudDuplicate.until)
    )
    renewed = (await session.execute(statement)).scalar_one_or_none()
    return renewed is None


async def expire(session: AsyncSession, now: datetime) -> None:
    """Removes the records whose window is over. Run by the background loop."""
    await session.execute(delete(CloudDuplicate).where(CloudDuplicate.until <= now))
