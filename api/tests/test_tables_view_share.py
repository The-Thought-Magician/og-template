"""Public links of a view: who may make and stop one, what the link keeps, and that only the hash
of its token is stored."""

import hashlib
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from live_fake import Silent, use
from test_tables_books import (
    column_named,
    column_named_or_new,
    first_table,
    make_book,
    ok,
    shown,
)
from test_teams import Join, add, make_team, user_id

from app.config import Settings
from app.models import ViewLink


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def setup(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str, str, str]:
    """Ada's team, a book and its first table. Returns her client, the team, the book, the table
    and the table's grid view."""
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    view = str((await shown(ada, book))["tables"][0]["views"][0]["id"])
    return ada, team, book, table, view


async def stored(app: FastAPI, view: str) -> ViewLink | None:
    async with app.state.sessions() as session:
        return await session.get(ViewLink, UUID(view))


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def token_of(link: str) -> str:
    return link.split("#token=")[1]


async def share(ada: AsyncClient, view: str) -> str:
    return token_of((await ok(ada.post(f"/api/views/{view}/share"))).json()["link"])


async def hide(ada: AsyncClient, view: str, column: str) -> None:
    await ok(ada.post(f"/api/views/{view}", json={"options": {"hidden": [column]}}))


async def test_an_owner_makes_a_link_and_only_its_hash_is_kept(app: FastAPI, join: Join) -> None:
    ada, _, _, _, view = await setup(join, app)
    response = await ok(ada.post(f"/api/views/{view}/share"))
    assert response.status_code == 201
    link = response.json()["link"]
    assert link.startswith("http://localhost:3000/shared/view#token=")
    row = await stored(app, view)
    assert row is not None
    assert row.token_hash == digest(token_of(link))
    assert row.token_hash != token_of(link)


async def test_the_link_keeps_the_columns_the_view_shows_when_it_is_made(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, view = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    status = await column_named(app, table, "Status")
    name = await column_named(app, table, "Name")
    secret = await column_named_or_new(ada, table, "Secret", "text")
    await hide(ada, view, secret)
    await share(ada, view)
    row = await stored(app, view)
    assert row is not None
    assert row.columns == [name, notes, status]


async def test_a_column_added_later_is_not_in_the_link(app: FastAPI, join: Join) -> None:
    ada, _, _, table, view = await setup(join, app)
    await share(ada, view)
    later = await column_named_or_new(ada, table, "Later", "text")
    row = await stored(app, view)
    assert row is not None
    assert later not in row.columns


async def test_a_new_link_replaces_the_old_one_and_its_columns(app: FastAPI, join: Join) -> None:
    ada, _, _, table, view = await setup(join, app)
    first = await share(ada, view)
    secret = await column_named_or_new(ada, table, "Secret", "text")
    await hide(ada, view, secret)
    second = await share(ada, view)
    assert first != second
    row = await stored(app, view)
    assert row is not None
    assert row.token_hash == digest(second)
    assert secret not in row.columns


async def test_stopping_a_link_removes_it_and_stopping_again_is_fine(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, _, view = await setup(join, app)
    await share(ada, view)
    await ok(ada.delete(f"/api/views/{view}/share"))
    assert await stored(app, view) is None
    await ok(ada.delete(f"/api/views/{view}/share"))
    assert await stored(app, view) is None


async def test_only_an_owner_makes_or_stops_a_link(app: FastAPI, join: Join) -> None:
    ada, team, _, _, view = await setup(join, app)
    member = await join("member")
    await add(app, team, "member", "member")
    viewer = await join("viewer")
    await add(app, team, "viewer", "viewer")
    outsider = await join("outsider")
    for method in ("POST", "DELETE"):
        for who, code in ((member, 403), (viewer, 403), (outsider, 404)):
            response = await who.request(method, f"/api/views/{view}/share")
            assert response.status_code == code, response.text
        unknown = await ada.request(method, f"/api/views/{uuid4()}/share")
        assert unknown.status_code == 404
    assert await stored(app, view) is None


async def test_a_link_change_tells_the_team_with_kind_book(app: FastAPI, join: Join) -> None:
    platform = use(app, Silent())
    ada, _, book, _, view = await setup(join, app)
    platform.sent.clear()
    await ok(ada.post(f"/api/views/{view}/share"))
    channel = f"private-user-{await user_id(app, 'ada')}"
    assert platform.sent == [(channel, "changed", {"kind": "book", "id": book})]
    platform.sent.clear()
    await ok(ada.delete(f"/api/views/{view}/share"))
    assert platform.sent == [(channel, "changed", {"kind": "book", "id": book})]


async def choose(client: AsyncClient, view: str, columns: list[str]) -> Response:
    return await client.post(f"/api/views/{view}/share/columns", json={"columns": columns})


async def test_the_owner_chooses_the_columns_of_the_link_in_their_order(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, view = await setup(join, app)
    name = await column_named(app, table, "Name")
    status = await column_named(app, table, "Status")
    await share(ada, view)
    response = await choose(ada, view, [status, name])
    assert response.status_code == 204
    row = await stored(app, view)
    assert row is not None
    assert row.columns == [status, name]
    await choose(ada, view, [])
    row = await stored(app, view)
    assert row is not None
    assert row.columns == []


async def test_columns_can_only_be_chosen_for_a_shared_view(app: FastAPI, join: Join) -> None:
    ada, _, _, table, view = await setup(join, app)
    name = await column_named(app, table, "Name")
    response = await choose(ada, view, [name])
    assert response.status_code == 409


async def test_the_chosen_columns_must_be_of_the_table_once_each(app: FastAPI, join: Join) -> None:
    ada, _, book, table, view = await setup(join, app)
    name = await column_named(app, table, "Name")
    await share(ada, view)
    other = str(
        (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Other"}))).json()["id"]
    )
    elsewhere = await column_named(app, other, "Name")
    for columns in ([elsewhere], [str(uuid4())], [name, name], [name] * 101):
        response = await choose(ada, view, columns)
        assert response.status_code == 422, response.text


async def test_only_an_owner_chooses_the_columns(app: FastAPI, join: Join) -> None:
    ada, team, _, table, view = await setup(join, app)
    name = await column_named(app, table, "Name")
    await share(ada, view)
    member = await join("member")
    await add(app, team, "member", "member")
    viewer = await join("viewer")
    await add(app, team, "viewer", "viewer")
    outsider = await join("outsider")
    for who, code in ((member, 403), (viewer, 403), (outsider, 404), (ada, 204)):
        response = await choose(who, view, [name])
        assert response.status_code == code, response.text
    unknown = await choose(ada, str(uuid4()), [name])
    assert unknown.status_code == 404


async def test_the_book_page_tells_everyone_which_view_is_public_and_its_columns(
    app: FastAPI, join: Join
) -> None:
    ada, team, book, table, view = await setup(join, app)
    member = await join("member")
    await add(app, team, "member", "member")
    name = await column_named(app, table, "Name")
    notes = await column_named(app, table, "Notes")
    status = await column_named(app, table, "Status")

    async def listed(client: AsyncClient) -> list[str] | None:
        return (await shown(client, book))["tables"][0]["views"][0]["shared"]

    assert await listed(member) is None
    await share(ada, view)
    assert await listed(member) == [name, notes, status]
    await ok(ada.delete(f"/api/views/{view}/share"))
    assert await listed(ada) is None
