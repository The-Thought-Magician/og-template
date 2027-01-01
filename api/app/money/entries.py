"""Entries: one amount in or out on a day, in a category of the ledger.

Everything that counts money goes through `Filter`: the list, the totals, the summary and the
export count over the same rows. Changing or deleting an approved or paid entry is for owners.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.files import ATTACHED, DOWNLOAD_LIFETIME, Download, ask, own_file, storage_of
from app.inputs import Description, Title
from app.models import File, MoneyCategory, MoneyEntry, MoneyLedger, TeamMember, User
from app.money.amounts import MAX_MINOR
from app.money.categories import OTHER_KIND, check_open
from app.money.limits import MAX_ENTRIES
from app.money.shares import (
    RESEND,
    ShareOut,
    Split,
    amounts_of,
    check_people,
    check_split,
    has_shares,
    save_shares,
    shares_of,
)
from app.teams import NO_PERSON, NOT_ALLOWED

router = APIRouter(prefix="/api")

FULL = "A ledger holds {limit} entries. Export or remove some first."
NOT_FILE = "That file does not exist."
NOT_EMPTY = "That cannot be empty."
MONTH = r"^[0-9]{4}-(0[1-9]|1[0-2])$"
LOCKED = frozenset({"approved", "paid"})
# A split is shared already in these states, so it cannot be added or changed.
CLAIMED = frozenset({"waiting", "approved", "paid"})
PAID_FIXED = ("kind", "amount", "day", "paid_by")
PAID_FIXED_MESSAGE = "A paid back entry's kind, amount, day and payer cannot change."
PAYER_OPEN = "The payer of a claim cannot change while it is open."
SPLIT_CLAIMED = "A waiting, approved or paid back entry cannot be split: it would be paid twice."
PAGE = 50
PAGE_MAX = 200
NOT_NULL = ("kind", "amount", "day", "category", "what")
SORT = (MoneyEntry.day.desc(), MoneyEntry.created_at.desc(), MoneyEntry.id)


class EntryIn(BaseModel):
    kind: Literal["spending", "income"]
    amount: int = Field(gt=0, le=MAX_MINOR)
    day: date
    category: UUID
    what: Title
    note: Description | None = None
    paid_by: UUID | None = None
    receipt: UUID | None = None
    split: Split | None = None


class EntryChange(BaseModel):
    kind: Literal["spending", "income"] | None = None
    amount: int | None = Field(default=None, gt=0, le=MAX_MINOR)
    day: date | None = None
    category: UUID | None = None
    what: Title | None = None
    note: Description | None = None
    paid_by: UUID | None = None
    receipt: UUID | None = None
    split: Split | None = None


class EntryOut(BaseModel):
    id: UUID
    kind: str
    amount: int
    day: date
    category_id: UUID
    what: str
    note: str | None
    paid_by: UUID | None
    made_by: UUID | None
    receipt_id: UUID | None
    source: str
    state: str
    claimed_by: UUID | None
    claim_reason: str | None
    # Who owes what of this entry. Empty when it is not split.
    shares: list[ShareOut]


class Totals(BaseModel):
    income: int
    spending: int


class EntryPage(BaseModel):
    entries: list[EntryOut]
    # Counted over the whole filter, not the page.
    count: int
    totals: Totals


def out(entry: MoneyEntry, shares: list[ShareOut]) -> EntryOut:
    return EntryOut(
        id=entry.id,
        kind=entry.kind,
        amount=entry.amount,
        day=entry.day,
        category_id=entry.category_id,
        what=entry.what,
        note=entry.note,
        paid_by=entry.paid_by,
        made_by=entry.made_by,
        receipt_id=entry.receipt_file_id,
        source=entry.source,
        state=entry.state,
        claimed_by=entry.claimed_by,
        claim_reason=entry.claim_reason,
        shares=shares,
    )


def escaped(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def month_span(month: str) -> tuple[date, date]:
    """The first and the last day of a month written as YYYY-MM."""
    first = date.fromisoformat(f"{month}-01")
    following = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return first, following - timedelta(days=1)


class Filter:
    """Which entries a list, a total, a summary or an export counts."""

    def __init__(
        self,
        *,
        start: date | None = None,
        end: date | None = None,
        category: UUID | None = None,
        person: UUID | None = None,
        text: str | None = None,
        kind: str | None = None,
        state: str | None = None,
    ) -> None:
        self.start = start
        self.end = end
        self.category = category
        self.person = person
        self.text = text
        self.kind = kind
        self.state = state

    def where(self, ledger_id: UUID) -> ColumnElement[bool]:
        conditions: list[ColumnElement[bool]] = [MoneyEntry.ledger_id == ledger_id]
        if self.start is not None:
            conditions.append(MoneyEntry.day >= self.start)
        if self.end is not None:
            conditions.append(MoneyEntry.day <= self.end)
        if self.category is not None:
            conditions.append(MoneyEntry.category_id == self.category)
        if self.person is not None:
            conditions.append(MoneyEntry.paid_by == self.person)
        if self.text:
            conditions.append(MoneyEntry.what.ilike(f"%{escaped(self.text)}%", escape="\\"))
        if self.kind is not None:
            conditions.append(MoneyEntry.kind == self.kind)
        if self.state is not None:
            conditions.append(MoneyEntry.state == self.state)
        return and_(*conditions)


async def check_category(
    session: AsyncSession, ledger: MoneyLedger, category_id: UUID, kind: str
) -> None:
    found = await session.scalar(
        select(MoneyCategory.id).where(
            MoneyCategory.id == category_id,
            MoneyCategory.ledger_id == ledger.id,
            MoneyCategory.kind == kind,
            MoneyCategory.archived_at.is_(None),
        )
    )
    if found is None:
        raise HTTPException(422, OTHER_KIND)


async def check_person(session: AsyncSession, team_id: UUID, person: UUID) -> None:
    found = await session.scalar(
        select(TeamMember.user_id).where(
            TeamMember.team_id == team_id, TeamMember.user_id == person
        )
    )
    if found is None:
        raise HTTPException(422, NO_PERSON)


async def check_receipt(session: AsyncSession, user: User, receipt: UUID) -> None:
    try:
        await own_file(session, user, receipt, "ready")
    except HTTPException:
        raise HTTPException(422, NOT_FILE) from None


async def check_room(session: AsyncSession, ledger_id: UUID) -> None:
    """Call with the ledger locked."""
    held = await session.scalar(
        select(func.count()).select_from(MoneyEntry).where(MoneyEntry.ledger_id == ledger_id)
    )
    if (held or 0) >= MAX_ENTRIES:
        raise HTTPException(409, FULL.format(limit=MAX_ENTRIES))


def may_change(entry: MoneyEntry, role: str) -> None:
    """Approved and paid entries are for owners. Call before any change or removal."""
    if entry.state in LOCKED and role != "owner":
        raise HTTPException(403, NOT_ALLOWED)


def check_locks(entry: MoneyEntry, changes: dict[str, Any]) -> None:
    """A paid back entry keeps its kind, amount, day and payer, and an open claim its payer. A
    value sent as it is, is no change."""

    def moved(name: str) -> bool:
        return name in changes and changes[name] != getattr(entry, name)

    if entry.state == "paid" and any(moved(name) for name in PAID_FIXED):
        raise HTTPException(409, PAID_FIXED_MESSAGE)
    if entry.state in ("waiting", "approved") and moved("paid_by"):
        raise HTTPException(409, PAYER_OPEN)
    if "split" in changes and entry.state in CLAIMED:
        raise HTTPException(409, SPLIT_CLAIMED)


@router.post("/ledgers/{ledger_id}/entries", status_code=201)
async def add_entry(
    ledger_id: UUID, body: EntryIn, user: CurrentUser, session: Session
) -> EntryOut:
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "member", lock=True)
    check_open(ledger)
    await check_room(session, ledger.id)
    await check_category(session, ledger, body.category, body.kind)
    if body.paid_by is not None:
        await check_person(session, ledger.team_id, body.paid_by)
    check_split(body.kind, body.paid_by, body.split is not None)
    if body.receipt is not None:
        await check_receipt(session, user, body.receipt)
    shares = amounts_of(body.amount, body.split) if body.split is not None else []
    await check_people(session, ledger.team_id, [user_id for user_id, _ in shares])
    entry = MoneyEntry(
        id=uuid4(),
        ledger_id=ledger.id,
        kind=body.kind,
        amount=body.amount,
        day=body.day,
        category_id=body.category,
        what=body.what,
        note=body.note,
        paid_by=body.paid_by,
        made_by=user.id,
        receipt_file_id=body.receipt,
        source="hand",
    )
    session.add(entry)
    await session.flush()
    await save_shares(session, entry.id, shares)
    await session.commit()
    return out(entry, [ShareOut(user_id=who, amount=part) for who, part in shares])


@router.get("/ledgers/{ledger_id}/entries")
async def list_entries(
    ledger_id: UUID,
    user: CurrentUser,
    session: Session,
    month: str | None = Query(default=None, pattern=MONTH),
    category: UUID | None = None,
    person: UUID | None = None,
    text: str | None = Query(default=None, max_length=200),
    kind: Literal["spending", "income"] | None = None,
    state: Literal["ok", "waiting", "approved", "refused", "paid"] | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=PAGE, ge=1, le=PAGE_MAX),
) -> EntryPage:
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "viewer")
    start, end = month_span(month) if month else (None, None)
    where = Filter(
        start=start, end=end, category=category, person=person, text=text, kind=kind, state=state
    ).where(ledger.id)
    count = await session.scalar(select(func.count()).select_from(MoneyEntry).where(where))
    sums = await session.execute(
        select(MoneyEntry.kind, func.sum(MoneyEntry.amount)).where(where).group_by(MoneyEntry.kind)
    )
    totals = {kind_name: int(total) for kind_name, total in sums.all()}
    found = list(
        await session.scalars(
            select(MoneyEntry).where(where).order_by(*SORT).offset(offset).limit(limit)
        )
    )
    split = await shares_of(session, [entry.id for entry in found])
    return EntryPage(
        entries=[out(entry, split.get(entry.id, [])) for entry in found],
        count=count or 0,
        totals=Totals(income=totals.get("income", 0), spending=totals.get("spending", 0)),
    )


@router.post("/entries/{entry_id}")
async def change_entry(
    entry_id: UUID, body: EntryChange, user: CurrentUser, session: Session
) -> EntryOut:
    entry, ledger, role = await find(session, MoneyEntry, entry_id, user.id, "member", lock=True)
    check_open(ledger)
    may_change(entry, role)
    changes = body.model_dump(exclude_unset=True)
    if any(changes.get(name, 0) is None for name in NOT_NULL):
        raise HTTPException(422, NOT_EMPTY)
    check_locks(entry, changes)
    kind = changes.get("kind", entry.kind)
    if "kind" in changes or "category" in changes:
        await check_category(session, ledger, changes.get("category", entry.category_id), kind)
    split_now = (
        body.split is not None if "split" in changes else await has_shares(session, entry.id)
    )
    check_split(kind, changes.get("paid_by", entry.paid_by), split_now)
    if changes.get("paid_by") is not None:
        await check_person(session, ledger.team_id, changes["paid_by"])
    if changes.get("receipt") is not None:
        await check_receipt(session, user, changes["receipt"])
    if body.split is not None:
        await check_people(session, ledger.team_id, [person.user for person in body.split.people])
    for name, column in (
        ("kind", "kind"),
        ("amount", "amount"),
        ("day", "day"),
        ("category", "category_id"),
        ("what", "what"),
        ("note", "note"),
        ("paid_by", "paid_by"),
        ("receipt", "receipt_file_id"),
    ):
        if name in changes:
            setattr(entry, column, changes[name])
    if entry.state == "approved":
        entry.state = "waiting"
    entry.updated_at = datetime.now(UTC)
    if "split" in changes:
        shares = amounts_of(entry.amount, body.split) if body.split is not None else []
        await save_shares(session, entry.id, shares)
    elif "amount" in changes and await has_shares(session, entry.id):
        raise HTTPException(422, RESEND)
    await session.commit()
    split = await shares_of(session, [entry.id])
    return out(entry, split.get(entry.id, []))


@router.get("/entries/{entry_id}/receipt/download")
async def download_receipt(
    entry_id: UUID, request: Request, user: CurrentUser, session: Session
) -> Download:
    """A download address for the entry's receipt, for anyone who reads the ledger."""
    entry, _, _ = await find(session, MoneyEntry, entry_id, user.id, "viewer")
    file = None
    if entry.receipt_file_id is not None:
        file = await session.scalar(select(File).where(File.id == entry.receipt_file_id, ATTACHED))
    if file is None:
        raise HTTPException(404, NOT_FILE)
    url = await ask(storage_of(request).download_address(file.key, file.name, DOWNLOAD_LIFETIME))
    return Download(url=url)


@router.delete("/entries/{entry_id}", status_code=204)
async def delete_entry(entry_id: UUID, user: CurrentUser, session: Session) -> None:
    entry, ledger, role = await find(session, MoneyEntry, entry_id, user.id, "member", lock=True)
    check_open(ledger)
    may_change(entry, role)
    await session.delete(entry)
    await session.commit()
