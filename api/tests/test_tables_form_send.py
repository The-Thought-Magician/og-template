"""Forms answered without an account: what a visitor sees, what an answer keeps, each limit, and the
one sentence every refused answer gives."""

from datetime import date, timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from live_fake import Silent, use
from pydantic import SecretStr
from sqlalchemy import Row, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_tables_books import column_named, column_named_or_new, first_table, make_book, ok
from test_tables_forms import ask, make
from test_teams import Join, make_team, user_id

from app.config import Settings
from app.models import FormSend, TableForm, TableRow
from app.tables import form_send, rows
from app.tables.form_rules import FULL
from app.tables.form_send import address_hash
from app.usage import today

NO_FORM = "That form does not exist."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.form_key = SecretStr("forms test key")
    return settings


async def setup(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str, str]:
    """Ada's team, a book and its first table.

    Returns her client and the ids of the team, the book and the table.
    """
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    return ada, team, book, await first_table(app, book)


async def token_for(ada: AsyncClient, form: str) -> str:
    link = (await ok(ada.post(f"/api/forms/{form}/share"))).json()["link"]
    return link.split("#token=")[1]


async def show(client: AsyncClient, token: str) -> Response:
    return await client.post("/api/forms/show", json={"token": token})


async def send(
    client: AsyncClient, token: str, cells: dict[str, Any] | None = None, trap: str | None = None
) -> Response:
    body: dict[str, Any] = {"token": token, "cells": cells or {}}
    if trap is not None:
        body["trap"] = trap
    return await client.post("/api/forms/send", json=body)


async def rows_of(app: FastAPI, table: str) -> list[TableRow]:
    async with app.state.sessions() as session:
        return list(await session.scalars(select(TableRow).where(TableRow.table_id == table)))


async def sends_of(app: FastAPI, form: str) -> list[FormSend]:
    async with app.state.sessions() as session:
        return list(await session.scalars(select(FormSend).where(FormSend.form_id == UUID(form))))


async def test_a_visitor_sees_the_title_about_and_fields_only(
    join: Join, app: FastAPI, client: AsyncClient
) -> None:
    ada, _, book, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    notes = await column_named(app, table, "Notes")
    status = await column_named(app, table, "Status")
    form = await make(
        ada,
        table,
        [
            ask(name, "Your name", required=True, help="First and last"),
            ask(notes, "Notes"),
            ask(status, "Status"),
        ],
        about="About us",
    )
    token = await token_for(ada, form["id"])

    response = await show(client, token)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    shown = response.json()
    assert set(shown) == {"title", "about", "fields"}
    assert shown["title"] == "Join"
    assert shown["about"] == "About us"
    first, second, third = shown["fields"]
    assert first == {
        "id": name,
        "kind": "text",
        "label": "Your name",
        "help": "First and last",
        "required": True,
        "choices": [],
    }
    assert second["kind"] == "long_text"
    assert second["help"] == ""
    assert second["required"] is False
    assert second["choices"] == []
    assert third["kind"] == "choice"
    assert [choice["name"] for choice in third["choices"]] == ["To do", "Doing", "Done"]
    assert set(third["choices"][0]) == {"id", "name"}
    assert book not in response.text
    assert table not in response.text
    assert "ada@example.com" not in response.text


async def test_a_closed_removed_or_archived_form_and_an_unknown_link_answer_the_same(
    join: Join, app: FastAPI, client: AsyncClient
) -> None:
    ada, _, book, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    form = (await make(ada, table, [ask(notes)]))["id"]
    token = await token_for(ada, form)
    assert (await show(client, token)).status_code == 200

    await ok(ada.post(f"/api/forms/{form}", json={"open": False}))
    closed = await show(client, token)
    closed_send = await send(client, token, {notes: "x"})
    unknown = await show(client, "not-a-real-link")
    unknown_send = await send(client, "not-a-real-link", {})
    for response in (closed, closed_send, unknown, unknown_send):
        assert response.status_code == 404
        assert response.json()["detail"] == NO_FORM
    assert closed.headers["cache-control"] == "no-store"

    await ok(ada.post(f"/api/forms/{form}", json={"open": True}))
    assert (await show(client, token)).status_code == 200

    await ok(ada.post(f"/api/books/{book}", json={"archived": True}))
    archived = await show(client, token)
    assert archived.status_code == 404
    assert archived.json() == closed.json()
    assert (await send(client, token, {notes: "x"})).status_code == 404
    await ok(ada.post(f"/api/books/{book}", json={"archived": False}))

    await ok(ada.delete(f"/api/forms/{form}"))
    removed = await show(client, token)
    assert removed.status_code == 404
    assert removed.json() == closed.json()


