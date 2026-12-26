import asyncio
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import usage
from app.config import Settings
from app.models import Usage, User


class Clock(datetime):
    today = datetime(2030, 1, 1, 23, 59, tzinfo=UTC)

    @classmethod
    def now(cls, tz: object = None) -> datetime:
        return cls.today


async def make_user(app: FastAPI, plan: str = "free") -> User:
    async with app.state.sessions.begin() as session:
        user = User(email=f"{uuid4()}@example.com", password_hash="x", plan=plan)
        session.add(user)
    return user


async def rows(session: AsyncSession) -> dict[date, int]:
    found = await session.scalars(select(Usage).execution_options(populate_existing=True))
    return {row.day: row.used for row in found}


def test_limit_follows_the_plan(settings: Settings) -> None:
    assert usage.daily_limit(User(plan="free"), settings) == 5
    assert usage.daily_limit(User(plan="pro"), settings) == 100


async def test_take_counts_until_the_limit(app: FastAPI, settings: Settings) -> None:
    settings.free_daily_limit = 2
    user = await make_user(app)
    async with app.state.sessions() as session:
        assert await usage.used_today(session, user) == 0
        await usage.take(session, user, settings)
        await usage.take(session, user, settings)
        with pytest.raises(HTTPException) as refused:
            await usage.take(session, user, settings)
        assert await usage.used_today(session, user) == 2
    assert refused.value.status_code == 429
    assert refused.value.detail == "You have reached your daily limit of 2. Try again tomorrow."


async def test_limit_of_zero_takes_nothing(app: FastAPI, settings: Settings) -> None:
    settings.free_daily_limit = 0
    user = await make_user(app)
    async with app.state.sessions() as session:
        with pytest.raises(HTTPException):
            await usage.take(session, user, settings)
        assert await rows(session) == {}


async def test_concurrent_takes_stop_at_the_limit(app: FastAPI, settings: Settings) -> None:
    user = await make_user(app)

    async def attempt() -> int:
        async with app.state.sessions() as session:
            try:
                await usage.take(session, user, settings)
            except HTTPException as error:
                return error.status_code
            return 200

    results = await asyncio.gather(*(attempt() for _ in range(20)))

    assert sorted(results) == [200] * 5 + [429] * 15
    async with app.state.sessions() as session:
        assert await usage.used_today(session, user) == 5


async def test_give_back_never_goes_below_zero(app: FastAPI, settings: Settings) -> None:
    user = await make_user(app)
    async with app.state.sessions() as session:
        await usage.give_back(session, user)
        assert await rows(session) == {}
        await usage.take(session, user, settings)
        await usage.give_back(session, user)
        await usage.give_back(session, user)
        assert await usage.used_today(session, user) == 0


async def test_give_back_after_midnight_returns_the_unit_to_its_day(
    app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(usage, "datetime", Clock)
    user = await make_user(app)
    async with app.state.sessions() as session:
        await usage.take(session, user, settings)
        monkeypatch.setattr(Clock, "today", datetime(2030, 1, 2, 0, 1, tzinfo=UTC))
        await usage.give_back(session, user)
        assert await rows(session) == {date(2030, 1, 1): 0}


async def test_give_back_works_after_a_rollback(app: FastAPI, settings: Settings) -> None:
    created = await make_user(app)
    async with app.state.sessions() as session:
        user = await session.get_one(User, created.id)
        await usage.take(session, user, settings)
        await session.get_one(User, created.id)
        await usage.used_today(session, user)
        await session.rollback()
        await usage.give_back(session, user)
        assert set((await rows(session)).values()) == {0}
