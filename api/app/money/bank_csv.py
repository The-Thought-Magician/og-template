"""Bank files: a CSV of a bank's lines, read into the entries of a ledger.

Look first: the columns, a guess at the day, the text and the amount, the order of the day, and
what each line would be. A category is proposed from how the same text was filed before, else the
ledger's Other or Income. A line already in the ledger (same day, kind, amount and text, counted,
so two equal coffees stay two) is "already here" and left out unless it is ticked. The reading is
shared with tables' CSV import.

The body of a look or an import is the plan, then the file: four bytes give the plan's length, the
plan follows as JSON (no bytes for no plan, so the look guesses it), and the file is the rest.

A row is counted from 0 after the titles, and a blank line is not a row.
"""

import asyncio
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.imports import body_of, line
from app.inputs import TITLE_LENGTH
from app.models import MoneyCategory, MoneyEntry, MoneyLedger
from app.money.amounts import decimals_of, show, to_minor
from app.money.categories import check_open
from app.money.entries import FULL
from app.money.limits import MAX_ENTRIES
from app.tables.csv_read import Sheet, read_sheet

router = APIRouter(prefix="/api")

PREVIEW = 200
DAY_ISO = re.compile(r"([0-9]{4})-([0-9]{1,2})-([0-9]{1,2})")
DAY_SLASH = re.compile(r"([0-9]{1,2})[/.\-]([0-9]{1,2})[/.\-]([0-9]{4})")
TEXTY = frozenset({"text", "long_text", "choice", "email", "url"})
IN_WORDS = frozenset({"in", "credit", "deposit", "deposits", "received"})
OUT_WORDS = frozenset({"out", "debit", "withdrawal", "withdrawals"})
NOT_A_PLAN = "The plan is not readable."
OTHER = "Other"
INCOME = "Income"
NO_PLAN_FIELDS = (
    "Pick a column for the day and the text, and an amount column or an in and an out column."
)
NEEDS_ORDER = "Say whether the day or the month comes first in this file."
PICK_CATEGORY = "Pick an open category of the line's kind for row {row}."
NO_TEXT = "The line has no text."
NO_DAY = "The day is not one we can read."
NO_AMOUNT = "The line has no amount."
ONE_AMOUNT = "The line has an amount in one of its two columns only."

Status = Literal["new", "already_here", "invalid"]
Order = Literal["dmy", "mdy"]


class Plan(BaseModel):
    """Which column holds what, counted from 0. The amount is one column (negative is spending,
    positive is income) or an in and an out column, each a positive amount."""

    model_config = ConfigDict(populate_by_name=True)

    day: int = Field(ge=0)
    text: int = Field(ge=0)
    amount: int | None = Field(default=None, ge=0)
    money_in: int | None = Field(default=None, ge=0, alias="in")
    money_out: int | None = Field(default=None, ge=0, alias="out")
    # "dmy" or "mdy" for a day written as 01/02/2027. Needed only when the file does not say.
    order: Order | None = None
    # Rows already here that are imported anyway.
    also: list[int] = Field(default_factory=list)
    # A category for a row, instead of the proposal.
    categories: dict[int, UUID] = Field(default_factory=dict)
    # For the rows with no category of their own: the ledger's Other and Income, proposed by a look.
    spending_category: UUID | None = None
    income_category: UUID | None = None


class Counts(BaseModel):
    new: int
    already_here: int
    invalid: int


class ColumnLook(BaseModel):
    title: str
    samples: list[str]


class LineOut(BaseModel):
    row: int
    day: date | None
    what: str
    kind: str | None
    amount: str | None
    category: UUID | None
    status: Status
    problem: str | None


class BankLook(BaseModel):
    columns: list[ColumnLook]
    rows: int
    plan: Plan | None
    needs_order: bool
    counts: Counts
    # The first 200 rows.
    lines: list[LineOut]


class LeftOut(BaseModel):
    already_here: int
    invalid: int


