"""Book templates: ours, a book made from each one, a team's own templates, and their copies."""

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select
from test_tables_books import column_named, first_table, ok, shown
from test_teams import Join, add, make_team, user_id

from app.config import Settings
from app.models import BookTable, File, RowComment, RowFile, RowLink, TableColumn, TableRow
from app.tables import books
from app.tables.samples import OURS

UUID_TEXT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
KEYS = [sample["key"] for sample in OURS]
NO_TEMPLATE = "That template does not exist."
NO_ROOM = "A free team holds 4 rows in all its books. Upgrade to Pro, or delete rows."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def plain_book(client: AsyncClient, team: str, title: str = "Plan") -> str:
    response = await ok(
        client.post(f"/api/teams/{team}/books", json={"title": title, "colour": "blue"})
    )
    return str(response.json()["id"])


async def make_from(
    client: AsyncClient, team: str, template: str, title: str = "Plan"
) -> dict[str, Any]:
    """A book made from a template, shown as the book page shows it."""
    body = {"title": title, "colour": "blue", "template": template}
    made = await ok(client.post(f"/api/teams/{team}/books", json=body))
    return await shown(client, made.json()["id"])


async def keep(client: AsyncClient, book: str, rows: bool | None = None) -> str:
    """Keeps a book as a template and returns the template's id."""
    if rows is None:
        response = await ok(client.post(f"/api/books/{book}/template"))
    else:
        response = await ok(client.post(f"/api/books/{book}/template", json={"rows": rows}))
    return str(response.json()["id"])


def own_ids(tables: list[dict[str, Any]]) -> set[str]:
    """The ids of the tables, columns, views and choices of a book's tables."""
    found = {table["id"] for table in tables}
    for table in tables:
        found |= {column["id"] for column in table["columns"]}
        found |= {view["id"] for view in table["views"]}
        for column in table["columns"]:
            found |= {choice["id"] for choice in column["options"].get("choices", [])}
    return found


def ids_in(value: object) -> set[str]:
    return set(UUID_TEXT.findall(json.dumps(value)))


async def links_in(app: FastAPI, book: str) -> int:
    async with app.state.sessions() as session:
        found = await session.scalar(
            select(func.count())
            .select_from(RowLink)
            .join(TableColumn, TableColumn.id == RowLink.column_id)
            .join(BookTable, BookTable.id == TableColumn.table_id)
            .where(BookTable.book_id == book)
        )
    return int(found or 0)


