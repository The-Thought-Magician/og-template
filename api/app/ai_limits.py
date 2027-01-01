"""Each person's own daily AI limits, and what they have used today.

The request cap counts every AI request the person makes, in a team or outside one. The dollar
cap is the assistant's, and `app/assistant/budget.py` reads it.
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant import budget
from app.auth import CurrentUser
from app.config import AppSettings, Settings
from app.db import Session
from app.models import AiLimits, AiPersonRequests, User

router = APIRouter(prefix="/api/account/ai-limits")
BILLIONTHS = 1_000_000_000


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requests_a_day: int | None = Field(default=None, ge=0, le=100_000)
    dollars_a_day: Decimal | None = Field(
        default=None, ge=0, le=1000, max_digits=12, decimal_places=9
    )


class Status(BaseModel):
    requests_a_day: int | None
    dollars_a_day: Decimal | None
    requests_used_today: int
    dollars_used_today: Decimal
    dollars_allowed_today: Decimal
    # What an empty limit means: the plan's requests a day, and the assistant's start dollars.
    requests_default: int
    dollars_default: Decimal


async def requests_a_day(session: AsyncSession, user_id: UUID) -> int | None:
    """The person's own request cap, or None when they have set none."""
    return await session.scalar(select(AiLimits.requests_a_day).where(AiLimits.user_id == user_id))


async def used_today(session: AsyncSession, user_id: UUID, day: date) -> int:
    used = await session.scalar(
        select(AiPersonRequests.used).where(
            AiPersonRequests.user_id == user_id, AiPersonRequests.day == day
        )
    )
    return used or 0


async def _status(session: AsyncSession, settings: Settings, user: User) -> Status:
    stored = await session.get(AiLimits, user.id)
    now = datetime.now(UTC)
    spent = await budget.spent(session, settings, user.id, now)
    allowed = await budget.allowance(session, settings, user.id)
    return Status(
        requests_a_day=None if stored is None else stored.requests_a_day,
        dollars_a_day=None
        if stored is None or stored.dollars_a_day is None
        else Decimal(stored.dollars_a_day) / BILLIONTHS,
        requests_used_today=await used_today(session, user.id, now.date()),
        dollars_used_today=Decimal(spent) / BILLIONTHS,
        dollars_allowed_today=Decimal(allowed) / BILLIONTHS,
        requests_default=settings.pro_team_ai_requests
        if user.plan == "pro"
        else settings.free_team_ai_requests,
        dollars_default=Decimal(budget.default_allowance(settings)) / BILLIONTHS,
    )


@router.get("")
async def show(user: CurrentUser, session: Session, settings: AppSettings) -> Status:
    return await _status(session, settings, user)


@router.post("")
async def change(
    limits: Limits,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
) -> Status:
    """Sets the person's limits. Each one left out is set back to its default."""
    dollars = None if limits.dollars_a_day is None else int(limits.dollars_a_day * BILLIONTHS)
    upsert = insert(AiLimits).values(
        user_id=user.id, requests_a_day=limits.requests_a_day, dollars_a_day=dollars
    )
    await session.execute(
        upsert.on_conflict_do_update(
            index_elements=[AiLimits.user_id],
            set_={
                "requests_a_day": upsert.excluded.requests_a_day,
                "dollars_a_day": upsert.excluded.dollars_a_day,
            },
        )
    )
    await session.commit()
    return await _status(session, settings, user)
