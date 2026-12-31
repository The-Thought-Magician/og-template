"""Checks an automation against its book or board before it is saved.

Every id in a body must be one of the team's, and a step must fit the trigger that sets it off.
A value may hold {Column}, which is read from the row, so a time trigger, with no row, cannot
hold one.
"""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.automations.shapes import (
    CARD_STEPS,
    NEEDS_TARGET,
    OWNER_STEPS,
    ROW_STEPS,
    TABLE_TRIGGERS,
    WITH_TARGET,
    CardMoved,
    ChangeCells,
    DateArrives,
    Email,
    FormAnswer,
    Give,
    MakeCard,
    MakeRow,
    NewAutomation,
    Notify,
    RowChanged,
    RowMatches,
    Step,
    Web,
    placeholders,
)
from app.automations.web import check_url
from app.models import Board, BoardList, Book, BookTable, TableColumn, TableForm
from app.tables.query import rows_matching
from app.tables.shape import columns_of
from app.teams import NO_PERSON, role_of

PICK_TABLE = "Pick a table of this book."
PICK_COLUMN = "Pick a column of this table."
PICK_LIST = "Pick a list of a board in this team."
PICK_FORM = "Pick a form of this table."
WRONG_BOOK = "A book takes row and time triggers."
WRONG_BOARD = "A board takes card and time triggers."
WRONG_STEP = "That step does not work here."
NO_TARGET = "A time trigger has no row or card, so this step cannot act on one."
NO_ROW_VALUES = "A time trigger has no row, so a value cannot take a column from it."
PERSON_COLUMN = "Pick a person column of this table to give the row to."
NO_COLUMN_FOR_CARD = "A card is given to a person, so no column is named."
CONDITIONS = "Conditions check a row, so they need a book and a row trigger."
EMAIL_ONE = "An email goes to a person or to an email column of the row. Pick one."
EMAIL_COLUMN = "Pick an email column of this table."
OWNER_ONLY = "Only an owner can add email or web address steps."


async def book_table(session: AsyncSession, book_id: UUID, table_id: UUID) -> list[TableColumn]:
    found = await session.scalar(
        select(BookTable.id).where(BookTable.id == table_id, BookTable.book_id == book_id)
    )
    if found is None:
        raise HTTPException(422, PICK_TABLE)
    return await columns_of(session, found)


async def team_table(session: AsyncSession, team_id: UUID, table_id: UUID) -> list[TableColumn]:
    found = await session.scalar(
        select(BookTable.id)
        .join(Book, Book.id == BookTable.book_id)
        .where(BookTable.id == table_id, Book.team_id == team_id)
    )
    if found is None:
        raise HTTPException(422, PICK_TABLE)
    return await columns_of(session, found)


async def member_or_422(session: AsyncSession, team_id: UUID, user_id: UUID) -> None:
    if await role_of(session, team_id, user_id) is None:
        raise HTTPException(422, NO_PERSON)


def text_of(step: Step) -> list[str]:
    match step:
        case ChangeCells(cells=cells) | MakeRow(cells=cells):
            return list(cells.values())
        case MakeCard(title=title):
            return [title]
        case Notify(text=text):
            return [text]
        case Email(subject=subject, text=text):
            return [subject, text]
        case _:
            return []


def unknown_name(name: str) -> str:
    return f'Use the title of a column in braces, such as {{Name}}. "{name}" is not one here.'


def check_names(texts: list[str], titles: set[str], target: bool) -> None:
    for text in texts:
        for name in placeholders(text):
            if not target:
                raise HTTPException(422, NO_ROW_VALUES)
            if name.casefold() not in titles:
                raise HTTPException(422, unknown_name(name))


def check_ids(keys: list[str], by_id: dict[str, TableColumn]) -> None:
    for key in keys:
        if key not in by_id:
            raise HTTPException(422, PICK_COLUMN)


