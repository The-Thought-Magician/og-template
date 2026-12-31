"""What each step does. A step that writes runs in its run's transaction, so a step that fails
changes nothing. Email and web steps send outside the database, see `sending`.

A step acts as the person who made its automation, so it may do only what they may do.
"""

import json
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

import httpx
from fastapi import HTTPException
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.automations import web
from app.automations.hooks import Chain
from app.automations.mail import send_email
from app.automations.shapes import (
    ChangeCells,
    Email,
    Give,
    MakeCard,
    MakeRow,
    Notify,
    Step,
    Web,
)
from app.automations.values import Ctx, StepFailed, fill, texts_of
from app.boards.activity import record
from app.boards.cards import write_card
from app.jobs import Services
from app.models import Card, CardPerson, Notice
from app.tables.rows import NewRow, RowChange, write_changes, write_new_rows
from app.teams import NO_PERSON, role_of

NO_MAKER = "The person who made this automation is no longer in the team."
NOT_OWNER = "Its maker is no longer an owner, so email and web address steps do not run."
NOT_MEMBER = "Its maker may no longer change things, so the step did not run."
UNREACHABLE = "The web address could not be reached."

TABLE_OR_LOCAL = ChangeCells | MakeRow | MakeCard | Give | Notify


@dataclass(frozen=True)
class Done:
    """What a step did, and the book or board whose open pages must hear of the change."""

    sentence: str
    tell: tuple[Literal["book", "board"], UUID] | None = None


def plan(step: Step) -> str:
    """What a step would do, for a run in test mode. Nothing is read or written."""
    match step:
        case ChangeCells(cells=cells):
            return f"Would change {len(cells)} cells."
        case MakeRow():
            return "Would make a row."
        case MakeCard():
            return "Would make a card."
        case Give():
            return "Would give it to a person."
        case Notify():
            return "Would tell a person in the app."
        case Email():
            return "Would send an email."
        case Web():
            return "Would send the data to a web address."


def maker_of(ctx: Ctx) -> UUID:
    if ctx.made_by is None:
        raise StepFailed(NO_MAKER)
    return ctx.made_by


def chain_of(ctx: Ctx) -> Chain:
    return Chain(origin=ctx.automation_id, depth=ctx.depth)


async def maker_check(session: AsyncSession, ctx: Ctx, *, owner: bool) -> None:
    """Before any step: its maker is still in the team with a role that may change things. An
    email or web address step also needs the maker to be an owner."""
    role = await role_of(session, ctx.team_id, maker_of(ctx))
    if role is None:
        raise StepFailed(NO_MAKER)
    if owner and role != "owner":
        raise StepFailed(NOT_OWNER)
    if role == "viewer":
        raise StepFailed(NOT_MEMBER)


async def run_step(
    session: AsyncSession, services: Services, ctx: Ctx, step: TABLE_OR_LOCAL
) -> Done:
    """Does one step inside the run's transaction and says what it did. Raises StepFailed with
    the sentence when it cannot, and then the transaction changes nothing."""
    try:
        await maker_check(session, ctx, owner=False)
        match step:
            case ChangeCells(cells=cells):
                return await change(session, services, ctx, cells)
            case MakeRow(table_id=table_id, cells=cells):
                return await make_row(session, services, ctx, table_id, cells)
            case MakeCard(list_id=list_id, title=title):
                return await make_card(session, services, ctx, list_id, title)
            case Give(user_id=user_id, column=column):
                return await give(session, services, ctx, user_id, column)
            case Notify(user_id=user_id, text=text):
                return await notify(session, ctx, user_id, text)
    except HTTPException as error:
        raise StepFailed(str(error.detail)) from None


async def sending(services: Services, ctx: Ctx, step: Email | Web) -> str:
    """Sends an email or the data to a web address. It runs outside any transaction."""
    async with services.sessions() as session:
        await maker_check(session, ctx, owner=True)
    match step:
        case Email():
            return await send_email(services, ctx, step)
        case Web(url=url, columns=columns):
            return await post(services, ctx, url, columns)


