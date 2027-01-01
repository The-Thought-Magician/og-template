"""When a repeating entry falls due, and making the entries that have fallen due.

A rule makes its entry on the day itself, by a job on the daily timetable, and also when its month
is opened, for the days of that month that have come. Each made (rule, day) is kept in
`MoneyRepeatMade`, so a job that runs twice makes nothing new, and an entry that was deleted or
moved is not made again. A month falls back to its last day for a day it does not
have (the 31st of February is the 28th or 29th). A rule past the ledger's limit makes nothing more
until there is room.
"""

from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MoneyEntry, MoneyLedger, MoneyRepeat, MoneyRepeatMade
from app.money.limits import MAX_ENTRIES
from app.money.shares import Split, add_shares, amounts_of


def today() -> date:
    return datetime.now(UTC).date()


def occurrence(every: str, start: date, n: int) -> date:
    """The n-th day of a rule, counted from 0 at its first day."""
    if every == "week":
        return start + timedelta(days=7 * n)
    if every == "month":
        index = start.month - 1 + n
        year, month = start.year + index // 12, index % 12 + 1
    else:
        year, month = start.year + n, start.month
    return date(year, month, min(start.day, monthrange(year, month)[1]))


def occurrences(every: str, start: date, until: date | None, first: date, last: date) -> list[date]:
    """The days of a rule from `first` to `last`, both included, that it falls on."""
    end = last if until is None else min(last, until)
    found: list[date] = []
    n = 0
    while (day := occurrence(every, start, n)) <= end:
        if day >= first:
            found.append(day)
        n += 1
    return found


async def make_due(session: AsyncSession, ledger_id: UUID, first: date, last: date) -> int:
    """Makes the entries of the ledger's rules that fall from `first` to `last` and are not made
    yet. Commits what it makes. The ledger is locked only when something is due."""
    if last < first:
        return 0
    archived = await session.scalar(
        select(MoneyLedger.archived_at).where(MoneyLedger.id == ledger_id)
    )
    if archived is not None:
        return 0
    rules = list(
        await session.scalars(
            select(MoneyRepeat).where(
                MoneyRepeat.ledger_id == ledger_id,
                MoneyRepeat.from_day <= last,
                or_(MoneyRepeat.until_day.is_(None), MoneyRepeat.until_day >= first),
            )
        )
    )
    due = [
        (rule, day)
        for rule in rules
        for day in occurrences(rule.every, rule.from_day, rule.until_day, first, last)
    ]
    if not due:
        return 0
    await session.execute(
        select(MoneyLedger.id).where(MoneyLedger.id == ledger_id).with_for_update()
    )
    made = set(
        await session.execute(
            select(MoneyRepeatMade.repeat_id, MoneyRepeatMade.day).where(
                MoneyRepeatMade.repeat_id.in_([rule.id for rule in rules])
            )
        )
    )
    held = await session.scalar(
        select(func.count()).select_from(MoneyEntry).where(MoneyEntry.ledger_id == ledger_id)
    )
    room = MAX_ENTRIES - (held or 0)
    new: list[tuple[MoneyEntry, list[tuple[UUID, int]]]] = []
    for rule, day in due:
        if (rule.id, day) in made:
            continue
        if len(new) >= room:
            break
        shares = amounts_of(rule.amount, Split.model_validate(rule.split)) if rule.split else []
        entry = MoneyEntry(
            id=uuid4(),
            ledger_id=ledger_id,
            kind=rule.kind,
            amount=rule.amount,
            day=day,
            category_id=rule.category_id,
            what=rule.what,
            note=rule.note,
            paid_by=rule.paid_by,
            made_by=rule.made_by,
            source="repeat",
            repeat_id=rule.id,
        )
        session.add(entry)
        session.add(MoneyRepeatMade(repeat_id=rule.id, day=day))
        new.append((entry, shares))
    if not new:
        return 0
    await session.flush()
    for entry, shares in new:
        add_shares(session, entry.id, shares)
    await session.commit()
    return len(new)