async def check_step(
    session: AsyncSession,
    team_id: UUID,
    owner: bool,
    book_id: UUID | None,
    columns: dict[str, TableColumn],
    target: bool,
    step: Step,
) -> None:
    if step.kind not in (ROW_STEPS if book_id else CARD_STEPS):
        raise HTTPException(422, WRONG_STEP)
    if step.kind in NEEDS_TARGET and not target:
        raise HTTPException(422, NO_TARGET)
    if step.kind in OWNER_STEPS and not owner:
        raise HTTPException(403, OWNER_ONLY)
    titles = {column.title.casefold() for column in columns.values()} if book_id else {"title"}
    check_names(text_of(step), titles, target)
    match step:
        case ChangeCells(cells=cells):
            check_ids(list(cells), columns)
        case MakeRow(table_id=table_id, cells=cells):
            check_ids(
                list(cells), {str(c.id): c for c in await team_table(session, team_id, table_id)}
            )
        case MakeCard(list_id=list_id):
            found = await session.scalar(
                select(BoardList.id)
                .join(Board, Board.id == BoardList.board_id)
                .where(
                    BoardList.id == list_id,
                    Board.team_id == team_id,
                    BoardList.archived_at.is_(None),
                )
            )
            if found is None:
                raise HTTPException(422, PICK_LIST)
        case Give(user_id=user_id, column=column):
            await member_or_422(session, team_id, user_id)
            if book_id is None and column is not None:
                raise HTTPException(422, NO_COLUMN_FOR_CARD)
            found = None if column is None else columns.get(str(column))
            if book_id is not None and (found is None or found.kind != "person"):
                raise HTTPException(422, PERSON_COLUMN)
        case Notify(user_id=user_id):
            await member_or_422(session, team_id, user_id)
        case Email(column=column, user_id=user_id):
            if (column is None) == (user_id is None):
                raise HTTPException(422, EMAIL_ONE)
            if column is not None:
                if not (book_id and target and str(column) in columns):
                    raise HTTPException(422, EMAIL_COLUMN)
                if columns[str(column)].kind != "email":
                    raise HTTPException(422, EMAIL_COLUMN)
            if user_id is not None:
                await member_or_422(session, team_id, user_id)
        case Web(url=url, columns=shown):
            try:
                check_url(url)
            except ValueError as error:
                raise HTTPException(422, str(error)) from None
            if shown and not (book_id and target):
                raise HTTPException(422, PICK_COLUMN)
            check_ids([str(column) for column in shown], columns)


async def check_body(
    session: AsyncSession,
    team_id: UUID,
    owner: bool,
    book_id: UUID | None,
    board_id: UUID | None,
    body: NewAutomation,
) -> None:
    """Raises 422 (or 403 for a step only an owner may add) with the first sentence that fails."""
    trigger = body.trigger
    target = trigger.kind in WITH_TARGET
    columns: dict[str, TableColumn] = {}
    table_id = getattr(trigger, "table_id", None)
    if book_id is not None:
        if trigger.kind not in TABLE_TRIGGERS | {"every"}:
            raise HTTPException(422, WRONG_BOOK)
        if table_id is not None:
            columns = {str(c.id): c for c in await book_table(session, book_id, table_id)}
    elif trigger.kind not in {"card_made", "card_moved", "every"}:
        raise HTTPException(422, WRONG_BOARD)
    match trigger:
        case RowChanged(columns=wanted):
            check_ids([str(column) for column in wanted], columns)
        case DateArrives(column=column):
            found = columns.get(str(column))
            if found is None or found.kind != "date" or found.options.get("time"):
                raise HTTPException(422, "Pick a date column without a time.")
        case FormAnswer(form_id=form_id):
            found = await session.scalar(
                select(TableForm.id).where(TableForm.id == form_id, TableForm.table_id == table_id)
            )
            if found is None:
                raise HTTPException(422, PICK_FORM)
        case RowMatches(table_id=matched_table, filter=filter):
            await rows_matching(session, team_id, matched_table, filter)
        case CardMoved(list_id=list_id) if list_id is not None:
            found = await session.scalar(
                select(BoardList.id).where(BoardList.id == list_id, BoardList.board_id == board_id)
            )
            if found is None:
                raise HTTPException(422, PICK_LIST)
        case _:
            pass
    if body.conditions is not None:
        if book_id is None or not target or table_id is None:
            raise HTTPException(422, CONDITIONS)
        await rows_matching(session, team_id, table_id, body.conditions)
    for step in body.steps:
        await check_step(session, team_id, owner, book_id, columns, target, step)