async def change(
    session: AsyncSession, services: Services, ctx: Ctx, cells: dict[str, str]
) -> Done:
    maker = maker_of(ctx)
    assert ctx.target is not None and ctx.table_id is not None
    texts = await texts_of(session, ctx)
    filled: dict[str, object] = {key: fill(text, texts) for key, text in cells.items()}
    change_set = RowChange(id=ctx.target, cells=filled)
    book, _ = await write_changes(
        session, services.settings, maker, ctx.table_id, [change_set], chain_of(ctx)
    )
    return Done(f"Changed {len(cells)} cells.", ("book", book.id))


async def make_row(
    session: AsyncSession,
    services: Services,
    ctx: Ctx,
    table_id: UUID,
    cells: dict[str, str],
) -> Done:
    maker = maker_of(ctx)
    texts = await texts_of(session, ctx)
    row = NewRow(cells={key: fill(text, texts) for key, text in cells.items()})
    book, _ = await write_new_rows(
        session, services.settings, maker, table_id, [row], None, chain_of(ctx)
    )
    return Done("Made a row.", ("book", book.id))


async def make_card(
    session: AsyncSession, services: Services, ctx: Ctx, list_id: UUID, title: str
) -> Done:
    maker = maker_of(ctx)
    texts = await texts_of(session, ctx)
    board, _ = await write_card(
        session, services.settings, maker, list_id, fill(title, texts), chain_of(ctx)
    )
    return Done("Made a card.", ("board", board.id))


async def give(
    session: AsyncSession, services: Services, ctx: Ctx, user_id: UUID, column: UUID | None
) -> Done:
    """A person column of the row gets the person, or the card gets the person as one of its."""
    maker = maker_of(ctx)
    assert ctx.target is not None
    if await role_of(session, ctx.team_id, user_id) is None:
        raise StepFailed(NO_PERSON)
    if ctx.table_id is not None:
        assert column is not None
        change_set = RowChange(id=ctx.target, cells={str(column): str(user_id)})
        book, _ = await write_changes(
            session, services.settings, maker, ctx.table_id, [change_set], chain_of(ctx)
        )
        return Done("Gave the row to a person.", ("book", book.id))
    added = await session.scalar(
        insert(CardPerson)
        .values(card_id=ctx.target, user_id=user_id)
        .on_conflict_do_nothing()
        .returning(CardPerson.card_id)
    )
    if added is None:
        return Done("Gave the card to a person.")
    card = await session.get(Card, ctx.target)
    assert card is not None
    await record(session, card, maker, "person_added", person_id=user_id)
    return Done("Gave the card to a person.", ("board", card.board_id))


async def notify(session: AsyncSession, ctx: Ctx, user_id: UUID, text: str) -> Done:
    if await role_of(session, ctx.team_id, user_id) is None:
        raise StepFailed(NO_PERSON)
    texts = await texts_of(session, ctx)
    session.add(Notice(user_id=user_id, team_id=ctx.team_id, text=fill(text, texts)))
    return Done("Told a person in the app.")


async def post(services: Services, ctx: Ctx, url: str, columns: list[UUID]) -> str:
    """Sends the chosen columns, by id, as JSON. Only the status of the answer is kept."""
    assert ctx.secret is not None
    async with services.sessions.begin() as session:
        texts = await texts_of(session, ctx)
    values = {str(column): texts.by_id.get(str(column), "") for column in columns}
    body = json.dumps({"automation": ctx.title, "values": values}).encode()
    try:
        status = await web.send(url, web.unseal(services.settings, ctx.secret), body)
    except ValueError as error:
        raise StepFailed(str(error)) from None
    except httpx.HTTPError:
        raise StepFailed(UNREACHABLE) from None
    return f"Sent the data to a web address, which answered {status}."
