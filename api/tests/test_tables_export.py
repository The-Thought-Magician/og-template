"""Exporting a table's rows as CSV: names for cells, the view's columns and order, the filter,
the search and the sort, the batches, the formula guard, and who may export."""

import csv
import io
from collections.abc import Awaitable
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy.exc import DBAPIError
from test_teams import Join, add, make_team, user_id

from app.config import Settings
from app.models import TableColumn
from app.tables import export
from app.tables.export import (
    Names,
    as_text,
    choices_of,
    disposition,
    encode_rows,
    formula_safe,
    plain_text,
)

BOM = b"\xef\xbb\xbf"
SLOW = "That query took too long. Narrow the filter or the sort."
NAME_HIDDEN = "The first column is the name of its table. It cannot be hidden."
NO_VIEW = "Pick a view of this table."
BAD_ZONE = "Use a time zone name like Europe/London."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def ok(request: Awaitable[Response]) -> Response:
    response = await request
    assert response.status_code in (200, 201, 204), response.text
    return response


async def plan_table(client: AsyncClient, team: str) -> tuple[str, dict[str, Any]]:
    """A new book, which has the table "Table 1" with Name, Notes and Status and 3 rows."""
    made = (
        await ok(client.post(f"/api/teams/{team}/books", json={"title": "Plan", "colour": "blue"}))
    ).json()
    shown = (await ok(client.get(f"/api/books/{made['id']}"))).json()
    return str(made["id"]), shown["tables"][0]


def column_of(table: dict[str, Any], title: str) -> dict[str, Any]:
    return next(column for column in table["columns"] if column["title"] == title)


def choice_id(column: dict[str, Any], name: str) -> str:
    return next(c["id"] for c in column["options"]["choices"] if c["name"] == name)


async def add_column(
    client: AsyncClient, table_id: str, title: str, kind: str, options: dict[str, Any] | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"title": title, "kind": kind}
    if options is not None:
        body["options"] = options
    return (await ok(client.post(f"/api/tables/{table_id}/columns", json=body))).json()


async def drop_rows(client: AsyncClient, table_id: str) -> None:
    found = (await ok(client.post(f"/api/tables/{table_id}/query", json={}))).json()
    ids = [row["id"] for row in found["rows"]]
    await ok(client.post(f"/api/tables/{table_id}/rows/delete", json={"ids": ids}))


async def add_rows(
    client: AsyncClient, table_id: str, rows: list[dict[str, object]]
) -> list[dict[str, Any]]:
    body = {"rows": [{"cells": cells} for cells in rows]}
    return (await ok(client.post(f"/api/tables/{table_id}/rows", json=body))).json()


async def export_of(
    client: AsyncClient, table_id: str, body: dict[str, Any] | None = None
) -> Response:
    return await ok(client.post(f"/api/tables/{table_id}/export", json=body or {}))


def parsed(response: Response) -> list[list[str]]:
    assert response.content.startswith(BOM)
    return list(csv.reader(io.StringIO(response.content[len(BOM) :].decode(), newline="")))


