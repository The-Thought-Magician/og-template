"""Repeating entries: a rule that makes an entry every week, month or year, from a day until a day.

The rules are made here; the days they fall on are worked out in `due`.
"""

from datetime import date, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.inputs import Description, Title
from app.jobs import Services, job
from app.models import MoneyLedger, MoneyRepeat
from app.money.amounts import MAX_MINOR
from app.money.categories import check_open
from app.money.due import make_due, today
from app.money.entries import MONTH, check_category, check_person, month_span
from app.money.shares import Split, amounts_of, check_people, check_split

router = APIRouter(prefix="/api")

REPEAT = "money-repeat"
ENDS_BEFORE_START = "The last day comes on or after the first."
# The daily job makes the entries of the last 31 days, today included, so a run that was missed
# is caught up. Each entry is made once, so a day made already is left alone.
MISSED_DAYS = 31


class RepeatIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    every: Literal["week", "month", "year"]
    from_day: date = Field(alias="from")
    until_day: date | None = Field(default=None, alias="until")
    kind: Literal["spending", "income"]
    amount: int = Field(gt=0, le=MAX_MINOR)
    category: UUID
    what: Title
    note: Description | None = None
    paid_by: UUID | None = None
    split: Split | None = None


class RepeatOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: UUID
    every: str
    from_day: date = Field(alias="from")
    until_day: date | None = Field(alias="until")
    kind: str
    amount: int
    category_id: UUID
    what: str
    note: str | None
    paid_by: UUID | None
    split: Split | None


@router.post("/ledgers/{ledger_id}/repeats", status_code=201)
async def add_repeat(
    ledger_id: UUID, body: RepeatIn, user: CurrentUser, session: Session
) -> RepeatOut:
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "member", lock=True)
    check_open(ledger)
    if body.until_day is not None and body.until_day < body.from_day:
        raise HTTPException(422, ENDS_BEFORE_START)
    await check_category(session, ledger, body.category, body.kind)
    check_split(body.kind, body.paid_by, body.split is not None)
    if body.paid_by is not None:
        await check_person(session, ledger.team_id, body.paid_by)
    if body.split is not None:
        amounts_of(body.amount, body.split)
        await check_people(session, ledger.team_id, [person.user for person in body.split.people])
    rule = MoneyRepeat(
        id=uuid4(),
        ledger_id=ledger.id,
        every=body.every,
        from_day=body.from_day,
        until_day=body.until_day,
        kind=body.kind,
        amount=body.amount,
        category_id=body.category,
        what=body.what,
        note=body.note,
        paid_by=body.paid_by,
        made_by=user.id,
        split=body.split.model_dump(mode="json") if body.split is not None else None,
    )
    session.add(rule)
    await session.commit()
    return out(rule)


def out(rule: MoneyRepeat) -> RepeatOut:
    return RepeatOut(
        id=rule.id,
        every=rule.every,
        **{"from": rule.from_day, "until": rule.until_day},
        kind=rule.kind,
        amount=rule.amount,
        category_id=rule.category_id,
        what=rule.what,
        note=rule.note,
        paid_by=rule.paid_by,
        split=Split.model_validate(rule.split) if rule.split is not None else None,
    )


@router.get("/ledgers/{ledger_id}/repeats")
async def list_repeats(ledger_id: UUID, user: CurrentUser, session: Session) -> list[RepeatOut]:
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "viewer")
    rules = await session.scalars(
        select(MoneyRepeat)
        .where(MoneyRepeat.ledger_id == ledger.id)
        .order_by(MoneyRepeat.created_at, MoneyRepeat.id)
    )
    return [out(rule) for rule in rules]


class Opened(BaseModel):
    # The entries made now for the days of the month that have come.
    made: int


@router.post("/ledgers/{ledger_id}/months/{month}/open")
async def open_month(
    ledger_id: UUID,
    month: Annotated[str, Path(pattern=MONTH)],
    user: CurrentUser,
    session: Session,
) -> Opened:
    """Makes the entries of the rules for the days of the month that have come. Once per day."""
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "member")
    first, last = month_span(month)
    return Opened(made=await make_due(session, ledger.id, first, min(last, today())))


@router.delete("/repeats/{repeat_id}", status_code=204)
async def remove_repeat(repeat_id: UUID, user: CurrentUser, session: Session) -> None:
    """The entries already made stay; no new ones are made."""
    rule, ledger, _ = await find(session, MoneyRepeat, repeat_id, user.id, "member", lock=True)
    check_open(ledger)
    await session.delete(rule)
    await session.commit()


@job(REPEAT)
async def make_repeats(services: Services, data: dict[str, object]) -> None:
    """Makes the entries of every rule for the last 31 days, today included, not made yet."""
    if not services.settings.money_enabled:
        return
    now = today()
    first = now - timedelta(days=MISSED_DAYS - 1)
    async with services.sessions() as session:
        ledgers = list(
            await session.scalars(
                select(MoneyRepeat.ledger_id)
                .where(
                    MoneyRepeat.from_day <= now,
                    or_(MoneyRepeat.until_day.is_(None), MoneyRepeat.until_day >= first),
                )
                .distinct()
            )
        )
    for ledger_id in ledgers:
        async with services.sessions() as session:
            await make_due(session, ledger_id, first, now)
