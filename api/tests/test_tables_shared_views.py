"""Public views: what a link shows to someone with no account, what it keeps from them, and what
answers 404."""

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import func, select, update
from test_files import FakeStorage, use_rustfs
from test_tables_books import (
    column_named,
    column_named_or_new,
    first_table,
    make_book,
    ok,
    shown,
)
from test_tables_view_share import choose, share
from test_tables_views import add_view
from test_teams import Join, add, make_team, user_id

from app.config import Settings
from app.models import TableRow, User

NO_VIEW = "That view does not exist."


@pytest.fixture
def settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    use_rustfs(monkeypatch)
    settings.tables_enabled = True
    settings.storage_provider = "rustfs"
    return settings


@pytest.fixture(autouse=True)
def storage(app: FastAPI) -> FakeStorage:
    app.state.storage = FakeStorage()
    return app.state.storage


async def start(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str, str]:
    """Ada's book with its first table (Name, Notes, Status) and that table's grid view. Returns
    her client, the book, the table and the view."""
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    view = str((await shown(ada, book))["tables"][0]["views"][0]["id"])
    return ada, book, table, view


async def put_rows(app: FastAPI, table: str, cells: list[dict[str, Any]]) -> None:
    """One row for each cells dict, after the table's own rows, written to the database."""
    async with app.state.sessions.begin() as session:
        last = await session.scalar(
            select(func.max(TableRow.position)).where(TableRow.table_id == table)
        )
        for place, held in enumerate(cells, (last or 0) + 1):
            session.add(TableRow(table_id=table, position=place, cells=held))


async def set_name(app: FastAPI, person: str, shown_name: str) -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(User).where(User.email == f"{person}@example.com").values(name=shown_name)
        )


async def read(
    client: AsyncClient, token: str, search: str | None = None, after: object = None
) -> Response:
    body: dict[str, object] = {"token": token}
    if search is not None:
        body["search"] = search
    if after is not None:
        body["after"] = after
    return await client.post("/api/shared/view", json=body)


async def row_ids(client: AsyncClient, table: str) -> list[str]:
    response = await ok(client.post(f"/api/tables/{table}/query", json={}))
    return [row["id"] for row in response.json()["rows"]]