async def test_cells_are_written_as_people_read_them(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    _, table = await plan_table(ada, team)
    table_id = table["id"]
    amount = await add_column(ada, table_id, "Amount", "number", {"decimals": 2})
    owner = await add_column(ada, table_id, "Owner", "person")
    done = await add_column(ada, table_id, "Done", "checkbox")
    due = await add_column(ada, table_id, "Due", "date")
    tags = await add_column(
        ada,
        table_id,
        "Tags",
        "choices",
        {"choices": [{"name": "Red", "colour": "red"}, {"name": "Blue", "colour": "blue"}]},
    )
    red, blue = (choice["id"] for choice in tags["options"]["choices"])
    await drop_rows(ada, table_id)
    ids = {column["title"]: column["id"] for column in table["columns"]}
    ann_id = str(await user_id(app, "ada"))
    await add_rows(
        ada,
        table_id,
        [
            {
                ids["Name"]: "Ann",
                ids["Notes"]: "=2+2",
                ids["Status"]: choice_id(column_of(table, "Status"), "Doing"),
                amount["id"]: "12.5",
                owner["id"]: ann_id,
                done["id"]: True,
                due["id"]: "2026-03-01",
                tags["id"]: [red, blue],
            },
            {ids["Name"]: "Bob", amount["id"]: "-3"},
        ],
    )
    response = await export_of(ada, table_id)
    text = response.content.decode("utf-8-sig")
    rows = parsed(response)
    assert rows[0] == ["Name", "Notes", "Status", "Amount", "Owner", "Done", "Due", "Tags"]
    assert rows[1] == [
        "Ann",
        "'=2+2",
        "Doing",
        "12.5",
        "Team member",
        "Yes",
        "2026-03-01",
        "Red, Blue",
    ]
    assert rows[2] == ["Bob", "", "", "-3", "", "No", "", ""]
    assert "@example.com" not in text
    assert ann_id not in text
    assert red not in text and blue not in text
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert response.headers["content-disposition"].startswith("attachment; filename=")


async def test_a_link_shows_the_names_of_its_rows(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book, table = await plan_table(ada, team)
    table_id = table["id"]
    clients = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Clients"}))).json()
    listed = (await ok(ada.get(f"/api/books/{book}"))).json()
    client_table = next(t for t in listed["tables"] if t["id"] == clients["id"])
    client_name = client_table["columns"][0]["id"]
    acme = (await add_rows(ada, clients["id"], [{client_name: "Acme"}]))[0]
    link = await add_column(ada, table_id, "Client", "link", {"table": clients["id"]})
    await drop_rows(ada, table_id)
    await add_rows(
        ada, table_id, [{column_of(table, "Name")["id"]: "Ann", link["id"]: [acme["id"]]}]
    )
    rows = parsed(await export_of(ada, table_id))
    assert rows[0][-1] == "Client"
    assert rows[1][-1] == "Acme"


async def test_the_filter_search_sort_and_hidden_columns_shape_the_file(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    _, table = await plan_table(ada, team)
    table_id = table["id"]
    amount = await add_column(ada, table_id, "Amount", "number")
    await drop_rows(ada, table_id)
    name, notes = column_of(table, "Name")["id"], column_of(table, "Notes")["id"]
    await add_rows(
        ada,
        table_id,
        [
            {name: "Ann", amount["id"]: "12.5"},
            {name: "Bob", amount["id"]: "-3", notes: "x"},
            {name: "Cy", amount["id"]: "7"},
        ],
    )
    filtered = parsed(
        await export_of(ada, table_id, {"filter": {"column": amount["id"], "op": ">", "value": 0}})
    )
    assert [row[0] for row in filtered[1:]] == ["Ann", "Cy"]
    by_amount = parsed(
        await export_of(ada, table_id, {"sort": [{"column": amount["id"], "dir": "desc"}]})
    )
    assert [row[0] for row in by_amount[1:]] == ["Ann", "Cy", "Bob"]
    searched = parsed(await export_of(ada, table_id, {"search": "CY"}))
    assert [row[0] for row in searched[1:]] == ["Cy"]
    hidden = parsed(await export_of(ada, table_id, {"hidden": [notes]}))
    assert hidden[0] == ["Name", "Status", "Amount"]
    refused = await ada.post(f"/api/tables/{table_id}/export", json={"hidden": [name]})
    assert refused.status_code == 422
    assert refused.json() == {"detail": NAME_HIDDEN}


async def test_a_view_gives_its_columns_order_and_rows_unless_the_body_says_otherwise(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book, table = await plan_table(ada, team)
    table_id = table["id"]
    amount = await add_column(ada, table_id, "Amount", "number")
    await drop_rows(ada, table_id)
    name, notes = column_of(table, "Name")["id"], column_of(table, "Notes")["id"]
    await add_rows(
        ada,
        table_id,
        [{name: "Ann", amount["id"]: "1"}, {name: "Bob", amount["id"]: "3"}],
    )
    view = (
        await ok(
            ada.post(
                f"/api/tables/{table_id}/views",
                json={
                    "title": "Top",
                    "kind": "grid",
                    "options": {
                        "sort": [{"column": amount["id"], "dir": "desc"}],
                        "hidden": [notes],
                        "order": [amount["id"]],
                    },
                },
            )
        )
    ).json()
    by_view = parsed(await export_of(ada, table_id, {"view": view["id"]}))
    assert by_view[0] == ["Amount", "Name", "Status"]
    assert [row[1] for row in by_view[1:]] == ["Bob", "Ann"]
    overridden = parsed(await export_of(ada, table_id, {"view": view["id"], "sort": []}))
    assert [row[1] for row in overridden[1:]] == ["Ann", "Bob"]
    other_table = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "X"}))).json()
    away = await ada.post(f"/api/tables/{other_table['id']}/export", json={"view": view["id"]})
    assert (away.status_code, away.json()) == (422, {"detail": NO_VIEW})