async def test_an_answer_adds_one_row_with_no_person_and_says_thanks(
    join: Join, app: FastAPI, client: AsyncClient
) -> None:
    ada, _, _, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    notes = await column_named(app, table, "Notes")
    form = await make(
        ada, table, [ask(name, "Name", required=True), ask(notes, "Notes")], thanks="Ta"
    )
    token = await token_for(ada, form["id"])
    before = len(await rows_of(app, table))

    response = await send(client, token, {name: "Ada", notes: "Hello"})

    assert response.status_code == 201
    assert response.json() == {"thanks": "Ta"}
    assert response.headers["cache-control"] == "no-store"
    rows = await rows_of(app, table)
    assert len(rows) == before + 1
    added = [row for row in rows if row.cells.get(name) == "Ada"]
    assert len(added) == 1
    assert added[0].cells == {name: "Ada", notes: "Hello"}
    assert added[0].created_by is None


async def test_an_empty_value_is_not_stored(join: Join, app: FastAPI, client: AsyncClient) -> None:
    ada, _, _, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    notes = await column_named(app, table, "Notes")
    form = await make(ada, table, [ask(name), ask(notes)])
    token = await token_for(ada, form["id"])

    assert (await send(client, token, {name: "Bo", notes: None})).status_code == 201

    added = [row for row in await rows_of(app, table) if row.cells.get(name) == "Bo"]
    assert added[0].cells == {name: "Bo"}


async def test_a_filled_trap_says_thanks_and_keeps_nothing(
    join: Join, app: FastAPI, client: AsyncClient
) -> None:
    ada, _, _, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    form = await make(ada, table, [ask(name)], thanks="Ta")
    token = await token_for(ada, form["id"])
    before = len(await rows_of(app, table))

    response = await send(client, token, {name: "Spam"}, trap="gotcha")

    assert response.status_code == 201
    assert response.json() == {"thanks": "Ta"}
    assert len(await rows_of(app, table)) == before
    assert await sends_of(app, form["id"]) == []
    assert (await send(client, "not-a-real-link", {}, trap="gotcha")).status_code == 404
    empty = await send(client, token, {name: "Real"}, trap="")
    assert empty.status_code == 201
    assert len(await rows_of(app, table)) == before + 1


async def test_each_answer_is_checked_like_a_member_cell_with_the_label(
    join: Join, app: FastAPI, client: AsyncClient
) -> None:
    ada, _, _, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    status = await column_named(app, table, "Status")
    age = await column_named_or_new(ada, table, "Age", "number")
    done = await column_named_or_new(ada, table, "Done", "checkbox")
    form = await make(
        ada,
        table,
        [
            ask(name, "Your name", required=True),
            ask(age, "Your age"),
            ask(done, "Agree", required=True),
        ],
    )
    token = await token_for(ada, form["id"])
    cases = [
        ({}, "Your name is required."),
        ({name: "   ", done: True}, "Your name is required."),
        ({name: "Ada", age: "abc", done: True}, "Your age: "),
        ({name: "Ada", done: True, status: "Doing"}, "Pick a field of this form."),
        ({name: "Ada"}, "Agree is required."),
        ({name: "Ada", done: False}, "Agree is required."),
        ({name: "Ada", done: True, "nope": "x"}, "Pick a field of this form."),
    ]
    for cells, message in cases:
        response = await send(client, token, cells)
        assert response.status_code == 422, cells
        assert response.json()["detail"].startswith(message), cells
    assert await sends_of(app, form["id"]) == []

    accepted = await send(client, token, {name: "Ada", age: 12, done: True})
    assert accepted.status_code == 201


