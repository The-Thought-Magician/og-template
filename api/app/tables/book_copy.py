"""Copies a book: a team's template, and a book made from one.

Every table, column, view, form, choice and row of the copy has a new id. A value that holds an old
id (a choice in a cell, a link in an option, a column in a view, a column in a formula's text) is
changed to the new one, so the copy refers only to itself. Copied: tables, columns, views, forms,
and rows when the caller asks. Not copied: people (a person column keeps its kind, not its cells),
files, comments, history, public links, and who made each row.
"""

import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import AppSettings
from app.models import (
    Book,
    BookTable,
    RowLink,
    TableColumn,
    TableForm,
    TableRow,
    TableView,
)
from app.tables.kinds import CHOICE_KINDS
from app.tables.rows import check_room

ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def remap(value: object, ids: dict[str, str]) -> object:
    """The value with every id it holds replaced, in lists, in dicts (keys too) and in text."""
    if isinstance(value, str):
        return ids.get(value, value)
    if isinstance(value, list):
        return [remap(item, ids) for item in value]
    if isinstance(value, dict):
        return remap_dict(value, ids)
    return value


def remap_dict(value: dict[str, Any], ids: dict[str, str]) -> dict[str, Any]:
    return {ids.get(key, key): remap(item, ids) for key, item in value.items()}


def fresh_ids(columns: list[TableColumn]) -> dict[str, str]:
    """A new id for each column, and for each choice of a choice column, for a copy of them."""
    ids = {str(column.id): str(uuid4()) for column in columns}
    for column in columns:
        if column.kind in CHOICE_KINDS:
            for choice in column.options["choices"]:
                ids[str(choice["id"])] = str(uuid4())
    return ids


def options_of(options: dict[str, Any], ids: dict[str, str]) -> dict[str, Any]:
    """The options with their ids replaced. A formula's text holds ids in braces, so each is
    replaced in the text as well."""
    shown = remap_dict(options, ids)
    if isinstance(shown.get("formula"), str):
        shown["formula"] = ID.sub(
            lambda found: ids.get(found.group(0), found.group(0)), shown["formula"]
        )
    return shown


async def copy_book(
    session: AsyncSession,
    settings: AppSettings,
    source: Book,
    team_id: UUID,
    title: str,
    colour: str,
    *,
    rows: bool,
    template: bool,
) -> Book:
    """A new book of the team, with the source's tables, columns, views and forms, and its rows
    when `rows` is set. Call with the team and the source locked, so the copy sees no change
    half made. Refused with 409 when the copied rows would not fit the free limit."""
    copy = Book(team_id=team_id, title=title, colour=colour, is_template=template)
    session.add(copy)
    await session.flush()
    tables = list(
        await session.scalars(
            select(BookTable)
            .where(BookTable.book_id == source.id)
            .order_by(BookTable.position, BookTable.id)
        )
    )
    table_ids = [table.id for table in tables]
    columns = list(
        await session.scalars(
            select(TableColumn)
            .where(TableColumn.table_id.in_(table_ids))
            .order_by(TableColumn.position, TableColumn.id)
        )
    )
    views = list(
        await session.scalars(
            select(TableView)
            .where(TableView.table_id.in_(table_ids))
            .order_by(TableView.position, TableView.id)
        )
    )
    forms = list(
        await session.scalars(
            select(TableForm)
            .where(TableForm.table_id.in_(table_ids))
            .order_by(TableForm.created_at, TableForm.id)
        )
    )
    ids: dict[str, str] = {str(item.id): str(uuid4()) for item in [*tables, *views, *forms]}
    ids.update(fresh_ids(columns))
    copy_tables = [UUID(ids[str(table.id)]) for table in tables]
    session.add_all(
        BookTable(
            id=UUID(ids[str(table.id)]),
            book_id=copy.id,
            title=table.title,
            position=table.position,
        )
        for table in tables
    )
    await session.flush()
    session.add_all(
        TableColumn(
            id=UUID(ids[str(column.id)]),
            table_id=UUID(ids[str(column.table_id)]),
            title=column.title,
            kind=column.kind,
            options=options_of(column.options, ids),
            position=column.position,
        )
        for column in columns
    )
    session.add_all(
        TableView(
            id=UUID(ids[str(view.id)]),
            table_id=UUID(ids[str(view.table_id)]),
            title=view.title,
            kind=view.kind,
            options=options_of(view.options, ids),
            position=view.position,
        )
        for view in views
    )
    session.add_all(
        TableForm(
            id=UUID(ids[str(form.id)]),
            table_id=UUID(ids[str(form.table_id)]),
            title=form.title,
            about=form.about,
            fields=[remap_dict(field, ids) for field in form.fields],
            thanks=form.thanks,
            token_hash=None,
            open=form.open,
            daily_limit=form.daily_limit,
            design=remap_dict(form.design, ids),
        )
        for form in forms
    )
    await session.flush()
    if rows and tables:
        # A template is left out of the free limit, so only a book made from one is checked.
        await copy_rows(
            session, settings, team_id, table_ids, columns, ids, copy_tables[0], check=not template
        )
    return copy


async def copy_rows(
    session: AsyncSession,
    settings: AppSettings,
    team_id: UUID,
    table_ids: list[UUID],
    columns: list[TableColumn],
    ids: dict[str, str],
    first_table: UUID,
    *,
    check: bool,
) -> None:
    """The rows of the source tables and their links, in bulk. The new id of each row goes into
    `ids` first, so a link that names a row finds it."""
    found = list(
        await session.scalars(
            select(TableRow).where(TableRow.table_id.in_(table_ids)).order_by(TableRow.id)
        )
    )
    row_ids = {str(row.id): str(uuid4()) for row in found}
    ids.update(row_ids)
    if check:
        await check_room(session, first_table, team_id, len(found), settings)
    people = {str(column.id) for column in columns if column.kind == "person"}
    now = datetime.now(UTC)
    if found:
        await session.execute(
            insert(TableRow),
            [
                {
                    "id": UUID(row_ids[str(row.id)]),
                    "table_id": UUID(ids[str(row.table_id)]),
                    "cells": remap_dict(
                        {key: value for key, value in row.cells.items() if key not in people},
                        ids,
                    ),
                    "position": row.position,
                    "created_at": now,
                    "updated_at": now,
                    "created_by": None,
                }
                for row in found
            ],
        )
    links = [column for column in columns if column.kind == "link"]
    if not links:
        return
    stored = list(
        await session.scalars(
            select(RowLink).where(RowLink.column_id.in_([column.id for column in links]))
        )
    )
    partner = {str(column.id): str(column.options["partner"]) for column in links}
    pairs: list[dict[str, Any]] = []
    for link in stored:
        here = ids[str(link.column_id)]
        there = ids[partner[str(link.column_id)]]
        row, target = ids[str(link.row_id)], ids[str(link.target_id)]
        # The side with the smaller column id holds the link, so it may change sides.
        if UUID(here) < UUID(there):
            pair = (here, row, target)
        else:
            pair = (there, target, row)
        pairs.append(
            {
                "column_id": UUID(pair[0]),
                "row_id": UUID(pair[1]),
                "target_id": UUID(pair[2]),
                "position": link.position,
            }
        )
    if pairs:
        await session.execute(insert(RowLink), pairs)