class BankImported(BaseModel):
    imported: int
    left_out: LeftOut


@dataclass(frozen=True)
class Line:
    row: int
    day: date | None
    what: str
    kind: str | None
    minor: int | None
    problem: str | None


def parse_day(value: str, order: str | None) -> tuple[date | None, bool]:
    """The day a cell holds, and whether the order of a slashed day is still to be said."""
    text = value.strip()
    iso = DAY_ISO.fullmatch(text)
    try:
        if iso:
            return date(int(iso[1]), int(iso[2]), int(iso[3])), False
        slash = DAY_SLASH.fullmatch(text)
        if slash is None:
            return None, False
        first, second, year = int(slash[1]), int(slash[2]), int(slash[3])
        if order is None:
            if first > 12 >= second:
                order = "dmy"
            elif second > 12 >= first:
                order = "mdy"
            elif first <= 12 and second <= 12:
                return None, True
            else:
                return None, False
        if order == "dmy":
            return date(year, second, first), False
        return date(year, first, second), False
    except ValueError:
        return None, False


def looks_like_day(value: str) -> bool:
    return (
        DAY_ISO.fullmatch(value.strip()) is not None
        or DAY_SLASH.fullmatch(value.strip()) is not None
    )


def money_of(text: str, decimals: int) -> tuple[int, bool]:
    """The smallest units of an amount, and whether it is negative: a minus sign or brackets."""
    value = text.strip()
    negative = value.startswith("-") or (value.startswith("(") and value.endswith(")"))
    return to_minor(value.strip("-()").strip(), decimals), negative


def amount_of(sheet: Sheet, plan: Plan, decimals: int, row: int) -> tuple[str, int]:
    """The kind and the smallest units of a row's amount. Raises ValueError with the reason."""
    if plan.amount is not None:
        cell = sheet.columns[plan.amount].values[row].strip()
        if not cell:
            raise ValueError(NO_AMOUNT)
        minor, negative = money_of(cell, decimals)
        return ("spending" if negative else "income"), minor
    assert plan.money_in is not None and plan.money_out is not None
    money_in = sheet.columns[plan.money_in].values[row].strip()
    money_out = sheet.columns[plan.money_out].values[row].strip()
    if bool(money_in) == bool(money_out):
        raise ValueError(ONE_AMOUNT)
    kind, cell = ("income", money_in) if money_in else ("spending", money_out)
    minor, _ = money_of(cell, decimals)
    return kind, minor


def read_lines(sheet: Sheet, plan: Plan, decimals: int) -> tuple[list[Line], bool]:
    """Every row as a line, with what is wrong with it if anything. The second value says whether
    some day is still to be ordered, because the order is not given."""
    days = sheet.columns[plan.day].values
    texts = sheet.columns[plan.text].values
    lines: list[Line] = []
    needs_order = False
    for row in range(sheet.rows):
        day, ambiguous = parse_day(days[row], plan.order)
        needs_order = needs_order or ambiguous
        what = line(texts[row], TITLE_LENGTH, Counter())
        kind: str | None = None
        minor: int | None = None
        problem: str | None = None
        try:
            kind, minor = amount_of(sheet, plan, decimals, row)
        except ValueError as error:
            problem = str(error)
        if problem is None and not what:
            problem = NO_TEXT
        if problem is None and day is None:
            problem = NEEDS_ORDER if ambiguous else NO_DAY
        lines.append(Line(row, day, what, kind, minor, problem))
    return lines, needs_order


def check_plan(plan: Plan, sheet: Sheet) -> None:
    """The columns a plan names must exist, and the amount is one column or an in and an out."""
    if (plan.amount is None) == (plan.money_in is None or plan.money_out is None):
        raise HTTPException(422, NO_PLAN_FIELDS)
    used = [plan.day, plan.text, plan.amount, plan.money_in, plan.money_out]
    if any(index is not None and index >= len(sheet.columns) for index in used):
        raise HTTPException(422, NO_PLAN_FIELDS)