async def test_a_link_shows_its_columns_and_rows_with_no_account(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, _, table, view = await start(join, app)
    name = await column_named(app, table, "Name")
    notes = await column_named(app, table, "Notes")
    status = await column_named(app, table, "Status")
    token = await share(ada, view)
    await put_rows(app, table, [{name: "Ada"}, {name: "Bob", notes: "hello"}])
    response = await read(client, token)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["title"] == "Grid"
    assert body["kind"] == "grid"
    assert [column["id"] for column in body["columns"]] == [name, notes, status]
    # The three empty rows that a new book starts with come first.
    assert [row["cells"][name] for row in body["rows"]] == [None, None, None, "Ada", "Bob"]
    assert set(body["rows"][0]["cells"]) == {name, notes, status}
    assert body["next"] is None
    assert body["summary"] is None
    assert str(await user_id(app, "ada")) not in response.text
    assert "@" not in response.text


async def test_a_column_not_shared_stays_private(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, _, table, view = await start(join, app)
    name = await column_named(app, table, "Name")
    token = await share(ada, view)
    # A column added after the link is made is not public: the link keeps the columns it had.
    secret = await column_named_or_new(ada, table, "Secret", "text")
    await put_rows(app, table, [{name: "Ada", secret: "vault-value"}])
    response = await read(client, token)
    assert secret not in response.text
    assert "vault-value" not in response.text
    assert [column["id"] for column in response.json()["columns"]][0] == name


async def test_the_options_keep_nothing_about_a_private_column(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, _, table, view = await start(join, app)
    name = await column_named(app, table, "Name")
    status = await column_named(app, table, "Status")
    secret = await column_named_or_new(ada, table, "Secret", "text")
    token = await share(ada, view)
    await choose(ada, view, [name, status])
    await ok(
        ada.post(
            f"/api/views/{view}",
            json={
                "options": {
                    "filter": {"column": secret, "op": "is", "value": "keep"},
                    "sort": [
                        {"column": name, "dir": "desc"},
                        {"column": secret, "dir": "asc"},
                    ],
                    "order": [secret, name],
                }
            },
        )
    )
    await put_rows(
        app,
        table,
        [
            {name: "Ada", secret: "keep"},
            {name: "Bob", secret: "drop"},
            {name: "Cy", secret: "keep"},
        ],
    )
    response = await read(client, token)
    body = response.json()
    assert body["options"] == {"sort": [{"column": name, "dir": "desc"}], "order": [name]}
    assert [row["cells"][name] for row in body["rows"]] == ["Cy", "Ada"]
    assert secret not in response.text
    assert "drop" not in response.text


async def test_a_search_looks_in_the_shared_columns_only(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, _, table, view = await start(join, app)
    name = await column_named(app, table, "Name")
    secret = await column_named_or_new(ada, table, "Secret", "text")
    token = await share(ada, view)
    await choose(ada, view, [name])
    await put_rows(app, table, [{name: "Ada", secret: "zebra"}, {name: "Bob"}])
    found = (await read(client, token, search="BOB")).json()["rows"]
    assert [row["cells"][name] for row in found] == ["Bob"]
    assert (await read(client, token, search="zebra")).json()["rows"] == []


async def test_rows_come_in_pages_that_go_on_from_the_last_row(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, _, table, view = await start(join, app)
    name = await column_named(app, table, "Name")
    token = await share(ada, view)
    await choose(ada, view, [name])
    await put_rows(app, table, [{name: f"Row {number:02}"} for number in range(60)])
    first = (await read(client, token)).json()
    second = (await read(client, token, after=first["next"])).json()
    assert len(first["rows"]) == 50
    assert len(second["rows"]) == 13
    assert second["next"] is None
    ids = [row["id"] for row in first["rows"] + second["rows"]]
    assert len(set(ids)) == 63


async def test_a_formula_shows_its_value_and_a_person_a_name(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, _, table, view = await start(join, app)
    name = await column_named(app, table, "Name")
    owner = await column_named_or_new(ada, table, "Owner", "person")
    label = await column_named_or_new(
        ada, table, "Label", "formula", {"formula": "{Name} & {Name}"}
    )
    token = await share(ada, view)
    await choose(ada, view, [name, owner, label])
    await put_rows(app, table, [{name: "Ada", owner: str(await user_id(app, "ada"))}])
    response = await read(client, token)
    body = response.json()
    assert body["columns"][2] == {"id": label, "title": "Label", "kind": "formula", "options": {}}
    written = next(row["cells"] for row in body["rows"] if row["cells"][name] == "Ada")
    assert written[label] == "AdaAda"
    assert isinstance(written[owner], str)
    assert str(await user_id(app, "ada")) not in response.text


async def test_a_created_by_cell_shows_a_name_and_a_file_column_a_count(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, _, table, view = await start(join, app)
    made = await column_named_or_new(ada, table, "Made by", "created_by")
    docs = await column_named_or_new(ada, table, "Docs", "file")
    token = await share(ada, view)
    await choose(ada, view, [made, docs])
    await ok(ada.post(f"/api/tables/{table}/rows", json={"rows": [{"cells": {}}]}))
    await put_rows(app, table, [{}])
    body = (await read(client, token)).json()
    made_by = [row["cells"][made] for row in body["rows"]]
    assert None in made_by
    assert all(isinstance(value, str) for value in made_by if value is not None)
    assert str(await user_id(app, "ada")) not in str(body)
    assert {row["cells"][docs] for row in body["rows"]} == {0}


async def test_a_link_shows_the_names_of_its_rows(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, book, table, view = await start(join, app)
    contacts = str(
        (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Contacts"}))).json()["id"]
    )
    contact = await column_named(app, contacts, "Name")
    await put_rows(app, contacts, [{contact: "Jo"}])
    link = await column_named_or_new(ada, table, "Contact", "link", {"table": contacts})
    first = (await row_ids(ada, table))[0]
    jo = (await row_ids(ada, contacts))[0]
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change",
            json={"rows": [{"id": first, "cells": {link: [jo]}}]},
        )
    )
    token = await share(ada, view)
    name = await column_named(app, table, "Name")
    await choose(ada, view, [name, link])
    rows = (await read(client, token)).json()["rows"]
    assert rows[0]["cells"][link] == {"names": ["Jo"], "total": 1}
    assert rows[1]["cells"][link] == {"names": [], "total": 0}


async def test_a_chart_by_a_person_names_them_and_keeps_two_of_one_name_apart(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, book, table, _ = await start(join, app)
    team = str((await shown(ada, book))["team_id"])
    await join("bea")
    await add(app, team, "bea", "member")
    await set_name(app, "ada", "Sam")
    await set_name(app, "bea", "Sam")
    owner = await column_named_or_new(ada, table, "Owner", "person")
    chart = str(
        (
            await add_view(ada, table, "chart", {"chart": "bar", "measure": "count", "by": owner})
        ).json()["id"]
    )
    ada_id = str(await user_id(app, "ada"))
    bea_id = str(await user_id(app, "bea"))
    await put_rows(app, table, [{owner: ada_id}, {owner: bea_id}])
    token = await share(ada, chart)
    await choose(ada, chart, [owner])
    response = await read(client, token)
    assert response.status_code == 200, response.text
    groups = response.json()["summary"]["groups"]
    keys = [group["key"] for group in groups]
    assert keys.count({"name": "Sam"}) == 2
    assert None in keys
    assert sorted(group["count"] for group in groups) == [1, 1, 3]
    assert ada_id not in response.text
    assert bea_id not in response.text


async def test_a_chart_by_a_link_shows_the_row_name_and_no_id(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, book, table, _ = await start(join, app)
    contacts = str(
        (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Contacts"}))).json()["id"]
    )
    contact = await column_named(app, contacts, "Name")
    await put_rows(app, contacts, [{contact: "Jo"}])
    link = await column_named_or_new(ada, table, "Contact", "link", {"table": contacts})
    first = (await row_ids(ada, table))[0]
    jo = (await row_ids(ada, contacts))[0]
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change",
            json={"rows": [{"id": first, "cells": {link: [jo]}}]},
        )
    )
    chart = str(
        (
            await add_view(ada, table, "chart", {"chart": "bar", "measure": "count", "by": link})
        ).json()["id"]
    )
    token = await share(ada, chart)
    await choose(ada, chart, [link])
    response = await read(client, token)
    assert response.status_code == 200, response.text
    body = response.json()
    assert {"name": "Jo"} in [group["key"] for group in body["summary"]["groups"]]
    assert body["columns"] == [{"id": link, "title": "Contact", "kind": "link", "options": {}}]
    assert jo not in response.text
    assert contacts not in response.text


async def test_a_sort_by_a_person_is_left_out_of_the_public_page(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, _, table, view = await start(join, app)
    name = await column_named(app, table, "Name")
    owner = await column_named_or_new(ada, table, "Owner", "person")
    token = await share(ada, view)
    await choose(ada, view, [name, owner])
    await ok(
        ada.post(
            f"/api/views/{view}",
            json={"options": {"sort": [{"column": owner, "dir": "asc"}]}},
        )
    )
    ada_id = str(await user_id(app, "ada"))
    await put_rows(
        app,
        table,
        [{name: f"Row {number:02}", owner: ada_id} for number in range(60)],
    )
    body = (await read(client, token)).json()
    assert body["options"] == {"sort": []}
    assert body["next"] is not None
    assert body["next"]["sort"] == []
    assert ada_id not in str(body)
    second = await read(client, token, after=body["next"])
    assert second.status_code == 200, second.text
    assert len(second.json()["rows"]) == 13


async def test_a_chart_shows_its_summary_only(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, _, table, view = await start(join, app)
    name = await column_named(app, table, "Name")
    status = await column_named(app, table, "Status")
    chart = (
        await add_view(ada, table, "chart", {"chart": "bar", "measure": "count", "by": status})
    ).json()["id"]
    token = await share(ada, chart)
    body = (await read(client, token)).json()
    assert body["rows"] == []
    assert body["next"] is None
    assert body["summary"]["total"] == 3
    assert body["options"] == {"chart": "bar", "measure": "count", "by": status}
    await choose(ada, chart, [name])
    body = (await read(client, token)).json()
    assert body["summary"] is None
    assert body["options"] == {"chart": "bar", "measure": "count"}
    assert status not in str(body)


async def test_a_hidden_or_removed_column_is_not_shown(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, _, table, view = await start(join, app)
    name = await column_named(app, table, "Name")
    status = await column_named(app, table, "Status")
    secret = await column_named_or_new(ada, table, "Secret", "text")
    token = await share(ada, view)
    await choose(ada, view, [name, status, secret])
    await ok(ada.post(f"/api/views/{view}", json={"options": {"hidden": [status]}}))
    await ok(ada.delete(f"/api/columns/{secret}"))
    body = (await read(client, token)).json()
    assert [column["id"] for column in body["columns"]] == [name]
    assert body["options"] == {"hidden": []}
    assert status not in str(body)


async def test_a_link_that_is_off_answers_the_same_404(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, book, _, view = await start(join, app)
    gone_view = str((await add_view(ada, await first_table(app, book), "grid", {})).json()["id"])
    stopped = await share(ada, view)
    await ok(ada.delete(f"/api/views/{view}/share"))
    removed = await share(ada, gone_view)
    await ok(ada.delete(f"/api/views/{gone_view}"))
    archived = await share(ada, view)
    await ok(ada.post(f"/api/books/{book}", json={"archived": True}))
    for token in (stopped, removed, archived, "unknown-token-value"):
        response = await read(client, token)
        assert response.status_code == 404, token
        assert response.json() == {"detail": NO_VIEW}
        assert response.headers["cache-control"] == "no-store"


async def test_a_request_without_a_token_is_refused(client: AsyncClient) -> None:
    response = await client.post("/api/shared/view", json={})
    assert response.status_code == 422


async def test_a_sort_sent_by_the_reader_is_ignored(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, _, table, view = await start(join, app)
    name = await column_named(app, table, "Name")
    secret = await column_named_or_new(ada, table, "Secret", "text")
    token = await share(ada, view)
    await choose(ada, view, [name])
    await put_rows(app, table, [{name: "Ada", secret: "zebra"}, {name: "Bob", secret: "apple"}])
    sent = {"token": token, "sort": [{"column": secret, "dir": "asc"}]}
    response = await client.post("/api/shared/view", json=sent)
    assert response.status_code == 200
    assert secret not in response.text
    assert "apple" not in response.text


async def test_the_public_route_refuses_another_site(client: AsyncClient) -> None:
    response = await client.post(
        "/api/shared/view",
        json={"token": "unknown-token-value"},
        headers={"Origin": "https://elsewhere.example"},
    )
    assert response.status_code == 403


async def test_a_lookup_and_a_rollup_show_values_and_keep_their_options_private(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, book, table, view = await start(join, app)
    name = await column_named(app, table, "Name")
    contacts = str(
        (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Contacts"}))).json()["id"]
    )
    contact = await column_named(app, contacts, "Name")
    await put_rows(app, contacts, [{contact: "Jo"}])
    link = await column_named_or_new(ada, table, "Contact", "link", {"table": contacts})
    first = (await row_ids(ada, table))[0]
    jo = (await row_ids(ada, contacts))[0]
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change",
            json={"rows": [{"id": first, "cells": {link: [jo]}}]},
        )
    )
    looked = await column_named_or_new(
        ada, table, "Who", "lookup", {"link": link, "column": contact}
    )
    counted = await column_named_or_new(
        ada, table, "Count", "rollup", {"link": link, "count": "count"}
    )
    token = await share(ada, view)
    await choose(ada, view, [name, looked, counted])
    response = await read(client, token)
    body = response.json()
    assert [column["options"] for column in body["columns"][1:]] == [{}, {}]
    assert body["rows"][0]["cells"][looked] == {"values": ["Jo"], "total": 1}
    assert body["rows"][0]["cells"][counted] == "1"
    assert link not in response.text


async def test_a_chart_by_a_choice_gives_the_choice_id_as_its_key(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    ada, book, table, _ = await start(join, app)
    status = await column_named(app, table, "Status")
    chart = str(
        (
            await add_view(ada, table, "chart", {"chart": "bar", "measure": "count", "by": status})
        ).json()["id"]
    )
    [status_shown] = [
        column
        for column in (await shown(ada, book))["tables"][0]["columns"]
        if column["title"] == "Status"
    ]
    choices = status_shown["options"]["choices"]
    doing = next(choice["id"] for choice in choices if choice["name"] == "Doing")
    await put_rows(app, table, [{status: doing}])
    token = await share(ada, chart)
    await choose(ada, chart, [status])
    response = await read(client, token)
    assert response.status_code == 200, response.text
    keys = [group["key"] for group in response.json()["summary"]["groups"]]
    assert doing in keys
    assert {key for key in keys if key is not None} <= {choice["id"] for choice in choices}
