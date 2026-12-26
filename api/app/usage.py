from datetime import UTC, date, datetime

from fastapi import HTTPException
from sqlalchemy import inspect, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import Usage, User


def today() -> date:
    return datetime.now(UTC).date()


def daily_limit(user: User, settings: Settings) -> int:
    return settings.pro_daily_limit if user.plan == "pro" else settings.free_daily_limit


async def used_today(session: AsyncSession, user: User) -> int:
    used = await session.scalar(
        select(Usage.used).where(Usage.user_id == user.id, Usage.day == today())
    )
    return used or 0


async def take(session: AsyncSession, user: User, settings: Settings) -> None:
    limit = daily_limit(user, settings)
    day = today()
    taken = None
    # The conflict clause cannot stop the first insert of the day, so a limit of 0 stops here.
    if limit > 0:
        taken = await session.scalar(
            insert(Usage)
            .values(user_id=user.id, day=day, used=1)
            .on_conflict_do_update(
                index_elements=[Usage.user_id, Usage.day],
                set_={"used": Usage.used + 1},
                where=Usage.used < limit,
            )
            .returning(Usage.used)
        )
        await session.commit()
    if taken is None:
        raise HTTPException(
            429, f"You have reached your daily limit of {limit}. Try again tomorrow."
        )
    inspect(user).info["usage_day"] = day


async def give_back(session: AsyncSession, user: User) -> None:
    # A rollback expires the user's attributes, but not its identity or this note from take().
    state = inspect(user)
    assert state.identity is not None
    day = state.info.get("usage_day", today())
    await session.execute(
        update(Usage)
        .where(Usage.user_id == state.identity[0], Usage.day == day, Usage.used > 0)
        .values(used=Usage.used - 1)
    )
    await session.commit()
