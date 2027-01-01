"""Totals for charts, and the CSV export of a ledger. Both count over the same filter as the list
of entries, so a chart and a list agree."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.auth import CurrentUser
from app.boards.access import find
from app.db import Session
from app.models import MoneyCategory, MoneyEntry, MoneyLedger
from app.money.amounts import decimals_of, show
from app.money.balances import LEFT, members_of, names_of
from app.money.entries import MAX_ENTRIES, MONTH, Filter, month_span
from app.tables.export import disposition, encode_rows, formula_safe

router = APIRouter(prefix="/api")

BYTE_ORDER_MARK = b"\xef\xbb\xbf"
NOT_RECORDED = "Not recorded"
BAD_SPAN = "The last month comes on or after the first."
HEADER = ["Day", "Kind", "Category", "What", "Note", "Amount", "Paid by", "Made by", "State"]


class MonthTotal(BaseModel):
    month: str
    income: int
    spending: int


class CategoryTotal(BaseModel):
    category_id: UUID
    title: str
    colour: str
    kind: str
    total: int


class PersonTotal(BaseModel):
    # None: an entry with nobody recorded as paying, or the people who left the team.
    user_id: UUID | None
    name: str
    income: int
    spending: int


class Summary(BaseModel):
    by_month: list[MonthTotal]
    by_category: list[CategoryTotal]
    by_person: list[PersonTotal]


class ExportIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_month: str | None = Field(default=None, alias="from", pattern=MONTH)
    to_month: str | None = Field(default=None, alias="to", pattern=MONTH)
    category: UUID | None = None
    person: UUID | None = None
    text: str | None = Field(default=None, max_length=200)
    kind: Literal["spending", "income"] | None = None
    state: Literal["ok", "waiting", "approved", "refused", "paid"] | None = None


def span(
    from_month: str | None,
    to_month: str | None,
    category: UUID | None,
    person: UUID | None,
    text: str | None,
    kind: str | None,
    state: str | None,
) -> Filter:
    start = month_span(from_month)[0] if from_month else None
    end = month_span(to_month)[1] if to_month else None
    if start is not None and end is not None and end < start:
        raise HTTPException(422, BAD_SPAN)
    return Filter(
        start=start, end=end, category=category, person=person, text=text, kind=kind, state=state
    )


def person_of(
    payer: UUID | None, members: set[UUID], names: dict[UUID, str]
) -> tuple[UUID | None, str]:
    """Who an entry is shown under: a member by name, nobody recorded, or someone who left."""
    if payer is None:
        return None, NOT_RECORDED
    if payer in members:
        return payer, names[payer]
    return None, LEFT


@router.get("/ledgers/{ledger_id}/summary")
async def summary(
    ledger_id: UUID,
    user: CurrentUser,
    session: Session,
    from_month: str | None = Query(default=None, alias="from", pattern=MONTH),
    to_month: str | None = Query(default=None, alias="to", pattern=MONTH),
    category: UUID | None = None,
    person: UUID | None = None,
    text: str | None = Query(default=None, max_length=200),
    kind: Literal["spending", "income"] | None = None,
    state: Literal["ok", "waiting", "approved", "refused", "paid"] | None = None,
) -> Summary:
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "viewer")
    where = span(from_month, to_month, category, person, text, kind, state).where(ledger.id)
    days = await session.execute(
        select(MoneyEntry.day, MoneyEntry.kind, func.sum(MoneyEntry.amount))
        .where(where)
        .group_by(MoneyEntry.day, MoneyEntry.kind)
    )
    by_month: dict[str, dict[str, int]] = {}
    for day, kind_name, total in days:
        month = day.strftime("%Y-%m")
        by_month.setdefault(month, {"income": 0, "spending": 0})
        by_month[month][kind_name] += int(total)
    categories = await session.execute(
        select(
            MoneyCategory.id,
            MoneyCategory.title,
            MoneyCategory.colour,
            MoneyCategory.kind,
            func.sum(MoneyEntry.amount),
        )
        .select_from(MoneyEntry)
        .join(MoneyCategory, MoneyCategory.id == MoneyEntry.category_id)
        .where(where)
        .group_by(MoneyCategory.id, MoneyCategory.title, MoneyCategory.colour, MoneyCategory.kind)
        .order_by(func.sum(MoneyEntry.amount).desc(), MoneyCategory.title)
    )
    members = await members_of(session, ledger.team_id)
    names = await names_of(session, members)
    people: dict[tuple[UUID | None, str], dict[str, int]] = {}
    for payer, kind_name, total in await session.execute(
        select(MoneyEntry.paid_by, MoneyEntry.kind, func.sum(MoneyEntry.amount))
        .where(where)
        .group_by(MoneyEntry.paid_by, MoneyEntry.kind)
    ):
        who = person_of(payer, members, names)
        people.setdefault(who, {"income": 0, "spending": 0})[kind_name] = int(total)
    return Summary(
        by_month=[
            MonthTotal(month=month, income=totals["income"], spending=totals["spending"])
            for month, totals in sorted(by_month.items())
        ],
        by_category=[
            CategoryTotal(
                category_id=id_, title=title, colour=colour, kind=kind_name, total=int(total)
            )
            for id_, title, colour, kind_name, total in categories
        ],
        by_person=sorted(
            (
                PersonTotal(
                    user_id=who[0],
                    name=who[1],
                    income=totals["income"],
                    spending=totals["spending"],
                )
                for who, totals in people.items()
            ),
            key=lambda item: item.name,
        ),
    )


@router.post("/ledgers/{ledger_id}/export")
async def export(ledger_id: UUID, body: ExportIn, user: CurrentUser, session: Session) -> Response:
    """The entries of the filter as CSV. Text that starts like a formula is written with an
    apostrophe in front, as in tables' export."""
    ledger, _, _ = await find(session, MoneyLedger, ledger_id, user.id, "viewer")
    where = span(
        body.from_month,
        body.to_month,
        body.category,
        body.person,
        body.text,
        body.kind,
        body.state,
    ).where(ledger.id)
    found = list(
        await session.scalars(
            select(MoneyEntry)
            .where(where)
            .order_by(MoneyEntry.day, MoneyEntry.created_at, MoneyEntry.id)
            .limit(MAX_ENTRIES)
        )
    )
    categories = {
        row.id: row.title
        for row in await session.scalars(
            select(MoneyCategory).where(MoneyCategory.ledger_id == ledger.id)
        )
    }
    members = await members_of(session, ledger.team_id)
    ids = {value for entry in found for value in (entry.paid_by, entry.made_by) if value}
    names = await names_of(session, ids & members)
    names.update({key: LEFT for key in ids - members})
    places = decimals_of(ledger.currency)
    rows = [HEADER]
    for entry in found:
        rows.append(
            [
                formula_safe(entry.day.isoformat()),
                formula_safe(entry.kind),
                formula_safe(categories.get(entry.category_id, "")),
                formula_safe(entry.what),
                formula_safe(entry.note or ""),
                show(entry.amount, places),
                formula_safe(names.get(entry.paid_by, "") if entry.paid_by else ""),
                formula_safe(names.get(entry.made_by, "") if entry.made_by else ""),
                formula_safe(entry.state),
            ]
        )
    return Response(
        content=BYTE_ORDER_MARK + encode_rows(rows),
        media_type="text/csv",
        headers={"Content-Disposition": disposition(ledger.title)},
    )
