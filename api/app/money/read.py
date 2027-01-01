"""Reading a sentence into a draft entry, such as "lunch 450 with Ada yesterday, she paid half".

The model proposes; the person looks at the draft and saves it. Nothing is saved here. The model
may name only the categories and people listed to it, and any other id is dropped. The note is
the person's text: it goes in as content, never as an instruction.
"""

from collections import Counter
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select

from app.ai import ai_for, as_content, today
from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.imports import line
from app.inputs import TITLE_LENGTH
from app.models import MoneyCategory, MoneyLedger
from app.money.amounts import decimals_of, to_minor
from app.money.balances import members_of, names_of
from app.money.categories import check_open
from app.money.shares import MAX_PEOPLE, SharePerson, Split

router = APIRouter(prefix="/api")

NOTE_LENGTH = 2000
Note = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=NOTE_LENGTH)
]


class ReadIn(BaseModel):
    text: Note


class Reading(BaseModel):
    """The shape the model answers with. Ids are those listed in the prompt, or null."""

    kind: Literal["spending", "income"]
    # The amount as written, such as "450" or "12.50", without the currency sign.
    amount: str | None = Field(default=None, max_length=40)
    # YYYY-MM-DD: the day of the note, with "yesterday" worked out from today's date.
    day: str | None = Field(default=None, max_length=10)
    category: str | None = Field(default=None, max_length=40)
    what: str = Field(max_length=TITLE_LENGTH * 4)
    paid_by: str | None = Field(default=None, max_length=40)
    split_with: list[str] = Field(default_factory=list, max_length=MAX_PEOPLE)


class Draft(BaseModel):
    kind: Literal["spending", "income"]
    amount: int | None
    day: date | None
    category: UUID | None
    what: str
    paid_by: UUID | None
    split: Split | None


def uuid_or_none(text: str | None, listed: set[UUID]) -> UUID | None:
    """The id the model wrote, when it is one of those listed to it."""
    if text is None:
        return None
    try:
        found = UUID(text)
    except ValueError:
        return None
    return found if found in listed else None


def day_or_none(text: str | None) -> date | None:
    if text is None:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def amount_or_none(text: str | None, decimals: int) -> int | None:
    if text is None:
        return None
    try:
        return to_minor(text, decimals)
    except ValueError:
        return None


def draft_of(
    reading: Reading,
    decimals: int,
    kinds: dict[UUID, str],
    people: set[UUID],
) -> Draft:
    """The draft an answer makes: every id checked against what was listed, and the amount read
    with the ledger's places. A part that cannot be read is left empty for the person to fill."""
    category = uuid_or_none(reading.category, set(kinds))
    if category is not None and kinds[category] != reading.kind:
        category = None
    shared = [who for who in dict.fromkeys(reading.split_with) if uuid_or_none(who, people)]
    split = (
        Split(mode="equal", people=[SharePerson(user=UUID(who)) for who in shared])
        if shared
        else None
    )
    return Draft(
        kind=reading.kind,
        amount=amount_or_none(reading.amount, decimals),
        day=day_or_none(reading.day),
        category=category,
        what=line(reading.what, TITLE_LENGTH, Counter()),
        paid_by=uuid_or_none(reading.paid_by, people),
        split=split,
    )


@router.post("/ledgers/{ledger_id}/read")
async def read_entry(
    ledger_id: UUID, body: ReadIn, request: Request, user: CurrentUser, session: Session
) -> Draft:
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "member")
    check_open(ledger)
    team_id, decimals = ledger.team_id, decimals_of(ledger.currency)
    categories = list(
        await session.execute(
            select(MoneyCategory.id, MoneyCategory.kind, MoneyCategory.title)
            .where(MoneyCategory.ledger_id == ledger.id, MoneyCategory.archived_at.is_(None))
            .order_by(MoneyCategory.position, MoneyCategory.id)
        )
    )
    kinds = {category: kind for category, kind, _ in categories}
    people = await members_of(session, team_id)
    names = await names_of(session, people)
    category_lines = "\n".join(
        f"{category} | {kind} | {title}" for category, kind, title in categories
    )
    people_lines = "\n".join(f"{who} | {names[who]}" for who in sorted(people, key=str))
    ai = await ai_for(request, session, user, team_id)
    # The model may take a while: no transaction is held while it answers.
    await session.commit()
    prompt = "\n\n".join(
        [
            f"Today is {today().isoformat()}. The amounts have {decimals} decimal places.",
            "Categories, as id | kind | title:",
            as_content("categories", category_lines),
            "People, as id | name:",
            as_content("people", people_lines),
            "The note to read into one entry:",
            as_content("note", body.text),
        ]
    )
    reading = await ai.ask_json(Reading, prompt)
    return draft_of(reading, decimals, kinds, people)
