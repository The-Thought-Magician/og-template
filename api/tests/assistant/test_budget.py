import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi import FastAPI
from sqlalchemy import update

from app.assistant import budget
from app.config import Settings
from app.models import AiLimits

HAIKU = "claude-haiku-5-5"


def test_prices_follow_the_official_table() -> None:
    # Billionths of a dollar per token: $0.10, $0.125, $0.01 and $0.50 per million.
    assert budget.cost(HAIKU, 1000, 0, 0, 10) == 1000 * 100 + 10 * 500
    assert budget.cost(HAIKU, 1, 2, 3, 4) == 100 + 2 * 125 + 3 * 10 + 4 * 500


def test_a_long_prompt_costs_the_higher_price_cache_tokens_included() -> None:
    assert budget.cost(HAIKU, 100_000, 0, 0, 1) == 100_000 * 100 + 500
    assert budget.cost(HAIKU, 50_000, 25_000, 25_001, 1) == (
        50_000 * 500 + 25_000 * 625 + 25_001 * 50 + 2500
    )


def test_worst_case_adds_a_margin_and_counts_input_as_a_cache_write() -> None:
    assert budget.worst(HAIKU, 1000, 8000) == 1500 * 125 + 8000 * 500
    assert budget.worst(HAIKU, 99_000, 10) == (99_000 + 4950) * 625 + 10 * 2500


def test_a_model_without_a_price_is_refused() -> None:
    with pytest.raises(budget.Refused):
        budget.worst("claude-unknown", 1, 1)


def test_the_day_is_the_owners(settings: Settings) -> None:
    late = datetime(2026, 5, 1, 19, 0, tzinfo=UTC)
    assert budget.today(settings, late) == date(2026, 5, 2)


async def test_calls_at_once_never_pass_the_limit(
    app: FastAPI, owner: UUID, settings: Settings
) -> None:
    now = datetime.now(UTC)

    async def one() -> bool:
        try:
            await budget.reserve(app.state.sessions, settings, owner, 300, now, 1000)
        except budget.Spent:
            return False
        return True

    taken = await asyncio.gather(*(one() for _ in range(10)))
    assert taken.count(True) == 3
    async with app.state.sessions() as session:
        assert await budget.spent(session, settings, owner, now) == 900


async def test_one_call_dearer_than_the_limit_is_refused(
    app: FastAPI, owner: UUID, settings: Settings
) -> None:
    with pytest.raises(budget.Spent):
        await budget.reserve(app.state.sessions, settings, owner, 1, datetime.now(UTC), 0)


async def test_settling_replaces_the_reservation_on_the_day_it_was_made(
    app: FastAPI, owner: UUID, settings: Settings
) -> None:
    made = datetime(2026, 5, 1, 12, tzinfo=UTC)
    held = await budget.reserve(app.state.sessions, settings, owner, 5000, made, 10_000)
    await budget.settle(app.state.sessions, owner, held, 1200)
    async with app.state.sessions() as session:
        assert await budget.spent(session, settings, owner, made) == 1200
        assert await budget.spent(session, settings, owner, datetime(2026, 5, 3, tzinfo=UTC)) == 0


async def test_the_allowance_is_the_start_value_until_the_person_sets_one(
    app: FastAPI, owner: UUID, settings: Settings
) -> None:
    settings.assistant_daily_limit_usd = Decimal("0.25")
    async with app.state.sessions() as session:
        assert await budget.allowance(session, settings, owner) == 250_000_000


async def test_the_allowance_is_the_persons_own_number(
    app: FastAPI, owner: UUID, settings: Settings
) -> None:
    async with app.state.sessions.begin() as session:
        session.add(AiLimits(user_id=owner, dollars_a_day=0))
    async with app.state.sessions() as session:
        assert await budget.allowance(session, settings, owner) == 0


async def test_the_allowance_never_goes_above_the_maximum(
    app: FastAPI, owner: UUID, settings: Settings
) -> None:
    settings.assistant_max_limit_usd = Decimal("0.5")
    async with app.state.sessions.begin() as session:
        session.add(AiLimits(user_id=owner, dollars_a_day=2_000_000_000))
    async with app.state.sessions() as session:
        assert await budget.allowance(session, settings, owner) == 500_000_000
    settings.assistant_daily_limit_usd = Decimal("0.1")
    async with app.state.sessions() as session:
        assert await budget.allowance(session, settings, owner) == 500_000_000
    async with app.state.sessions.begin() as session:
        await session.execute(update(AiLimits).values(dollars_a_day=None))
    async with app.state.sessions() as session:
        assert await budget.allowance(session, settings, owner) == 100_000_000
