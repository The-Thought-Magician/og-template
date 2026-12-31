"""The public link of a form: who makes, replaces and stops it.

Only the hash of its token is kept.
"""

import hashlib
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from live_fake import Silent, use
from pydantic import SecretStr
from test_tables_books import column_named, first_table, make_book, ok
from test_tables_forms import ask, listed, make
from test_teams import Join, add, make_team, user_id

from app.config import Settings
from app.models import TableForm


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.form_key = SecretStr("forms test key")
    return settings


async def setup(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str, str, str]:
    """Ada's team, a book, its first table and a form on Notes. Returns her client, the team, the
    book, the table and the form."""
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    notes = await column_named(app, table, "Notes")
    form = await make(ada, table, [ask(notes)])
    return ada, team, book, table, form["id"]


def token_of(link: str) -> str:
    return link.split("#token=")[1]


async def share(ada: AsyncClient, form: str) -> str:
    return token_of((await ok(ada.post(f"/api/forms/{form}/share"))).json()["link"])


async def stored(app: FastAPI, form: str) -> TableForm | None:
    async with app.state.sessions() as session:
        return await session.get(TableForm, UUID(form))


async def show(client: AsyncClient, token: str) -> int:
    return (await client.post("/api/forms/show", json={"token": token})).status_code


async def test_an_owner_makes_a_link_and_only_the_hash_of_its_token_is_kept(
    join: Join, app: FastAPI
) -> None:
    ada, _, _, _, form = await setup(join, app)
    response = await ada.post(f"/api/forms/{form}/share")
    assert response.status_code == 201
    link = response.json()["link"]
    assert link.startswith("http://localhost:3000/form#token=")
    token = token_of(link)
    row = await stored(app, form)
    assert row is not None
    assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert row.token_hash != token


async def test_the_list_says_whether_a_form_is_shared(join: Join, app: FastAPI) -> None:
    ada, _, _, table, form = await setup(join, app)
    assert (await listed(ada, table))[0]["shared"] is False
    await share(ada, form)
    assert (await listed(ada, table))[0]["shared"] is True
    await ok(ada.delete(f"/api/forms/{form}/share"))
    assert (await listed(ada, table))[0]["shared"] is False


async def test_a_new_link_replaces_the_old_one(join: Join, app: FastAPI) -> None:
    ada, _, _, _, form = await setup(join, app)
    visitor = await join("visitor")
    old = await share(ada, form)
    new = await share(ada, form)
    assert old != new
    assert await show(visitor, old) == 404
    assert await show(visitor, new) == 200


async def test_a_stopped_link_answers_not_found(join: Join, app: FastAPI) -> None:
    ada, _, _, _, form = await setup(join, app)
    visitor = await join("visitor")
    token = await share(ada, form)
    assert await show(visitor, token) == 200
    await ok(ada.delete(f"/api/forms/{form}/share"))
    response = await visitor.post("/api/forms/show", json={"token": token})
    assert response.status_code == 404
    assert response.json()["detail"] == "That form does not exist."


async def test_stopping_a_form_with_no_link_is_still_no_content(join: Join, app: FastAPI) -> None:
    ada, _, _, _, form = await setup(join, app)
    await ok(ada.delete(f"/api/forms/{form}/share"))
    await ok(ada.delete(f"/api/forms/{form}/share"))
    row = await stored(app, form)
    assert row is not None
    assert row.token_hash is None


async def test_a_member_cannot_make_or_stop_a_link_and_an_outsider_is_not_found(
    join: Join, app: FastAPI
) -> None:
    ada, team, _, _, form = await setup(join, app)
    bob = await join("bob")
    await add(app, team, "bob", "member")
    outsider = await join("outsider")
    await share(ada, form)
    assert (await bob.post(f"/api/forms/{form}/share")).status_code == 403
    assert (await bob.delete(f"/api/forms/{form}/share")).status_code == 403
    assert (await outsider.post(f"/api/forms/{form}/share")).status_code == 404
    assert (await outsider.delete(f"/api/forms/{form}/share")).status_code == 404


async def test_a_link_change_tells_the_team_with_kind_book(join: Join, app: FastAPI) -> None:
    platform = use(app, Silent())
    ada, _, book, _, form = await setup(join, app)
    platform.sent.clear()
    await ok(ada.post(f"/api/forms/{form}/share"))
    await ok(ada.delete(f"/api/forms/{form}/share"))
    channel = f"private-user-{await user_id(app, 'ada')}"
    message = (channel, "changed", {"kind": "book", "id": book})
    assert platform.sent == [message, message]