def title_words(title: str) -> set[str]:
    return {word for word in re.split(r"[^a-z]+", title.casefold()) if word}


def guess_order(values: list[str]) -> Order | None:
    """ "dmy" when a first part is above 12, "mdy" when a second part is, else None."""
    parts = [m for v in values if (m := DAY_SLASH.fullmatch(v.strip())) is not None]
    if any(int(part[1]) > 12 for part in parts):
        return "dmy"
    if any(int(part[2]) > 12 for part in parts):
        return "mdy"
    return None


def guess(sheet: Sheet) -> Plan | None:
    """A first plan for a file: the first column of days, the first text column after it, and the
    amount: columns titled in and out when both are there, else the first number column."""
    columns = sheet.columns
    day = next(
        (
            index
            for index, column in enumerate(columns)
            if any(column.values) and all(v == "" or looks_like_day(v) for v in column.values)
        ),
        None,
    )
    if day is None:
        return None
    text = next(
        (index for index, column in enumerate(columns) if index != day and column.kind in TEXTY),
        None,
    )
    if text is None:
        return None
    order = guess_order(columns[day].values)
    money_in = next((i for i, c in enumerate(columns) if title_words(c.title) & IN_WORDS), None)
    money_out = next((i for i, c in enumerate(columns) if title_words(c.title) & OUT_WORDS), None)
    if (
        money_in is not None
        and money_out is not None
        and len({day, text, money_in, money_out}) == 4
    ):
        return Plan.model_validate(
            {"day": day, "text": text, "in": money_in, "out": money_out, "order": order}
        )
    number = next(
        (i for i, c in enumerate(columns) if i not in (day, text) and c.kind == "number"), None
    )
    if number is None:
        return None
    return Plan(day=day, text=text, amount=number, order=order)


def split_body(raw: bytes) -> tuple[str | None, bytes]:
    """The plan and the file of a body. The plan is None when none is sent."""
    size = int.from_bytes(raw[:4], "big")
    if size > len(raw) - 4:
        raise HTTPException(422, NOT_A_PLAN)
    try:
        plan = raw[4 : 4 + size].decode() or None
    except UnicodeDecodeError:
        raise HTTPException(422, NOT_A_PLAN) from None
    return plan, raw[4 + size :]


def read_plan(text: str) -> Plan:
    try:
        return Plan.model_validate_json(text)
    except ValidationError:
        raise HTTPException(422, NOT_A_PLAN) from None


def plan_from(plan: str | None, sheet: Sheet) -> Plan | None:
    """The plan sent, or the one guessed for the file when none is sent."""
    return guess(sheet) if plan is None else read_plan(plan)


async def with_defaults(session: AsyncSession, ledger_id: UUID, plan: Plan) -> Plan:
    """The plan with the ledger's open Other and Income for the categories it does not name."""
    if plan.spending_category is not None and plan.income_category is not None:
        return plan
    found = await session.execute(
        select(MoneyCategory.id, MoneyCategory.kind, MoneyCategory.title).where(
            MoneyCategory.ledger_id == ledger_id,
            MoneyCategory.archived_at.is_(None),
            func.lower(MoneyCategory.title).in_([OTHER.lower(), INCOME.lower()]),
        )
    )
    named = {(kind, title.lower()): category for category, kind, title in found}
    return plan.model_copy(
        update={
            "spending_category": plan.spending_category or named.get(("spending", OTHER.lower())),
            "income_category": plan.income_category or named.get(("income", INCOME.lower())),
        }
    )


async def open_kinds(session: AsyncSession, ledger_id: UUID) -> dict[UUID, str]:
    found = await session.execute(
        select(MoneyCategory.id, MoneyCategory.kind).where(
            MoneyCategory.ledger_id == ledger_id, MoneyCategory.archived_at.is_(None)
        )
    )
    return {category: kind for category, kind in found}


