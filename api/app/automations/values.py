"""The values a run reads from its row or card, for {Column} in a step's text."""

from dataclasses import dataclass
from typing import NamedTuple
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.automations.shapes import PLACEHOLDER
from app.models import Card, TableRow
from app.tables.kinds import as_text
from app.tables.shape import columns_of


@dataclass(frozen=True)
class Ctx:
    """What a run needs, read from its automation before any step runs."""

    automation_id: UUID
    team_id: UUID
    title: str
    made_by: UUID | None
    table_id: UUID | None
    target: UUID | None
    depth: int
    secret: str | None
    test: bool


class StepFailed(Exception):
    """A step that did not work, with the sentence to show. Its own changes are not kept."""


class Texts(NamedTuple):
    """The row's or card's cells as text, by the title of each column and by its id."""

    by_title: dict[str, str]
    by_id: dict[str, str]


NO_TEXTS = Texts({}, {})


async def texts_of(session: AsyncSession, ctx: Ctx) -> Texts:
    if ctx.target is None:
        return NO_TEXTS
    if ctx.table_id is None:
        card = await session.get(Card, ctx.target)
        return NO_TEXTS if card is None else Texts({"title": card.title}, {})
    row = await session.get(TableRow, ctx.target)
    if row is None:
        return NO_TEXTS
    by_title: dict[str, str] = {}
    by_id: dict[str, str] = {}
    for column in await columns_of(session, ctx.table_id):
        text = as_text(column, row.cells.get(str(column.id))) or ""
        by_title[column.title.casefold()] = text
        by_id[str(column.id)] = text
    return Texts(by_title, by_id)


def fill(text: str, texts: Texts) -> str:
    """Puts each {Column} in as its text. A name that is not there gives nothing."""
    return PLACEHOLDER.sub(
        lambda found: texts.by_title.get(found.group(1).strip().casefold(), ""), text
    )
