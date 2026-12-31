"""Rows: adding, changing, deleting, moving and reading them, and who may do each."""

import json
from datetime import datetime
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from live_fake import Silent, use
from sqlalchemy import select, text
from test_tables_books import column_named, first_table, make_book, ok
from test_teams import Join, add, codes_of, make_pro, make_team, together, user_id

from app.config import Settings
from app.main import create_app
from app.models import TableColumn, TableRow
from app.tables import rows
from app.teams import RANK

Route = tuple[str, str, Any, str, int]

JSON = {"content-type": "application/json"}

ROUTES: list[Route] = [
    ("POST", "/api/tables/{table}/rows", {"rows": [{"cells": {}}]}, "member", 201),
    (
        "POST",
        "/api/tables/{table}/rows/change",
        {"rows": [{"id": "{row}", "cells": {}}]},
        "member",
        200,
    ),
    ("POST", "/api/tables/{table}/rows/delete", {"ids": ["{row}"]}, "member", 204),
    ("POST", "/api/rows/{row}/move", {"before": None}, "member", 204),
    ("GET", "/api/rows/{row}", None, "viewer", 200),
]


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


def filled(body: object, row: str) -> object:
    """The body with the row's id in place of its placeholder."""
    return None if body is None else json.loads(json.dumps(body).replace("{row}", row))


async def add_rows(
    client: AsyncClient, table: str, cells: list[dict[str, Any]], **extra: object
) -> Response:
    """Sends the body as escaped JSON, so that a lone surrogate can be sent too."""
    body = json.dumps({"rows": cells, **extra})
    return await client.post(f"/api/tables/{table}/rows", content=body, headers=JSON)


async def new_column(
    client: AsyncClient, table: str, title: str, kind: str, options: dict[str, object] | None = None
) -> dict[str, Any]:
    body = {"title": title, "kind": kind, "options": options or {}}
    return (await ok(client.post(f"/api/tables/{table}/columns", json=body))).json()


async def new_table(client: AsyncClient, book: str, title: str) -> str:
    return str(
        (await ok(client.post(f"/api/books/{book}/tables", json={"title": title}))).json()["id"]
    )


async def row_order(app: FastAPI, table: str) -> list[str]:
    async with app.state.sessions() as session:
        found = await session.scalars(
            select(TableRow.id)
            .where(TableRow.table_id == table)
            .order_by(TableRow.position, TableRow.id)
        )
        return [str(id) for id in found]


async def column_ids(app: FastAPI, table: str) -> list[str]:
    async with app.state.sessions() as session:
        found = await session.scalars(select(TableColumn.id).where(TableColumn.table_id == table))
        return [str(id) for id in found]


async def stored(app: FastAPI, row: str) -> dict[str, Any]:
    async with app.state.sessions() as session:
        return dict(await session.scalar(select(TableRow.cells).where(TableRow.id == row)) or {})


async def setup(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str, str, list[str]]:
    """Ada owns a team with a book. Returns her client, team, book, table and its rows."""
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    return ada, team, book, table, await row_order(app, table)


async def test_rows_are_added_at_the_end_with_their_cells(app: FastAPI, join: Join) -> None:
    ada, _, _, table, before = await setup(join, app)
    name = await column_named(app, table, "Name")
    response = await add_rows(ada, table, [{"cells": {name: "Ana"}}, {"cells": {}}])
    assert response.status_code == 201, response.text
    made = response.json()
    assert [row["cells"][name] for row in made] == ["Ana", None]
    assert await row_order(app, table) == [*before, *(row["id"] for row in made)]


async def test_rows_are_added_in_front_of_a_row(app: FastAPI, join: Join) -> None:
    ada, _, _, table, rows_now = await setup(join, app)
    response = await add_rows(ada, table, [{"cells": {}}], before=rows_now[1])
    assert response.status_code == 201, response.text
    new = response.json()[0]["id"]
    assert await row_order(app, table) == [rows_now[0], new, *rows_now[1:]]


async def test_rows_go_in_front_of_a_row_of_this_table_only(app: FastAPI, join: Join) -> None:
    ada, _, book, table, _ = await setup(join, app)
    other = await new_table(ada, book, "Other")
    elsewhere = (await add_rows(ada, other, [{"cells": {}}])).json()[0]["id"]
    response = await add_rows(ada, table, [{"cells": {}}], before=elsewhere)
    assert (response.status_code, response.json()) == (
        422,
        {"detail": "You cannot move it in front of that one."},
    )


