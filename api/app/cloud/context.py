"""What one request works with."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.config import Settings

# Wakes the background loop when a schedule or a move task changes.
WORK_CHANNEL = "cloud_work"


async def wake_worker(session: AsyncSession) -> None:
    """Delivered when the transaction commits."""
    await session.execute(select(func.pg_notify(WORK_CHANNEL, "")))


@dataclass(frozen=True)
class Context:
    session: AsyncSession
    settings: Settings
    caller: Caller
    # The server's address as the caller wrote it, so queue URLs lead back the same way.
    base_url: str
    now: datetime