async def test_a_choice_answer_takes_the_id_of_one_of_its_choices(
    join: Join, app: FastAPI, client: AsyncClient
) -> None:
    ada, _, _, table = await setup(join, app)
    status = await column_named(app, table, "Status")
    form = await make(ada, table, [ask(status, "Status", required=True)])
    token = await token_for(ada, form["id"])
    choices = (await show(client, token)).json()["fields"][0]["choices"]
    doing = next(choice["id"] for choice in choices if choice["name"] == "Doing")

    assert (await send(client, token, {status: doing})).status_code == 201
    refused = await send(client, token, {status: "not a choice"})
    assert refused.status_code == 422
    assert refused.json()["detail"].startswith("Status: ")


async def test_an_email_gets_a_few_answers_a_day_and_its_case_is_ignored(
    join: Join, app: FastAPI, client: AsyncClient, settings: Settings
) -> None:
    ada, _, _, table = await setup(join, app)
    email = await column_named_or_new(ada, table, "Email", "email")
    notes = await column_named(app, table, "Notes")
    form = await make(ada, table, [ask(email, "Email"), ask(notes, "Notes")])
    token = await token_for(ada, form["id"])
    settings.form_answers_a_day = 2

    assert (await send(client, token, {email: "ana@example.com"})).status_code == 201
    assert (
        await send(client, token, {email: "ana@example.com", notes: "again"})
    ).status_code == 201
    third = await send(client, token, {email: "ANA@example.com"})
    assert third.status_code == 429
    assert third.json()["detail"] == FULL
    assert (await send(client, token, {email: "bo@example.com"})).status_code == 201
    assert (await send(client, token, {notes: "no email"})).status_code == 201
    assert (await send(client, token, {notes: "no email again"})).status_code == 201

    counts = {row.address_hash: row.count for row in await sends_of(app, form["id"])}
    assert counts[address_hash(settings, today(), "ana@example.com")] == 2
    assert counts[address_hash(settings, today(), "bo@example.com")] == 1
    assert counts[address_hash(settings, today(), None)] == 2


async def test_the_first_email_given_is_the_address_of_the_answer(
    join: Join, app: FastAPI, client: AsyncClient, settings: Settings
) -> None:
    ada, _, _, table = await setup(join, app)
    work = await column_named_or_new(ada, table, "Work email", "email")
    home = await column_named_or_new(ada, table, "Home email", "email")
    form = await make(ada, table, [ask(work, "Work"), ask(home, "Home")])
    token = await token_for(ada, form["id"])

    both = await send(client, token, {work: "w@example.com", home: "h@example.com"})
    only_home = await send(client, token, {home: "h@example.com"})

    assert both.status_code == 201
    assert only_home.status_code == 201
    counts = {row.address_hash: row.count for row in await sends_of(app, form["id"])}
    assert counts[address_hash(settings, today(), "w@example.com")] == 1
    assert counts[address_hash(settings, today(), "h@example.com")] == 1


async def test_a_form_daily_limit_caps_every_answer_of_the_day(
    join: Join, app: FastAPI, client: AsyncClient
) -> None:
    ada, _, _, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    form = await make(ada, table, [ask(name)])
    token = await token_for(ada, form["id"])
    await ok(ada.post(f"/api/forms/{form['id']}/limit", json={"daily_limit": 1}))

    assert (await send(client, token, {name: "One"})).status_code == 201
    second = await send(client, token, {name: "Two"})
    assert second.status_code == 409
    assert second.json()["detail"] == FULL

    no_answers_today = await make(ada, table, [ask(name)])
    await ok(ada.post(f"/api/forms/{no_answers_today['id']}/limit", json={"daily_limit": 0}))
    zero_token = await token_for(ada, no_answers_today["id"])
    refused = await send(client, zero_token, {name: "Never"})
    assert refused.status_code == 409
    assert refused.json()["detail"] == FULL


async def test_a_full_free_team_takes_no_answer_and_says_nothing_of_the_limit(
    join: Join, app: FastAPI, client: AsyncClient, settings: Settings
) -> None:
    ada, _, _, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    form = await make(ada, table, [ask(name)])
    token = await token_for(ada, form["id"])
    settings.free_team_rows = 3
    before = len(await rows_of(app, table))

    response = await send(client, token, {name: "Late"})

    assert response.status_code == 409
    assert response.json()["detail"] == FULL
    assert len(await rows_of(app, table)) == before


