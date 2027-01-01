"""Who owes whom: the balances of shared costs and settlements, and the fewest payments that
settle them.

A person who is no longer in the team is shown as "Someone who left", with all their lines
together. The fewest payments are found exactly for up to 12 people with a balance, by splitting
them into groups that each add up to nothing; a larger group is settled greedily.
"""

from collections import defaultdict
from collections.abc import Hashable
from datetime import date
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.models import MoneyEntry, MoneyLedger, MoneySettlement, MoneyShare, TeamMember, User
from app.money.amounts import MAX_MINOR
from app.money.categories import check_open
from app.teams import NO_PERSON, NOT_ALLOWED

router = APIRouter(prefix="/api")

EXACT_UP_TO = 12
LEFT = "Someone who left"
TEAM_MEMBER = "Team member"
SAME_PERSON = "Pick two different people."


class SettleIn(BaseModel):
    from_user: UUID
    to_user: UUID
    amount: int = Field(gt=0, le=MAX_MINOR)
    day: date


class Settlement(BaseModel):
    id: UUID
    # None when the account is gone.
    from_user: UUID | None
    from_name: str
    to_user: UUID | None
    to_name: str
    amount: int
    day: date
    made_by: UUID | None


class Person(BaseModel):
    # None is the people who left the team.
    user_id: UUID | None
    name: str
    # Above zero: the person is owed this much. Below zero: the person owes it.
    net: int


class Payment(BaseModel):
    from_user: UUID | None
    from_name: str
    to_user: UUID | None
    to_name: str
    amount: int


class Balances(BaseModel):
    people: list[Person]
    payments: list[Payment]


def settle_group[K: Hashable](people: list[tuple[K, int]]) -> list[tuple[K, K, int]]:
    """Payments that settle people whose balances add up to nothing: at most one less than
    there are people. Largest first, so the payments are the same each time."""
    owing = sorted(
        ((-net, key) for key, net in people if net < 0), key=lambda x: (-x[0], str(x[1]))
    )
    owed = sorted(((net, key) for key, net in people if net > 0), key=lambda x: (-x[0], str(x[1])))
    debts = [amount for amount, _ in owing]
    credits = [amount for amount, _ in owed]
    payments: list[tuple[K, K, int]] = []
    i = j = 0
    while i < len(owing) and j < len(owed):
        amount = min(debts[i], credits[j])
        payments.append((owing[i][1], owed[j][1], amount))
        debts[i] -= amount
        credits[j] -= amount
        if debts[i] == 0:
            i += 1
        if credits[j] == 0:
            j += 1
    return payments


def payments_for[K: Hashable](nets: dict[K, int]) -> list[tuple[K, K, int]]:
    """The fewest payments that settle the balances. The balances must add up to nothing."""
    people = [(key, net) for key, net in nets.items() if net]
    if len(people) > EXACT_UP_TO:
        return settle_group(people)
    count = len(people)
    full = (1 << count) - 1
    sums = [0] * (full + 1)
    best = [0] * (full + 1)
    pick = [0] * (full + 1)
    for mask in range(1, full + 1):
        low = mask & -mask
        sums[mask] = sums[mask ^ low] + people[low.bit_length() - 1][1]
        top, chosen = -1, 0
        rest = mask
        while rest:
            bit = rest & -rest
            if best[mask ^ bit] > top:
                top, chosen = best[mask ^ bit], bit.bit_length() - 1
            rest ^= bit
        best[mask] = top + (1 if sums[mask] == 0 else 0)
        pick[mask] = chosen
    # The groups: the masks that add up to nothing along the way from all people to none.
    cuts: list[int] = []
    mask = full
    while mask:
        if sums[mask] == 0:
            cuts.append(mask)
        mask ^= 1 << pick[mask]
    cuts.append(0)
    payments: list[tuple[K, K, int]] = []
    for bigger, smaller in zip(cuts, cuts[1:], strict=False):
        group = [people[index] for index in range(count) if (bigger & ~smaller) >> index & 1]
        payments.extend(settle_group(group))
    return payments


async def members_of(session: AsyncSession, team_id: UUID) -> set[UUID]:
    return set(
        await session.scalars(select(TeamMember.user_id).where(TeamMember.team_id == team_id))
    )


async def names_of(session: AsyncSession, ids: set[UUID]) -> dict[UUID, str]:
    if not ids:
        return {}
    found = await session.execute(select(User.id, User.name).where(User.id.in_(ids)))
    return {user_id: name or TEAM_MEMBER for user_id, name in found}


def label(who: UUID | None, names: dict[UUID, str]) -> str:
    return LEFT if who is None else names.get(who, TEAM_MEMBER)