async def test_the_six_templates_are_listed_for_anyone_who_can_view(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    listed = (await ok(ada.get(f"/api/teams/{team}/book-templates"))).json()
    assert [item["key"] for item in listed["ours"]] == KEYS
    assert all(item["title"] and item["about"] for item in listed["ours"])
    assert listed["team"] == []


async def test_templates_are_refused_to_outsiders_and_unknown_teams(join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    assert (await bob.get(f"/api/teams/{team}/book-templates")).status_code == 404
    assert (await ada.get(f"/api/teams/{UUID(int=0)}/book-templates")).status_code == 404


@pytest.mark.parametrize("key", KEYS)
async def test_each_of_ours_makes_a_book_as_its_sample_says(join: Join, key: str) -> None:
    sample = next(row for row in OURS if row["key"] == key)
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_from(ada, team, key)
    assert book["colour"] == "blue"
    assert [table["title"] for table in book["tables"]] == [t["title"] for t in sample["tables"]]
    for table, spec in zip(book["tables"], sample["tables"], strict=True):
        titles = {column["title"] for column in table["columns"]}
        assert {column["title"] for column in spec["columns"]} <= titles
        assert len(table["views"]) == len(spec["views"]) + 1
        assert 3 <= table["rows"] <= 6
    for form in sample["forms"]:
        table = next(t for t in book["tables"] if t["title"] == form["table"])
        listed = (await ok(ada.get(f"/api/tables/{table['id']}/forms"))).json()
        assert [(f["title"], f["shared"], len(f["fields"])) for f in listed] == [
            (form["title"], False, len(form["fields"]))
        ]


async def test_example_dates_are_relative_to_the_day_the_book_is_made(
    join: Join, app: FastAPI
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_from(ada, team, "events")
    table = book["tables"][0]["id"]
    date_column = await column_named(app, table, "Date")
    async with app.state.sessions() as session:
        cells = list(
            await session.scalars(select(TableRow.cells).where(TableRow.table_id == table))
        )
    today = datetime.now(UTC).date()
    expected = sorted((today + timedelta(days=days)).isoformat() for days in (30, 60, -120))
    assert sorted(cell[date_column] for cell in cells) == expected


async def test_a_book_made_from_an_unknown_template_is_refused(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    for template in ("nope", str(UUID(int=0))):
        body = {"title": "Plan", "colour": "blue", "template": template}
        response = await ada.post(f"/api/teams/{team}/books", json=body)
        assert (response.status_code, response.json()) == (422, {"detail": NO_TEMPLATE})


async def test_a_template_of_another_team_is_refused(join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    ada_team = await make_team(ada, "Crew")
    bob_team = await make_team(bob, "Other")
    template = await keep(ada, await plain_book(ada, ada_team))
    body = {"title": "Plan", "colour": "blue", "template": template}
    response = await bob.post(f"/api/teams/{bob_team}/books", json=body)
    assert (response.status_code, response.json()) == (422, {"detail": NO_TEMPLATE})


@pytest.mark.parametrize(
    ("who", "status"),
    [("owner", 201), ("member", 201), ("viewer", 403), ("outsider", 404)],
)
async def test_keeping_a_template_needs_a_member(
    join: Join, app: FastAPI, who: str, status: int
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await plain_book(ada, team)
    client = ada if who == "owner" else await join(who)
    if who in ("member", "viewer"):
        await add(app, team, who, who)
    response = await client.post(f"/api/books/{book}/template")
    assert response.status_code == status


async def test_a_kept_template_is_listed_left_out_of_books_and_copied_without_rows(
    join: Join,
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = (await make_from(ada, team, "stock-list"))["id"]
    template = await keep(ada, book)
    listed = (await ok(ada.get(f"/api/teams/{team}/book-templates"))).json()
    assert [item["id"] for item in listed["team"]] == [template]
    books_listed = (await ok(ada.get(f"/api/teams/{team}/books"))).json()
    assert [item["id"] for item in books_listed] == [book]
    source = await shown(ada, book)
    copied = await make_from(ada, team, template, "Copy")
    assert [t["title"] for t in copied["tables"]] == [t["title"] for t in source["tables"]]
    assert [len(t["views"]) for t in copied["tables"]] == [
        len(t["views"]) for t in source["tables"]
    ]
    assert all(table["rows"] == 0 for table in copied["tables"])


async def test_a_template_kept_with_rows_keeps_them_and_their_links(
    join: Join, app: FastAPI
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = (await make_from(ada, team, "clients"))["id"]
    template = await keep(ada, book, rows=True)
    source = await shown(ada, book)
    copied = await make_from(ada, team, template, "Copy")
    assert [t["rows"] for t in copied["tables"]] == [t["rows"] for t in source["tables"]]
    assert sum(t["rows"] for t in copied["tables"]) > 0
    copied_links = await links_in(app, copied["id"])
    assert copied_links == await links_in(app, book)
    assert copied_links > 0


@pytest.mark.parametrize("key", KEYS)
async def test_a_copy_refers_only_to_its_own_ids(join: Join, key: str) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    source = await make_from(ada, team, key)
    template = await keep(ada, source["id"], rows=True)
    copied = await make_from(ada, team, template, "Copy")
    assert ids_in(source["tables"]) and ids_in(copied["tables"])
    assert not ids_in(source["tables"]) & ids_in(copied["tables"])
    assert ids_in(copied["tables"]) <= own_ids(copied["tables"])


async def test_a_copy_takes_no_people_and_no_row_authors(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await plain_book(ada, team)
    table = await first_table(app, book)
    person = (
        await ok(
            ada.post(
                f"/api/tables/{table}/columns",
                json={"title": "Owner", "kind": "person", "options": {}},
            )
        )
    ).json()["id"]
    me = str(await user_id(app, "ada"))
    await ok(ada.post(f"/api/tables/{table}/rows", json={"rows": [{"cells": {person: me}}]}))
    template = await keep(ada, book, rows=True)
    copied = await make_from(ada, team, template, "Copy")
    copy_table = copied["tables"][0]["id"]
    async with app.state.sessions() as session:
        cells = list(
            await session.scalars(select(TableRow.cells).where(TableRow.table_id == copy_table))
        )
        authors = list(
            await session.scalars(
                select(TableRow.created_by).where(TableRow.table_id == copy_table)
            )
        )
    assert cells and me not in json.dumps(cells)
    assert authors == [None] * len(authors)


async def test_a_book_with_no_tables_is_kept_and_copied_as_an_empty_book(
    join: Join, app: FastAPI
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await plain_book(ada, team)
    table = await first_table(app, book)
    await ok(ada.delete(f"/api/tables/{table}"))
    template = await keep(ada, book, rows=True)
    assert (await make_from(ada, team, template, "Copy"))["tables"] == []


async def test_a_team_holds_a_limited_number_of_templates(
    join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(books, "TEMPLATES_PER_TEAM", 2)
    ada = await join("ada")
    team = await make_team(ada)
    book = await plain_book(ada, team)
    await keep(ada, book)
    await keep(ada, book)
    response = await ada.post(f"/api/books/{book}/template")
    assert (response.status_code, response.json()) == (
        409,
        {"detail": "A team holds 2 templates. Delete some first."},
    )


async def test_templates_do_not_count_against_the_book_limit(
    join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(books, "BOOKS_PER_TEAM", 2)
    ada = await join("ada")
    team = await make_team(ada)
    book = await plain_book(ada, team)
    await keep(ada, book)
    await plain_book(ada, team, "Second")
    response = await ada.post(f"/api/teams/{team}/books", json={"title": "Third", "colour": "blue"})
    assert response.status_code == 409


async def test_a_template_holds_rows_past_the_free_limit_and_does_not_use_it(
    join: Join, settings: Settings
) -> None:
    settings.free_team_rows = 4
    ada = await join("ada")
    team = await make_team(ada)
    book = await plain_book(ada, team)
    await keep(ada, book, rows=True)
    second = await shown(ada, await plain_book(ada, team, "Second"))
    assert [table["rows"] for table in second["tables"]] == [1]


async def test_a_copy_past_the_free_limit_is_refused(join: Join, settings: Settings) -> None:
    settings.free_team_rows = 4
    ada = await join("ada")
    team = await make_team(ada)
    book = await plain_book(ada, team)
    template = await keep(ada, book, rows=True)
    assert (await shown(ada, book))["tables"][0]["rows"] == 3
    body = {"title": "Plan", "colour": "blue", "template": template}
    response = await ada.post(f"/api/teams/{team}/books", json=body)
    assert (response.status_code, response.json()) == (409, {"detail": NO_ROOM})


async def test_one_of_ours_past_the_free_limit_is_refused(join: Join, settings: Settings) -> None:
    settings.free_team_rows = 4
    ada = await join("ada")
    team = await make_team(ada)
    body = {"title": "Plan", "colour": "blue", "template": "clients"}
    response = await ada.post(f"/api/teams/{team}/books", json=body)
    assert (response.status_code, response.json()) == (409, {"detail": NO_ROOM})


async def test_a_link_with_no_rows_to_copy_is_kept_as_a_link(
    join: Join, app: FastAPI, settings: Settings
) -> None:
    settings.free_team_rows = 0
    ada = await join("ada")
    team = await make_team(ada)
    book = await plain_book(ada, team)
    first = await first_table(app, book)
    second = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Other"}))).json()
    link = {"title": "Link", "kind": "link", "options": {"table": first}}
    await ok(ada.post(f"/api/tables/{second['id']}/columns", json=link))
    template = await keep(ada, book, rows=True)
    copied = await make_from(ada, team, template, "Copy")
    assert [table["rows"] for table in copied["tables"]] == [0, 0]
    assert await links_in(app, copied["id"]) == 0
    assert [column["kind"] for column in copied["tables"][1]["columns"]] == ["text", "link"]


async def counts_in(app: FastAPI, book: str) -> tuple[int, int]:
    """The comments and the file links of the rows of a book."""
    async with app.state.sessions() as session:
        comments = await session.scalar(
            select(func.count())
            .select_from(RowComment)
            .join(TableRow, TableRow.id == RowComment.row_id)
            .join(BookTable, BookTable.id == TableRow.table_id)
            .where(BookTable.book_id == book)
        )
        files = await session.scalar(
            select(func.count())
            .select_from(RowFile)
            .join(TableRow, TableRow.id == RowFile.row_id)
            .join(BookTable, BookTable.id == TableRow.table_id)
            .where(BookTable.book_id == book)
        )
    return int(comments or 0), int(files or 0)


async def row_ids(app: FastAPI, table: str) -> list[str]:
    async with app.state.sessions() as session:
        found = await session.scalars(select(TableRow.id).where(TableRow.table_id == table))
    return [str(item) for item in found]


async def test_a_copy_keeps_forms_and_takes_no_files_comments_history_or_links(
    join: Join, app: FastAPI
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    source = await make_from(ada, team, "events")
    tables = {table["title"]: table for table in source["tables"]}
    guests = tables["Guests"]["id"]
    [form] = (await ok(ada.get(f"/api/tables/{guests}/forms"))).json()
    await ok(ada.post(f"/api/forms/{form['id']}/share"))
    await ok(ada.post(f"/api/views/{tables['Events']['views'][0]['id']}/share"))
    guest = (await row_ids(app, guests))[0]
    await ok(ada.post(f"/api/rows/{guest}/comments", json={"text": "Hello"}))
    async with app.state.sessions.begin() as session:
        photo = TableColumn(
            id=uuid4(), table_id=UUID(guests), title="Photo", kind="file", options={}, position=9
        )
        picture = File(
            id=uuid4(),
            user_id=await user_id(app, "ada"),
            key="photo-1",
            name="photo.png",
            content_type="image/png",
            size=4,
            state="ready",
        )
        session.add_all([photo, picture])
        await session.flush()
        session.add(RowFile(column_id=photo.id, row_id=UUID(guest), file_id=picture.id))
    assert await counts_in(app, source["id"]) == (1, 1)
    template = await keep(ada, source["id"], rows=True)
    copied = await make_from(ada, team, template, "Copy")
    copy_tables = {table["title"]: table for table in copied["tables"]}
    [copy_form] = (await ok(ada.get(f"/api/tables/{copy_tables['Guests']['id']}/forms"))).json()
    assert (copy_form["title"], copy_form["shared"], len(copy_form["fields"])) == (
        "Sign up",
        False,
        3,
    )
    assert copy_tables["Events"]["views"][0]["shared"] is None
    for row in await row_ids(app, copy_tables["Guests"]["id"]):
        assert (await ok(ada.get(f"/api/rows/{row}/history"))).json() == []
    assert await counts_in(app, copied["id"]) == (0, 0)
