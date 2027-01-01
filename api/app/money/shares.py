"""Shared costs: an entry split between people so that the parts always add up to its amount.

Equal and parts shares are worked out here; the left-over smallest units go to the first people
in the order they are listed. An exact split must add up to the amount it is sent with.
"""

from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MoneyShare, TeamMember
from app.money.amounts import MAX_MINOR
from app.teams import NO_PERSON

MAX_PEOPLE = 50
TWICE = "Each person is listed once in a split."
NO_VALUE = "Give each person an amount in an exact split, or a number of parts in a parts split."
ONE_PART = "Each person needs at least one part."
MISMATCH = "The shares must add up to the amount."
RESEND = "Send the split again when the amount changes."
NOT_SPENDING = "Only a spending can be split."
NO_PAYER = "Say who paid."


class SharePerson(BaseModel):
    user: UUID
    # An amount in smallest units for an exact split, a number of parts for a parts split.
    # Equal shares take no value.
    value: int | None = Field(default=None, ge=0, le=MAX_MINOR)


class Split(BaseModel):
    mode: Literal["equal", "exact", "parts"]
    people: list[SharePerson] = Field(min_length=1, max_length=MAX_PEOPLE)


class ShareOut(BaseModel):
    user_id: UUID | None
    amount: int


def amounts_of(amount: int, split: Split) -> list[tuple[UUID, int]]:
    """Each person's part of `amount`, in the order listed. Call with people checked as members."""
    users = [person.user for person in split.people]
    if len(set(users)) != len(users):
        raise HTTPException(422, TWICE)
    if split.mode == "exact":
        values: list[int] = []
        for person in split.people:
            if person.value is None:
                raise HTTPException(422, NO_VALUE)
            values.append(person.value)
        if sum(values) != amount:
            raise HTTPException(422, MISMATCH)
        return list(zip(users, values, strict=True))
    if split.mode == "parts":
        weights: list[int] = []
        for person in split.people:
            if person.value is None or person.value < 1:
                raise HTTPException(422, ONE_PART)
            weights.append(person.value)
    else:
        weights = [1] * len(users)
    total = sum(weights)
    parts = [amount * weight // total for weight in weights]
    # Each rounding down loses less than one unit, so fewer units are left than there are people.
    for index in range(amount - sum(parts)):
        parts[index] += 1
    return list(zip(users, parts, strict=True))


async def check_people(session: AsyncSession, team_id: UUID, users: list[UUID]) -> None:
    """Every person must be in the team now. A person who left keeps the lines they had."""
    found = await session.scalars(
        select(TeamMember.user_id).where(
            TeamMember.team_id == team_id, TeamMember.user_id.in_(users)
        )
    )
    if len(set(found)) != len(set(users)):
        raise HTTPException(422, NO_PERSON)


def add_shares(session: AsyncSession, entry_id: UUID, shares: list[tuple[UUID, int]]) -> None:
    """Adds the shares of an entry that has none yet. The entry must be in the database."""
    for position, (user, amount) in enumerate(shares):
        session.add(MoneyShare(entry_id=entry_id, position=position, user_id=user, amount=amount))


async def save_shares(
    session: AsyncSession, entry_id: UUID, shares: list[tuple[UUID, int]]
) -> None:
    """Replaces the shares of an entry. An empty list takes the split away."""
    await session.execute(delete(MoneyShare).where(MoneyShare.entry_id == entry_id))
    add_shares(session, entry_id, shares)


def check_split(kind: str, paid_by: UUID | None, split: bool) -> None:
    """A split is a spending, and it names who paid: the others owe that person their parts."""
    if not split:
        return
    if kind != "spending":
        raise HTTPException(422, NOT_SPENDING)
    if paid_by is None:
        raise HTTPException(422, NO_PAYER)


async def has_shares(session: AsyncSession, entry_id: UUID) -> bool:
    return bool(await session.scalar(select(exists().where(MoneyShare.entry_id == entry_id))))


async def shares_of(session: AsyncSession, entry_ids: list[UUID]) -> dict[UUID, list[ShareOut]]:
    """The shares of many entries, in one query, each entry's in its order."""
    shown: dict[UUID, list[ShareOut]] = {}
    if not entry_ids:
        return shown
    found = await session.execute(
        select(MoneyShare.entry_id, MoneyShare.user_id, MoneyShare.amount)
        .where(MoneyShare.entry_id.in_(entry_ids))
        .order_by(MoneyShare.entry_id, MoneyShare.position)
    )
    for entry_id, user_id, amount in found:
        shown.setdefault(entry_id, []).append(ShareOut(user_id=user_id, amount=amount))
    return shown