async def test_a_form_closed_while_an_answer_waited_is_not_found_and_keeps_nothing(
    join: Join, app: FastAPI, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada, _, _, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    form = await make(ada, table, [ask(name)])
    token = await token_for(ada, form["id"])
    real = form_send.reach
    reads: list[str] = []

    async def closed_after_the_first_read(
        session: AsyncSession, link: str
    ) -> Row[tuple[TableForm, UUID, UUID]] | None:
        reads.append(link)
        return await real(session, link) if len(reads) == 1 else None

    monkeypatch.setattr(form_send, "reach", closed_after_the_first_read)
    before = len(await rows_of(app, table))

    response = await send(client, token, {name: "Late"})

    assert response.status_code == 404
    assert response.json()["detail"] == NO_FORM
    assert len(reads) == 2
    assert len(await rows_of(app, table)) == before


async def test_answers_of_days_before_yesterday_are_deleted_on_the_next_answer(
    join: Join, app: FastAPI, client: AsyncClient
) -> None:
    ada, _, _, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    form = await make(ada, table, [ask(name)])
    token = await token_for(ada, form["id"])
    form_id = UUID(form["id"])
    async with app.state.sessions.begin() as session:
        session.add(
            FormSend(
                form_id=form_id,
                day=today() - timedelta(days=2),
                address_hash="long ago",
                count=4,
            )
        )
        session.add(
            FormSend(
                form_id=form_id,
                day=today() - timedelta(days=1),
                address_hash="yesterday",
                count=1,
            )
        )

    assert (await send(client, token, {name: "Now"})).status_code == 201

    kept = {(row.day, row.address_hash) for row in await sends_of(app, form["id"])}
    assert (today() - timedelta(days=2), "long ago") not in kept
    assert (today() - timedelta(days=1), "yesterday") in kept
    assert any(day == today() for day, _ in kept)


async def test_a_full_table_takes_no_answer_either(
    join: Join, app: FastAPI, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada, _, _, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    form = await make(ada, table, [ask(name)])
    token = await token_for(ada, form["id"])
    # The first table holds three rows: a table of three is full.
    monkeypatch.setattr(rows, "ROWS_PER_TABLE", 3)

    response = await send(client, token, {name: "Late"})

    assert response.status_code == 409
    assert response.json()["detail"] == FULL


async def test_an_answer_tells_the_team_with_kind_book(
    join: Join, app: FastAPI, client: AsyncClient
) -> None:
    platform = use(app, Silent())
    ada, _, book, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    form = await make(ada, table, [ask(name)])
    token = await token_for(ada, form["id"])
    platform.sent.clear()

    assert (await send(client, token, {name: "Live"})).status_code == 201

    channel = f"private-user-{await user_id(app, 'ada')}"
    assert platform.sent == [(channel, "changed", {"kind": "book", "id": book})]


async def test_a_trap_tells_nobody(join: Join, app: FastAPI, client: AsyncClient) -> None:
    platform = use(app, Silent())
    ada, _, _, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    form = await make(ada, table, [ask(name)])
    token = await token_for(ada, form["id"])
    platform.sent.clear()

    assert (await send(client, token, {name: "Spam"}, trap="x")).status_code == 201

    assert platform.sent == []


async def test_a_public_route_from_another_site_is_refused(
    join: Join, app: FastAPI, client: AsyncClient
) -> None:
    ada, _, _, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    form = await make(ada, table, [ask(name)])
    token = await token_for(ada, form["id"])
    elsewhere = {"origin": "https://elsewhere.example"}

    shown = await client.post("/api/forms/show", json={"token": token}, headers=elsewhere)
    answered = await client.post(
        "/api/forms/send", json={"token": token, "cells": {}}, headers=elsewhere
    )

    assert shown.status_code == 403
    assert answered.status_code == 403


def test_the_address_is_a_keyed_hash_of_the_day_and_the_lowered_address(
    settings: Settings,
) -> None:
    day = date(2026, 12, 31)
    hashed = address_hash(settings, day, "Ana@Example.com")
    assert hashed == address_hash(settings, day, "ana@example.com")
    assert len(hashed) == 64
    assert "ana@example.com" not in hashed
    assert hashed != address_hash(settings, date(2027, 1, 1), "ana@example.com")
    assert hashed != address_hash(settings, day, None)
    other = settings.model_copy(update={"form_key": SecretStr("another key")})
    assert hashed != address_hash(other, day, "ana@example.com")
