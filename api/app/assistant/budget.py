"""The daily spending limit. Money is an integer in billionths of a US dollar.

Before a model call its worst cost is added to the day, and the real cost replaces it afterwards.
A call whose cost is unknown, such as a dropped stream, keeps its worst cost.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import AiLimits, AssistantSpend

Sessions = async_sessionmaker[AsyncSession]
BILLIONTHS = 1_000_000_000


@dataclass(frozen=True)
class Price:
    """Per token, which is the price per million tokens times 1000. Writes last five minutes."""

    input: int
    cache_write: int
    cache_read: int
    output: int


# https://platform.claude.com/docs/en/about-claude/pricing, read on 26 December 2026.
# Claude Haiku 5.5 charges more for the whole request when its prompt is over 100,000 tokens.
PRICES = {
    "claude-haiku-5-5": (Price(100, 125, 10, 500), Price(500, 625, 50, 2500)),
}
LONG_PROMPT = 100_000


DOLLARS_USED_UP = (
    "The assistant's dollar limit for today is used up. You can change it on the account page."
)


class Spent(Exception):
    """Today's dollar limit does not allow this call. Its text is the sentence the person reads."""

    def __init__(self) -> None:
        super().__init__(DOLLARS_USED_UP)


class Refused(Exception):
    """A model whose price is not known is never called."""


@dataclass(frozen=True)
class Held:
    day: date
    amount: int


def _price(model: str, prompt: int) -> Price:
    if model not in PRICES:
        raise Refused(f"No price is known for the model {model}.")
    short, long = PRICES[model]
    return long if prompt > LONG_PROMPT else short


def cost(model: str, plain: int, written: int, read: int, output: int) -> int:
    price = _price(model, plain + written + read)
    return (
        plain * price.input
        + written * price.cache_write
        + read * price.cache_read
        + output * price.output
    )


def worst(model: str, counted: int, max_tokens: int) -> int:
    # The token count is an estimate, so a margin is added before choosing the price.
    prompt = counted + max(counted // 20, 500)
    price = _price(model, prompt)
    return prompt * price.cache_write + max_tokens * price.output


def today(settings: Settings, now: datetime) -> date:
    return now.astimezone(ZoneInfo(settings.assistant_timezone)).date()


def _billionths(dollars: Decimal) -> int:
    return int(dollars * BILLIONTHS)


def capped(settings: Settings, value: int) -> int:
    """A daily amount in billionths, never above ASSISTANT_MAX_LIMIT_USD when that is set."""
    if settings.assistant_max_limit_usd is not None:
        return min(value, _billionths(settings.assistant_max_limit_usd))
    return value


def default_allowance(settings: Settings) -> int:
    """The start value of every person's daily dollars, in billionths, before they set their own."""
    return capped(settings, _billionths(settings.assistant_daily_limit_usd))


async def allowance(session: AsyncSession, settings: Settings, user_id: UUID) -> int:
    """Most the person may spend today, in billionths. Their own number, or the start value when
    they have set none; never above ASSISTANT_MAX_LIMIT_USD when that is set."""
    own = await session.scalar(select(AiLimits.dollars_a_day).where(AiLimits.user_id == user_id))
    if own is None:
        return default_allowance(settings)
    return capped(settings, own)


async def reserve(
    sessions: Sessions, settings: Settings, user_id: UUID, amount: int, now: datetime, cap: int
) -> Held:
    day = today(settings, now)
    # One statement, so that calls at the same time are checked one after another.
    statement = (
        insert(AssistantSpend)
        .values(user_id=user_id, day=day, spent=amount)
        .on_conflict_do_update(
            index_elements=["user_id", "day"],
            set_={"spent": AssistantSpend.spent + amount},
            where=AssistantSpend.spent + amount <= cap,
        )
        .returning(AssistantSpend.spent)
    )
    async with sessions.begin() as session:
        if amount > cap or await session.scalar(statement) is None:
            raise Spent
    return Held(day, amount)


async def settle(sessions: Sessions, user_id: UUID, held: Held, actual: int) -> None:
    async with sessions.begin() as session:
        await session.execute(
            update(AssistantSpend)
            .where(AssistantSpend.user_id == user_id, AssistantSpend.day == held.day)
            .values(spent=AssistantSpend.spent + actual - held.amount)
        )


async def spent(session: AsyncSession, settings: Settings, user_id: UUID, now: datetime) -> int:
    found = await session.scalar(
        select(AssistantSpend.spent).where(
            AssistantSpend.user_id == user_id, AssistantSpend.day == today(settings, now)
        )
    )
    return found or 0