async def proposals(
    session: AsyncSession, ledger_id: UUID, lines: list[Line]
) -> dict[tuple[str, str], UUID]:
    """For each text and kind, the open category it was filed under most often in this ledger."""
    texts = {item.what.lower() for item in lines if item.problem is None}
    if not texts:
        return {}
    found = await session.execute(
        select(
            func.lower(MoneyEntry.what).label("text"),
            MoneyEntry.kind,
            MoneyEntry.category_id,
            func.count().label("times"),
        )
        .join(MoneyCategory, MoneyCategory.id == MoneyEntry.category_id)
        .where(
            MoneyEntry.ledger_id == ledger_id,
            MoneyCategory.archived_at.is_(None),
            func.lower(MoneyEntry.what).in_(texts),
        )
        .group_by(func.lower(MoneyEntry.what), MoneyEntry.kind, MoneyEntry.category_id)
    )
    # Sorted by count, then by id, so the last one written for a text and kind is the one to keep.
    best: dict[tuple[str, str], UUID] = {}
    ordered = sorted(found, key=lambda row: (row.times, str(row.category_id)))
    for row in ordered:
        best[(row.text, row.kind)] = row.category_id
    return best


Key = tuple[date, str, int, str]


async def filed(session: AsyncSession, ledger_id: UUID, lines: list[Line]) -> Counter[Key]:
    """How many entries of the ledger hold each line's day, kind, amount and text already."""
    days = [item.day for item in lines if item.day is not None]
    if not days:
        return Counter()
    found = await session.execute(
        select(MoneyEntry.day, MoneyEntry.kind, MoneyEntry.amount, MoneyEntry.what).where(
            MoneyEntry.ledger_id == ledger_id,
            MoneyEntry.day >= min(days),
            MoneyEntry.day <= max(days),
        )
    )
    return Counter((day, kind, amount, what) for day, kind, amount, what in found)


def key_of(item: Line) -> Key | None:
    if item.day is None or item.kind is None or item.minor is None:
        return None
    return (item.day, item.kind, item.minor, item.what)


def statuses(lines: list[Line], already: Counter[Key]) -> dict[int, Status]:
    """Each line's status. Each entry already in the ledger matches one line of the same key."""
    left = Counter(already)
    status: dict[int, Status] = {}
    for item in lines:
        key = key_of(item)
        if item.problem is not None or key is None:
            status[item.row] = "invalid"
        elif left[key] > 0:
            left[key] -= 1
            status[item.row] = "already_here"
        else:
            status[item.row] = "new"
    return status


def category_of(
    item: Line, plan: Plan, proposed: dict[tuple[str, str], UUID], kinds: dict[UUID, str]
) -> UUID | None:
    """The category a line goes to: the plan's for the row, else the one its text was filed under,
    else the plan's for its kind. It must be open and of the line's kind."""
    if item.kind is None:
        return None
    fallback = plan.spending_category if item.kind == "spending" else plan.income_category
    category = plan.categories.get(item.row) or proposed.get((item.what.lower(), item.kind))
    category = category or fallback
    if category is None or kinds.get(category) != item.kind:
        return None
    return category


def line_out(
    item: Line,
    status: Status,
    plan: Plan,
    proposed: dict[tuple[str, str], UUID],
    kinds: dict[UUID, str],
    decimals: int,
) -> LineOut:
    return LineOut(
        row=item.row,
        day=item.day,
        what=item.what,
        kind=item.kind,
        amount=None if item.minor is None else show(item.minor, decimals),
        category=category_of(item, plan, proposed, kinds),
        status=status,
        problem=item.problem,
    )


def tally(status: dict[int, Status]) -> Counts:
    counted = Counter(status.values())
    return Counts(
        new=counted["new"], already_here=counted["already_here"], invalid=counted["invalid"]
    )