async def balances_of(session: AsyncSession, ledger_id: UUID, team_id: UUID) -> Balances:
    members = await members_of(session, team_id)

    def who(user_id: UUID | None) -> UUID | None:
        return user_id if user_id in members else None

    nets: dict[UUID | None, int] = defaultdict(int)
    shared = MoneyEntry.id.in_(select(MoneyShare.entry_id))
    paid = await session.execute(
        select(MoneyEntry.paid_by, func.sum(MoneyEntry.amount))
        .where(MoneyEntry.ledger_id == ledger_id, shared)
        .group_by(MoneyEntry.paid_by)
    )
    for payer, total in paid:
        nets[who(payer)] += int(total)
    owed = await session.execute(
        select(MoneyShare.user_id, func.sum(MoneyShare.amount))
        .join(MoneyEntry, MoneyEntry.id == MoneyShare.entry_id)
        .where(MoneyEntry.ledger_id == ledger_id)
        .group_by(MoneyShare.user_id)
    )
    for person, total in owed:
        nets[who(person)] -= int(total)
    for payer_id, receiver_id, total in await session.execute(
        select(MoneySettlement.from_user, MoneySettlement.to_user, func.sum(MoneySettlement.amount))
        .where(MoneySettlement.ledger_id == ledger_id)
        .group_by(MoneySettlement.from_user, MoneySettlement.to_user)
    ):
        nets[who(payer_id)] += int(total)
        nets[who(receiver_id)] -= int(total)
    names = await names_of(session, members)
    people = [
        Person(user_id=key, name=label(key, names), net=net)
        for key, net in sorted(nets.items(), key=lambda item: label(item[0], names))
        if net
    ]
    payments = [
        Payment(
            from_user=payer,
            from_name=label(payer, names),
            to_user=receiver,
            to_name=label(receiver, names),
            amount=amount,
        )
        for payer, receiver, amount in payments_for(dict(nets))
    ]
    return Balances(people=people, payments=payments)


@router.get("/ledgers/{ledger_id}/balances")
async def show_balances(ledger_id: UUID, user: CurrentUser, session: Session) -> Balances:
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "viewer")
    return await balances_of(session, ledger.id, ledger.team_id)


async def settlements_out(
    session: AsyncSession, team_id: UUID, found: list[MoneySettlement]
) -> list[Settlement]:
    """Settlements with the names of their people. Someone who is no longer in the team is shown
    as "Someone who left"."""
    members = await members_of(session, team_id)
    names = await names_of(session, members)

    def shown(user_id: UUID | None) -> UUID | None:
        return user_id if user_id in members else None

    return [
        Settlement(
            id=row.id,
            from_user=row.from_user,
            from_name=label(shown(row.from_user), names),
            to_user=row.to_user,
            to_name=label(shown(row.to_user), names),
            amount=row.amount,
            day=row.day,
            made_by=row.made_by,
        )
        for row in found
    ]


@router.get("/ledgers/{ledger_id}/settlements")
async def list_settlements(
    ledger_id: UUID, user: CurrentUser, session: Session
) -> list[Settlement]:
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "viewer")
    found = await session.scalars(
        select(MoneySettlement)
        .where(MoneySettlement.ledger_id == ledger.id)
        .order_by(MoneySettlement.day.desc(), MoneySettlement.created_at.desc(), MoneySettlement.id)
    )
    return await settlements_out(session, ledger.team_id, list(found))


@router.post("/ledgers/{ledger_id}/settle", status_code=201)
async def settle(
    ledger_id: UUID, body: SettleIn, user: CurrentUser, session: Session
) -> Settlement:
    """A payment between two people. It is not spending, and it is not an entry."""
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "member", lock=True)
    check_open(ledger)
    if body.from_user == body.to_user:
        raise HTTPException(422, SAME_PERSON)
    members = await members_of(session, ledger.team_id)
    if body.from_user not in members or body.to_user not in members:
        raise HTTPException(422, NO_PERSON)
    made = MoneySettlement(
        id=uuid4(),
        ledger_id=ledger.id,
        from_user=body.from_user,
        to_user=body.to_user,
        amount=body.amount,
        day=body.day,
        made_by=user.id,
    )
    session.add(made)
    shown = (await settlements_out(session, ledger.team_id, [made]))[0]
    await session.commit()
    return shown


@router.delete("/settlements/{settlement_id}", status_code=204)
async def remove_settlement(settlement_id: UUID, user: CurrentUser, session: Session) -> None:
    """Removes a payment recorded by mistake. Its maker or an owner may."""
    made, ledger, role = await find(
        session, MoneySettlement, settlement_id, user.id, "member", lock=True
    )
    check_open(ledger)
    if made.made_by != user.id and role != "owner":
        raise HTTPException(403, NOT_ALLOWED)
    await session.delete(made)
    await session.commit()