async def test_a_batch_is_refused_as_a_whole_and_names_the_row_and_column(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, before = await setup(join, app)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    response = await add_rows(ada, table, [{"cells": {amount: "1"}}, {"cells": {amount: "x"}}])
    assert response.status_code == 422
    assert response.json()["detail"].startswith("Row 2, Amount: ")
    assert await row_order(app, table) == before


@pytest.mark.parametrize("count", [0, 501])
async def test_a_batch_holds_one_to_500_rows(app: FastAPI, join: Join, count: int) -> None:
    ada, _, _, table, _ = await setup(join, app)
    assert (await add_rows(ada, table, [{"cells": {}} for _ in range(count)])).status_code == 422


async def test_cells_name_columns_of_the_table_and_no_worked_out_column(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, rows_now = await setup(join, app)
    stamp = (await new_column(ada, table, "Stamp", "created_at"))["id"]
    for cells in ({str(uuid4()): "x"}, {"not-an-id": "x"}, {stamp: "2026-01-01T00:00:00+00:00"}):
        assert (await add_rows(ada, table, [{"cells": cells}])).status_code == 422, cells
    change = {"rows": [{"id": rows_now[0], "cells": {str(uuid4()): "x"}}]}
    assert (await ada.post(f"/api/tables/{table}/rows/change", json=change)).status_code == 422


STORED: list[tuple[str, dict[str, Any], Any, Any]] = [
    ("text", {}, '  Ana\'s "quoted" 100%_done  ', 'Ana\'s "quoted" 100%_done'),
    ("long_text", {}, "line one\nline two", "line one\nline two"),
    ("number", {"decimals": 2, "sign": "%"}, "12.50", "12.5"),
    ("number", {}, 1200000, "1200000"),
    ("checkbox", {}, True, True),
    ("date", {}, "2026-12-31", "2026-12-31"),
    ("date", {"time": True}, "2026-12-31T10:30:00+05:30", "2026-12-31T05:00:00+00:00"),
    ("url", {}, "https://example.com/a?b=1", "https://example.com/a?b=1"),
    ("email", {}, "name@example.com", "name@example.com"),
    ("phone", {}, "+44 20 7946 0958", "+44 20 7946 0958"),
    ("rating", {}, "4", 4),
    ("text", {}, "x" * 1000, "x" * 1000),
    ("long_text", {}, "y" * 20000, "y" * 20000),
    ("text", {}, "", None),
]

REFUSED: list[tuple[str, dict[str, Any], Any]] = [
    ("text", {}, "a\nb"),
    ("text", {}, "a\x00b"),
    ("text", {}, "\ud800"),
    ("text", {}, "x" * 1001),
    ("long_text", {}, "x" * 20001),
    ("number", {}, "abc"),
    ("number", {}, "1234567890123456"),
    ("number", {}, "1.1234567"),
    ("checkbox", {}, "yes"),
    ("date", {}, "2026-13-01"),
    ("date", {}, "1969-12-31"),
    ("date", {"time": True}, "2026-12-31T10:30:00"),
    ("rating", {}, 6),
    ("rating", {}, "x"),
    ("url", {}, "ftp://example.com"),
    ("email", {}, "nope"),
    ("phone", {}, "abc"),
    ("created_by", {}, "2026-01-01"),
]


@pytest.mark.parametrize(("kind", "options", "given", "shown"), STORED)
async def test_each_kind_stores_what_it_accepts(
    app: FastAPI, join: Join, kind: str, options: dict[str, Any], given: object, shown: object
) -> None:
    ada, _, _, table, _ = await setup(join, app)
    column = (await new_column(ada, table, "Value", kind, options))["id"]
    response = await add_rows(ada, table, [{"cells": {column: given}}])
    assert response.status_code == 201, response.text
    made = response.json()[0]
    assert made["cells"][column] == shown
    assert await stored(app, made["id"]) == ({column: shown} if shown is not None else {})


@pytest.mark.parametrize(("kind", "options", "given"), REFUSED)
async def test_each_kind_refuses_what_it_does_not_hold(
    app: FastAPI, join: Join, kind: str, options: dict[str, Any], given: object
) -> None:
    ada, _, _, table, before = await setup(join, app)
    column = (await new_column(ada, table, "Value", kind, options))["id"]
    response = await add_rows(ada, table, [{"cells": {column: given}}])
    assert response.status_code == 422, response.text
    assert response.json()["detail"].startswith("Row 1, Value: ")
    assert await row_order(app, table) == before


async def test_choices_and_people_are_written_as_lists_of_ids(app: FastAPI, join: Join) -> None:
    ada, _, _, table, _ = await setup(join, app)
    pick = await new_column(
        ada,
        table,
        "Pick",
        "choices",
        {"choices": [{"name": "Red", "colour": "red"}, {"name": "Blue", "colour": "blue"}]},
    )
    red, blue = (choice["id"] for choice in pick["options"]["choices"])
    owner = str(await user_id(app, "ada"))
    person = (await new_column(ada, table, "Owner", "person"))["id"]
    response = await add_rows(ada, table, [{"cells": {pick["id"]: [blue, red], person: owner}}])
    assert response.status_code == 201, response.text
    assert response.json()[0]["cells"][pick["id"]] == [blue, red]
    assert response.json()[0]["cells"][person] == owner
    for bad in ([red, red], ["not-a-choice"]):
        assert (await add_rows(ada, table, [{"cells": {pick["id"]: bad}}])).status_code == 422, bad


async def test_a_link_is_written_on_both_sides_and_names_the_rows(app: FastAPI, join: Join) -> None:
    ada, _, book, table, _ = await setup(join, app)
    other = await new_table(ada, book, "Other")
    target_name = await column_named(app, other, "Name")
    target = (await add_rows(ada, other, [{"cells": {target_name: "Ana"}}])).json()[0]["id"]
    link = await new_column(ada, table, "Friends", "link", {"table": other})
    owner = (await add_rows(ada, table, [{"cells": {link["id"]: [target]}}])).json()[0]["id"]
    assert (await ada.get(f"/api/rows/{owner}")).json()["cells"][link["id"]] == {
        "rows": [{"id": target, "name": "Ana"}],
        "total": 1,
    }
    partner = link["options"]["partner"]
    assert (await ada.get(f"/api/rows/{target}")).json()["cells"][partner] == {
        "rows": [{"id": owner, "name": ""}],
        "total": 1,
    }
    change = {"rows": [{"id": owner, "cells": {link["id"]: []}}]}
    assert (await ada.post(f"/api/tables/{table}/rows/change", json=change)).status_code == 200
    empty = {"rows": [], "total": 0}
    assert (await ada.get(f"/api/rows/{target}")).json()["cells"][partner] == empty


async def test_a_change_keeps_missing_cells_and_empties_null_ones(app: FastAPI, join: Join) -> None:
    ada, _, _, table, rows_now = await setup(join, app)
    name = await column_named(app, table, "Name")
    notes = await column_named(app, table, "Notes")
    first = rows_now[0]
    change = {"rows": [{"id": first, "cells": {name: "Ana", notes: "x"}}]}
    await ok(ada.post(f"/api/tables/{table}/rows/change", json=change))
    cleared = {"rows": [{"id": first, "cells": {name: None}}]}
    response = await ok(ada.post(f"/api/tables/{table}/rows/change", json=cleared))
    assert response.json()[0]["cells"][name] is None
    assert response.json()[0]["cells"][notes] == "x"
    assert await stored(app, first) == {notes: "x"}


async def test_a_change_refused_as_a_whole_names_the_row_and_column(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, rows_now = await setup(join, app)
    status = await column_named(app, table, "Status")
    body = {
        "rows": [{"id": rows_now[0], "cells": {status: "nope"}}, {"id": rows_now[1], "cells": {}}]
    }
    response = await ada.post(f"/api/tables/{table}/rows/change", json=body)
    assert response.status_code == 422
    assert response.json()["detail"].startswith("Row 1, Status: ")
    assert await stored(app, rows_now[0]) == {}


async def test_a_change_takes_each_row_once(app: FastAPI, join: Join) -> None:
    ada, _, _, table, rows_now = await setup(join, app)
    body = {"rows": [{"id": rows_now[0], "cells": {}}, {"id": rows_now[0], "cells": {}}]}
    assert (await ada.post(f"/api/tables/{table}/rows/change", json=body)).status_code == 422


async def test_a_change_returns_the_rows_as_stored(app: FastAPI, join: Join) -> None:
    ada, _, _, table, rows_now = await setup(join, app)
    name = await column_named(app, table, "Name")
    body = {"rows": [{"id": rows_now[2], "cells": {name: "Last"}}]}
    response = await ok(ada.post(f"/api/tables/{table}/rows/change", json=body))
    assert response.json()[0]["id"] == rows_now[2]
    assert response.json()[0]["cells"][name] == "Last"
    assert set(response.json()[0]["cells"]) == set(await column_ids(app, table))


async def test_rows_are_moved_and_deleted(app: FastAPI, join: Join) -> None:
    ada, _, _, table, rows_now = await setup(join, app)
    first, second, third = rows_now
    assert (await ada.post(f"/api/rows/{third}/move", json={"before": first})).status_code == 204
    assert await row_order(app, table) == [third, first, second]
    assert (await ada.post(f"/api/rows/{first}/move", json={"before": None})).status_code == 204
    assert await row_order(app, table) == [third, second, first]
    assert (await ada.post(f"/api/rows/{first}/move", json={"before": first})).status_code == 422
    ids = {"ids": [first, first, second]}
    assert (await ada.post(f"/api/tables/{table}/rows/delete", json=ids)).status_code == 204
    assert await row_order(app, table) == [third]


async def test_rows_of_another_table_or_team_are_refused_in_a_body(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, rows_now = await setup(join, app)
    other = await new_table(ada, book, "Other")
    foreign = (await add_rows(ada, other, [{"cells": {}}])).json()[0]["id"]
    bob = await join("bob")
    team_b = await make_team(bob, "Other crew")
    stranger = (
        await add_rows(bob, await first_table(app, await make_book(bob, team_b)), [{"cells": {}}])
    ).json()[0]["id"]
    for bad in (foreign, stranger):
        change = {"rows": [{"id": bad, "cells": {}}]}
        assert (await ada.post(f"/api/tables/{table}/rows/change", json=change)).status_code == 422
        assert (
            await ada.post(f"/api/tables/{table}/rows/delete", json={"ids": [bad]})
        ).status_code == 422
        assert (
            await ada.post(f"/api/rows/{rows_now[0]}/move", json={"before": bad})
        ).status_code == 422
    mixed = {"ids": [rows_now[0], foreign]}
    assert (await ada.post(f"/api/tables/{table}/rows/delete", json=mixed)).status_code == 422
    assert await row_order(app, table) == rows_now


async def test_a_row_is_read_with_every_cell_and_its_worked_out_values(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, rows_now = await setup(join, app)
    by = (await new_column(ada, table, "By", "created_by"))["id"]
    stamp = (await new_column(ada, table, "Made", "created_at"))["id"]
    shown = (await ok(ada.get(f"/api/rows/{rows_now[0]}"))).json()
    assert shown["id"] == rows_now[0]
    assert set(shown["cells"]) == set(await column_ids(app, table))
    assert shown["cells"][await column_named(app, table, "Name")] is None
    assert shown["cells"][by] == str(await user_id(app, "ada"))
    assert datetime.fromisoformat(shown["cells"][stamp]).tzinfo is not None


@pytest.mark.parametrize("route", ROUTES, ids=lambda route: f"{route[0]} {route[1]}")
@pytest.mark.parametrize("who", ["owner", "member", "viewer", "outsider", "unknown"])
async def test_every_role_on_every_row_route(
    app: FastAPI, join: Join, route: Route, who: str
) -> None:
    method, path, body, lowest, done = route
    owner = await join("owner")
    team = await make_team(owner)
    clients = {"owner": owner, "unknown": owner}
    for name, role in (("member", "member"), ("viewer", "viewer"), ("outsider", None)):
        clients[name] = await join(name)
        if role is not None:
            await add(app, team, name, role)
    book = await make_book(owner, team)
    table = await first_table(app, book)
    row = (await row_order(app, table))[0]
    ids = {"table": table, "row": row}
    if who == "unknown":
        ids = {"table": str(uuid4()), "row": str(uuid4())}
    response = await clients[who].request(method, path.format(**ids), json=filled(body, ids["row"]))
    if who in ("outsider", "unknown"):
        assert response.status_code == 404, response.text
    elif RANK[who] < RANK[lowest]:
        assert response.status_code == 403, response.text
    else:
        assert response.status_code == done, response.text


async def test_signed_out_visitors_are_refused(
    app: FastAPI, client: AsyncClient, join: Join
) -> None:
    _, _, _, table, rows_now = await setup(join, app)
    assert (await client.get(f"/api/rows/{rows_now[0]}")).status_code == 401
    assert (
        await client.post(f"/api/tables/{table}/rows", json={"rows": [{"cells": {}}]})
    ).status_code == 401


async def test_the_row_routes_are_off_until_tables_are_turned_on(settings: Settings) -> None:
    settings.tables_enabled = False
    async with AsyncClient(
        transport=ASGITransport(create_app(settings)), base_url="http://test"
    ) as client:
        assert (await client.get(f"/api/rows/{uuid4()}")).status_code == 404


async def test_a_free_team_holds_a_limited_number_of_rows_in_all_its_books(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    settings.free_team_rows = 4
    ada, _, book, table, _ = await setup(join, app)
    assert (await add_rows(ada, table, [{"cells": {}}])).status_code == 201
    other = await new_table(ada, book, "Other")
    refused = await add_rows(ada, other, [{"cells": {}}])
    assert (refused.status_code, refused.json()) == (
        409,
        {"detail": "A free team holds 4 rows in all its books. Upgrade to Pro, or delete rows."},
    )
    await make_pro(app, "ada")
    assert (await add_rows(ada, other, [{"cells": {}}])).status_code == 201


async def test_a_table_holds_a_limited_number_of_rows(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rows, "ROWS_PER_TABLE", 4)
    ada, _, _, table, _ = await setup(join, app)
    response = await add_rows(ada, table, [{"cells": {}}, {"cells": {}}])
    assert (response.status_code, response.json()) == (409, {"detail": "A table holds 4 rows."})


async def test_two_adds_for_the_last_free_place_give_one(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    # Two books, so that only the team lock (not the book lock) keeps the free limit.
    ada, team, _, table, _ = await setup(join, app)
    second = await first_table(app, await make_book(ada, team, "Second"))
    settings.free_team_rows = 7
    answers = await together(
        app,
        "table_rows",
        add_rows(ada, table, [{"cells": {}}]),
        add_rows(ada, second, [{"cells": {}}]),
    )
    assert codes_of(answers) == [201, 409]


async def test_two_people_changing_different_cells_of_one_row_both_stay(
    app: FastAPI, join: Join
) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    table = await first_table(app, await make_book(ada, team))
    row = (await row_order(app, table))[0]
    name, notes = await column_named(app, table, "Name"), await column_named(app, table, "Notes")
    answers = await together(
        app,
        "table_rows",
        ada.post(
            f"/api/tables/{table}/rows/change", json={"rows": [{"id": row, "cells": {name: "Ana"}}]}
        ),
        bob.post(
            f"/api/tables/{table}/rows/change", json={"rows": [{"id": row, "cells": {notes: "Hi"}}]}
        ),
    )
    assert codes_of(answers) == [200, 200]
    assert await stored(app, row) == {name: "Ana", notes: "Hi"}


async def test_a_row_change_tells_the_team_with_kind_book(app: FastAPI, join: Join) -> None:
    platform = use(app, Silent())
    ada, _, book, table, rows_now = await setup(join, app)
    platform.sent.clear()
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change", json={"rows": [{"id": rows_now[0], "cells": {}}]}
        )
    )
    channel = f"private-user-{await user_id(app, 'ada')}"
    assert platform.sent == [(channel, "changed", {"kind": "book", "id": book})]


async def test_each_link_and_file_of_a_row_has_an_index_on_the_row(app: FastAPI) -> None:
    async with app.state.sessions() as session:
        found = await session.execute(
            text(
                "SELECT tablename, indexdef FROM pg_indexes "
                "WHERE tablename IN ('row_links', 'row_files')"
            )
        )
        definitions = {definition for _, definition in found.all()}
    assert any(d.endswith("(row_id)") and "row_links" in d for d in definitions)
    assert any(d.endswith("(row_id)") and "row_files" in d for d in definitions)
    assert any(d.endswith("(target_id, column_id)") for d in definitions)
    assert not any(d.endswith("(column_id, target_id)") for d in definitions)


async def test_a_move_writes_only_the_rows_whose_place_changes(app: FastAPI, join: Join) -> None:
    ada, _, _, table, _ = await setup(join, app)
    async with app.state.sessions.begin() as session:
        await session.execute(
            text("DELETE FROM table_rows WHERE table_id = :table"), {"table": table}
        )
        await session.execute(
            text(
                "INSERT INTO table_rows (id, table_id, cells, position, created_at, updated_at) "
                "SELECT gen_random_uuid(), CAST(:table AS uuid), '{}'::jsonb, n, now(), now() "
                "FROM generate_series(1, 50000) AS n"
            ),
            {"table": table},
        )

    async def ordered_with_stamps() -> tuple[list[str], dict[str, str]]:
        async with app.state.sessions() as session:
            found = await session.execute(
                text(
                    "SELECT id, xmin::text FROM table_rows "
                    "WHERE table_id = CAST(:table AS uuid) ORDER BY position"
                ),
                {"table": table},
            )
            pairs = [(str(row_id), stamp) for row_id, stamp in found.all()]
        return [row_id for row_id, _ in pairs], dict(pairs)

    ids, before = await ordered_with_stamps()
    await ok(ada.post(f"/api/rows/{ids[-1]}/move", json={"before": ids[0]}))
    ids, stamps = await ordered_with_stamps()
    assert sum(stamps[row] != before[row] for row in before) == 50_000
    await ok(ada.post(f"/api/rows/{ids[100]}/move", json={"before": ids[102]}))
    _, after = await ordered_with_stamps()
    assert sum(after[row] != stamps[row] for row in stamps) == 2