@router.post("/ledgers/{ledger_id}/csv/look")
async def look_bank(
    ledger_id: UUID,
    request: Request,
    user: CurrentUser,
    session: Session,
) -> BankLook:
    """What a file would make, with the plan given or guessed. Writes nothing."""
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "member")
    key, decimals = ledger.id, decimals_of(ledger.currency)
    # The file can take a while to arrive, so no transaction is held meanwhile.
    await session.rollback()
    plan, raw = split_body(await body_of(request))
    sheet = await asyncio.to_thread(read_sheet, raw)
    columns = [
        ColumnLook(title=c.title, samples=[v[:100] for v in c.values if v][:3])
        for c in sheet.columns
    ]
    guessed = plan_from(plan, sheet)
    if guessed is None:
        return BankLook(
            columns=columns,
            rows=sheet.rows,
            plan=None,
            needs_order=False,
            counts=Counts(new=0, already_here=0, invalid=0),
            lines=[],
        )
    check_plan(guessed, sheet)
    chosen = await with_defaults(session, key, guessed)
    lines, needs_order = read_lines(sheet, chosen, decimals)
    status = statuses(lines, await filed(session, key, lines))
    proposed = await proposals(session, key, lines)
    kinds = await open_kinds(session, key)
    return BankLook(
        columns=columns,
        rows=sheet.rows,
        plan=chosen,
        needs_order=needs_order,
        counts=tally(status),
        lines=[
            line_out(item, status[item.row], chosen, proposed, kinds, decimals)
            for item in lines[:PREVIEW]
        ],
    )


@router.post("/ledgers/{ledger_id}/csv/import", status_code=201)
async def import_bank(
    ledger_id: UUID,
    request: Request,
    user: CurrentUser,
    session: Session,
) -> BankImported:
    """Makes an entry of each line that is new, or already here and ticked in the plan's `also`."""
    user_id = user.id
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user_id, "member")
    key, currency = ledger.id, ledger.currency
    await session.rollback()
    plan, raw = split_body(await body_of(request))
    if plan is None:
        raise HTTPException(422, NOT_A_PLAN)
    sheet = await asyncio.to_thread(read_sheet, raw)
    chosen = read_plan(plan)
    check_plan(chosen, sheet)
    ledger, _, _ = await find(session, MoneyLedger, key, user_id, "member", lock=True)
    check_open(ledger)
    decimals = decimals_of(currency)
    chosen = await with_defaults(session, key, chosen)
    lines, needs_order = read_lines(sheet, chosen, decimals)
    if needs_order and chosen.order is None:
        raise HTTPException(422, NEEDS_ORDER)
    status = statuses(lines, await filed(session, key, lines))
    proposed = await proposals(session, key, lines)
    kinds = await open_kinds(session, key)
    taken = [
        item
        for item in lines
        if status[item.row] == "new"
        or (status[item.row] == "already_here" and item.row in chosen.also)
    ]
    categories: list[UUID] = []
    for item in taken:
        category = category_of(item, chosen, proposed, kinds)
        if category is None:
            raise HTTPException(422, PICK_CATEGORY.format(row=item.row))
        categories.append(category)
    held = await session.scalar(
        select(func.count()).select_from(MoneyEntry).where(MoneyEntry.ledger_id == key)
    )
    if (held or 0) + len(taken) > MAX_ENTRIES:
        raise HTTPException(409, FULL.format(limit=MAX_ENTRIES))
    for item, category in zip(taken, categories, strict=True):
        # A new or ticked line has its day, kind and amount: `statuses` marks the others invalid.
        assert item.day is not None and item.kind is not None and item.minor is not None
        session.add(
            MoneyEntry(
                id=uuid4(),
                ledger_id=key,
                kind=item.kind,
                amount=item.minor,
                day=item.day,
                category_id=category,
                what=item.what,
                made_by=user_id,
                source="csv",
            )
        )
    await session.commit()
    taken_rows = {item.row for item in taken}
    return BankImported(
        imported=len(taken),
        left_out=LeftOut(
            already_here=sum(
                1
                for row, value in status.items()
                if value == "already_here" and row not in taken_rows
            ),
            invalid=sum(1 for value in status.values() if value == "invalid"),
        ),
    )