async def test_a_long_table_comes_in_batches_with_each_row_once(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    _, table = await plan_table(ada, team)
    table_id = table["id"]
    await drop_rows(ada, table_id)
    name = column_of(table, "Name")["id"]
    await add_rows(ada, table_id, [{name: f"row {number}"} for number in range(450)])
    rows = parsed(await export_of(ada, table_id))
    assert len(rows) == 451
    assert [row[0] for row in rows[1:]] == [f"row {number}" for number in range(450)]


async def test_the_viewer_may_export_and_outsiders_and_unknown_tables_are_not_found(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    _, table = await plan_table(ada, team)
    table_id = table["id"]
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    assert (await export_of(vic, table_id)).status_code == 200
    outsider = await join("cy")
    unknown = str(uuid4())
    for client, target in ((outsider, table_id), (ada, unknown)):
        response = await client.post(f"/api/tables/{target}/export", json={})
        assert response.status_code == 404


async def test_a_bad_zone_is_refused_with_its_sentence(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    _, table = await plan_table(ada, team)
    response = await ada.post(f"/api/tables/{table['id']}/export", json={"zone": "Nowhere/Here"})
    assert (response.status_code, response.json()) == (422, {"detail": BAD_ZONE})


async def test_a_first_batch_that_runs_out_of_time_is_answered_with_its_sentence(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Canceled(Exception):
        sqlstate = "57014"

    async def slow(*args: object, **kwargs: object) -> None:
        raise DBAPIError("select 1", None, Canceled())

    ada = await join("ada")
    team = await make_team(ada)
    _, table = await plan_table(ada, team)
    monkeypatch.setattr(export, "run", slow)
    response = await ada.post(f"/api/tables/{table['id']}/export", json={})
    assert (response.status_code, response.json()) == (422, {"detail": SLOW})


def test_a_formula_like_text_gets_an_apostrophe_and_other_text_does_not() -> None:
    for text in ("=1+1", "+x", "-x", "@x", "\tx", "\rx", "\nx"):
        assert formula_safe(text) == "'" + text
    for text in ("", "a=b", " =x", "12", "plain"):
        assert formula_safe(text) == text


def test_a_file_name_keeps_letters_and_marks_and_says_the_rest_with_underscores() -> None:
    assert disposition('Plan/Q1 "x"') == (
        "attachment; filename=\"Plan_Q1 _x_.csv\"; filename*=UTF-8''Plan_Q1%20_x_.csv"
    )
    assert disposition("Café") == (
        "attachment; filename=\"Caf_.csv\"; filename*=UTF-8''Caf%C3%A9.csv"
    )
    assert disposition("  ..  ") == (
        "attachment; filename=\"table.csv\"; filename*=UTF-8''table.csv"
    )
    # The name is cut to 100 characters, and each appears twice in the header.
    assert disposition("x" * 150).count("x") == 200


def test_csv_quotes_only_what_needs_quotes() -> None:
    assert encode_rows([["a,b", 'say "hi"', "plain"]]) == b'"a,b","say ""hi""",plain\r\n'


def column(kind: str, options: dict[str, Any] | None = None) -> TableColumn:
    return TableColumn(
        id=uuid4(), table_id=uuid4(), title="Col", kind=kind, options=options or {}, position=1
    )


def test_each_kind_is_written_as_its_name_or_its_value() -> None:
    zone = ZoneInfo("Asia/Kolkata")
    person = uuid4()
    gone = uuid4()
    choice = column("choice", {"choices": [{"id": "c1", "name": "Doing", "colour": "blue"}]})
    names = Names(people={person: "Ann"}, choices=choices_of([choice]))
    plain = column("checkbox")

    def shown(kind: str, value: object, family: str, target: TableColumn | None = None) -> str:
        return as_text(target or column(kind), family, value, names, zone)

    assert shown("checkbox", True, "checkbox") == "Yes"
    assert shown("checkbox", None, "checkbox", plain) == "No"
    assert shown("text", None, "text") == ""
    assert shown("date", "2026-03-01", "date") == "2026-03-01"
    assert shown("date", "2026-03-01T00:00:00+00:00", "moment") == "2026-03-01T05:30:00+05:30"
    assert shown("number", "-3", "number") == "-3"
    assert shown("rating", 4, "number") == "4"
    assert shown("choice", "c1", "choice", choice) == "Doing"
    assert shown("choice", "gone", "choice", choice) == ""
    assert shown("choices", ["c1", "gone"], "choices", choice) == "Doing, "
    assert shown("person", str(person), "person") == "Ann"
    assert shown("person", str(gone), "person") == "Former member"
    assert shown("link", {"rows": [{"id": "r", "name": "Acme"}], "total": 1}, "link") == "Acme"
    assert shown("file", [{"id": "f", "name": "spec.pdf"}], "file") == "spec.pdf"
    assert shown("lookup", {"values": ["x", "y"], "total": 2}, "lookup") == "x, y"
    assert shown("text", "=sum", "text") == "'=sum"
    assert shown("long_text", "=sum", "text") == "'=sum"
    assert shown("text", "=sum", "number") == "=sum"
    assert plain_text(column("text"), "text", "=sum", names, zone) == "=sum"


def test_a_person_is_named_only_when_the_team_holds_them() -> None:
    names = Names(people={}, choices={})
    assert plain_text(column("person"), "person", str(uuid4()), names, ZoneInfo("UTC")) == (
        "Former member"
    )


def test_choices_are_read_only_for_choice_columns() -> None:
    choice = column("choice", {"choices": [{"id": "c1", "name": "Doing", "colour": "blue"}]})
    assert choices_of([column("text"), choice]) == {str(choice.id): {"c1": "Doing"}}
