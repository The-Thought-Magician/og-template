"""Importing a CSV file: a new book, a new table, or an existing table whose columns are paired with
the file's, the cells that do not fit, the limits, and who may import."""

import csv
import io
import json
from collections.abc import Awaitable
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession
from test_teams import Join, add, make_team

from app.config import Settings
from app.imports import MAX_FILE_BYTES
from app.models import TableColumn
from app.tables import csv_import, rows
from app.tables.csv_cells import choices_of, stored
from app.tables.csv_import import (
    IntoBook,
    IntoExisting,
    IntoTable,
    Pairing,
    into_of,
    mapped,
    new_columns,
)
from app.tables.csv_read import read_sheet
from app.tables.kinds import Scope

NOT_THIS_TEAM = "Pick a book of this team."
NOT_TARGET = "Links, people, files and worked-out columns cannot be a target."
PICK_COLUMN = "Pick a column of this table."
PICK_FROM = "Pick each column of the file once."
PICK_TO = "Pick each column of the table once."
WHERE = "Say where the file goes: a new book, a new table or an existing table."
TOO_LARGE = "The file is larger than 20 MB."
NOT_MEMBER = "Your role in this team does not allow that."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.free_team_rows = 5000
    return settings


async def ok(request: Awaitable[Response]) -> Response:
    response = await request
    assert response.status_code in (200, 201, 204), response.text
    return response


def text_of(columns: dict[str, list[str]]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(columns.keys())
    for row in zip(*columns.values(), strict=True):
        writer.writerow(row)
    return out.getvalue().encode()


async def import_into(client: AsyncClient, team: str, raw: bytes, into: dict[str, Any]) -> Response:
    return await client.post(
        f"/api/teams/{team}/import/csv",
        params={"into": json.dumps(into)},
        content=raw,
        headers={"Content-Type": "text/csv"},
    )


async def book_made(client: AsyncClient, team: str, title: str = "Plan") -> dict[str, Any]:
    made = await ok(
        client.post(f"/api/teams/{team}/books", json={"title": title, "colour": "blue"})
    )
    return (await ok(client.get(f"/api/books/{made.json()['id']}"))).json()


async def table_rows(client: AsyncClient, table: str) -> dict[str, Any]:
    return (await ok(client.post(f"/api/tables/{table}/query", json={"limit": 200}))).json()


async def add_column(
    client: AsyncClient, table: str, title: str, kind: str, options: dict[str, Any] | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"title": title, "kind": kind}
    if options is not None:
        body["options"] = options
    return (await ok(client.post(f"/api/tables/{table}/columns", json=body))).json()


def by_title(table: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {column["title"]: column for column in table["columns"]}


async def test_a_file_becomes_a_new_book_with_its_columns_and_rows(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    raw = b"Name,Amount,Done,Pick\nAnn,12.5,yes,Red\nBob,,no,Blue\nCy,1,yes,Red\nDee,2,no,Blue\n"
    response = await import_into(
        ada, team, raw, {"into": "book", "title": "Clients", "colour": "green"}
    )
    assert response.status_code == 201
    made = response.json()
    assert made["rows"] == 4
    assert made["left_out"] == {}
    book = (await ok(ada.get(f"/api/books/{made['book_id']}"))).json()
    assert (book["title"], book["colour"]) == ("Clients", "green")
    [table] = book["tables"]
    assert table["id"] == made["table_id"]
    assert (table["title"], table["rows"]) == ("Clients", 4)
    assert [view["title"] for view in table["views"]] == ["Grid"]
    columns = by_title(table)
    assert {title: column["kind"] for title, column in columns.items()} == {
        "Name": "text",
        "Amount": "number",
        "Done": "checkbox",
        "Pick": "choice",
    }
    assert [choice["name"] for choice in columns["Pick"]["options"]["choices"]] == ["Red", "Blue"]
    red = columns["Pick"]["options"]["choices"][0]["id"]
    shown = (await table_rows(ada, table["id"]))["rows"]
    ann, bob = shown[0]["cells"], shown[1]["cells"]
    assert ann[columns["Amount"]["id"]] == "12.5"
    assert ann[columns["Done"]["id"]] is True
    assert ann[columns["Pick"]["id"]] == red
    assert bob[columns["Amount"]["id"]] is None
    assert bob[columns["Done"]["id"]] is None


async def test_a_file_becomes_a_new_table_of_a_book(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await book_made(ada, team)
    response = await import_into(
        ada, team, b"Item,Qty\nPen,3\n", {"into": "table", "book": book["id"], "title": "Stock"}
    )
    assert response.status_code == 201
    made = response.json()
    assert (made["book_id"], made["rows"], made["left_out"]) == (book["id"], 1, {})
    tables = (await ok(ada.get(f"/api/books/{book['id']}"))).json()["tables"]
    assert [table["title"] for table in tables] == ["Table 1", "Stock"]
    stock = tables[1]
    assert made["table_id"] == stock["id"]
    assert [view["title"] for view in stock["views"]] == ["Grid"]
    assert [column["title"] for column in stock["columns"]] == ["Item", "Qty"]
    assert (await table_rows(ada, stock["id"]))["total"] == 1


async def test_a_file_fills_an_existing_table_by_the_columns_paired_with_it(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await book_made(ada, team)
    table = book["tables"][0]
    columns = by_title(table)
    amount = await add_column(ada, table["id"], "Amount", "number")
    raw = b"Title,Qty,State,Extra\nA,1,Doing,x\nB,x,Nope,y\nC,,To do,z\n\n,,,\n"
    response = await import_into(
        ada,
        team,
        raw,
        {
            "into": "existing",
            "table": table["id"],
            "columns": [
                {"from": "Title", "to": columns["Name"]["id"]},
                {"from": "Qty", "to": amount["id"]},
                {"from": "State", "to": columns["Status"]["id"]},
            ],
        },
    )
    assert response.status_code == 201
    made = response.json()
    assert (made["rows"], made["left_out"]) == (3, {"Amount": 1, "Status": 1})
    assert made["table_id"] == table["id"]
    listed = (await table_rows(ada, table["id"]))["rows"]
    assert len(listed) == 6
    doing = next(c["id"] for c in columns["Status"]["options"]["choices"] if c["name"] == "Doing")
    to_do = next(c["id"] for c in columns["Status"]["options"]["choices"] if c["name"] == "To do")
    first, second, third = (row["cells"] for row in listed[3:])
    assert first[columns["Name"]["id"]] == "A"
    assert first[amount["id"]] == "1"
    assert first[columns["Status"]["id"]] == doing
    assert second[columns["Name"]["id"]] == "B"
    assert second[amount["id"]] is None
    assert second[columns["Status"]["id"]] is None
    assert third[columns["Status"]["id"]] == to_do


async def test_each_value_is_checked_by_the_kind_of_its_column(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await book_made(ada, team)
    table = book["tables"][0]["id"]
    when = await add_column(ada, table, "When", "date", {"time": True})
    flag = await add_column(ada, table, "Flag", "checkbox")
    score = await add_column(ada, table, "Score", "rating")
    mail = await add_column(ada, table, "Mail", "email")
    site = await add_column(ada, table, "Site", "url")
    note = await add_column(ada, table, "Short", "text")
    raw = text_of(
        {
            "Name": ["one", "two", "three"],
            "When": ["2026-01-02", "2026-01-02T10:00:00+02:00", "soon"],
            "Flag": ["yes", "maybe", "no"],
            "Score": ["4", "9", "x"],
            "Mail": ["a@b.example", "nope", ""],
            "Site": ["https://a.example", "ftp://x", ""],
            "Short": ["ok", "line\nbreak", ""],
        }
    )
    pairs = [
        {"from": "Name", "to": by_title(book["tables"][0])["Name"]["id"]},
        {"from": "When", "to": when["id"]},
        {"from": "Flag", "to": flag["id"]},
        {"from": "Score", "to": score["id"]},
        {"from": "Mail", "to": mail["id"]},
        {"from": "Site", "to": site["id"]},
        {"from": "Short", "to": note["id"]},
    ]
    response = await import_into(
        ada, team, raw, {"into": "existing", "table": table, "columns": pairs}
    )
    assert response.status_code == 201
    made = response.json()
    assert made["rows"] == 3
    assert made["left_out"] == {"When": 1, "Flag": 1, "Score": 2, "Mail": 1, "Site": 1}
    listed = (await table_rows(ada, table))["rows"]
    one, two, three = (row["cells"] for row in listed[3:])
    assert one[when["id"]] == "2026-01-02T00:00:00+00:00"
    assert two[when["id"]] == "2026-01-02T08:00:00+00:00"
    assert three[when["id"]] is None
    assert one[flag["id"]] is True
    assert two[flag["id"]] is None
    assert one[score["id"]] == 4
    assert one[mail["id"]] == "a@b.example"
    assert one[site["id"]] == "https://a.example"
    assert one[note["id"]] == "ok"
    # A text column keeps a line break: only a long text is split into lines.
    assert two[note["id"]] == "line\nbreak"


async def test_a_file_that_is_too_large_or_empty_is_refused_before_it_is_read(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    large = await import_into(
        ada, team, b" " * (MAX_FILE_BYTES + 1), {"into": "book", "title": "X", "colour": "blue"}
    )
    assert (large.status_code, large.json()) == (413, {"detail": TOO_LARGE})
    empty = await import_into(ada, team, b"", {"into": "book", "title": "X", "colour": "blue"})
    assert (empty.status_code, empty.json()) == (422, {"detail": "The file is empty."})


async def test_the_destination_is_read_before_the_file(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    for into in ("nope", '{"into": "sheet"}', '{"into": "book", "title": "X"}'):
        response = await ada.post(
            f"/api/teams/{team}/import/csv", params={"into": into}, content=b"a\n1\n"
        )
        assert (response.status_code, response.json()) == (422, {"detail": WHERE})


async def test_a_viewer_is_refused_and_outsiders_and_unknown_books_are_not_found(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await book_made(ada, team)
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    raw = b"Name\na\n"
    refused = await import_into(vic, team, raw, {"into": "book", "title": "X", "colour": "blue"})
    assert (refused.status_code, refused.json()) == (403, {"detail": NOT_MEMBER})
    outsider = await join("cy")
    unknown_team = await import_into(
        outsider, team, raw, {"into": "book", "title": "X", "colour": "blue"}
    )
    assert unknown_team.status_code == 404
    target = {"into": "table", "book": str(uuid4()), "title": "X"}
    assert (await import_into(ada, team, raw, target)).status_code == 404
    other = await book_made(ada, await make_team(ada, "Other"))
    wrong = await import_into(ada, team, raw, {"into": "table", "book": other["id"], "title": "X"})
    assert (wrong.status_code, wrong.json()) == (422, {"detail": NOT_THIS_TEAM})
    table = book["tables"][0]["id"]
    other_team = await make_team(ada, "Second")
    crossed = await import_into(
        ada,
        other_team,
        raw,
        {"into": "existing", "table": table, "columns": []},
    )
    assert (crossed.status_code, crossed.json()) == (422, {"detail": NOT_THIS_TEAM})


async def test_the_pairs_of_an_existing_table_are_checked(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await book_made(ada, team)
    table = book["tables"][0]
    columns = by_title(table)
    created = await add_column(ada, table["id"], "Made", "created_at")
    name = columns["Name"]["id"]

    async def refused(pairs: list[dict[str, Any]]) -> tuple[int, Any]:
        response = await import_into(
            ada,
            team,
            b"Title,Qty\na,1\n",
            {"into": "existing", "table": table["id"], "columns": pairs},
        )
        return response.status_code, response.json()

    assert await refused([{"from": "Nope", "to": name}]) == (
        422,
        {"detail": "The file has no column called Nope."},
    )
    assert await refused(
        [{"from": "Title", "to": name}, {"from": "Title", "to": columns["Notes"]["id"]}]
    ) == (422, {"detail": PICK_FROM})
    assert await refused([{"from": "Title", "to": str(uuid4())}]) == (
        422,
        {"detail": PICK_COLUMN},
    )
    assert await refused([{"from": "Title", "to": created["id"]}]) == (422, {"detail": NOT_TARGET})
    assert await refused([{"from": "Title", "to": name}, {"from": "Qty", "to": name}]) == (
        422,
        {"detail": PICK_TO},
    )


async def test_a_person_or_a_link_column_cannot_be_a_target(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await book_made(ada, team)
    table = book["tables"][0]["id"]
    person = await add_column(ada, table, "Owner", "person")
    other = (await ok(ada.post(f"/api/books/{book['id']}/tables", json={"title": "Other"}))).json()
    link = await add_column(ada, table, "Other link", "link", {"table": other["id"]})
    for column in (person, link):
        response = await import_into(
            ada,
            team,
            b"Title\na\n",
            {
                "into": "existing",
                "table": table,
                "columns": [{"from": "Title", "to": column["id"]}],
            },
        )
        assert (response.status_code, response.json()) == (422, {"detail": NOT_TARGET})


async def test_a_new_book_is_not_made_past_the_book_limit(
    join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    monkeypatch.setattr(csv_import, "BOOKS_PER_TEAM", 0)
    refused = await import_into(
        ada, team, b"a\n1\n", {"into": "book", "title": "X", "colour": "blue"}
    )
    assert (refused.status_code, refused.json()) == (409, {"detail": "A team holds 0 books."})
    assert (await ok(ada.get(f"/api/teams/{team}/books"))).json() == []


async def test_a_template_does_not_count_against_the_book_limit_of_an_import(
    join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    monkeypatch.setattr(csv_import, "BOOKS_PER_TEAM", 2)
    book = await book_made(ada, team)
    await ok(ada.post(f"/api/books/{book['id']}/template"))
    first = await import_into(
        ada, team, b"a\n1\n", {"into": "book", "title": "X", "colour": "blue"}
    )
    assert first.status_code == 201
    refused = await import_into(
        ada, team, b"a\n1\n", {"into": "book", "title": "Y", "colour": "blue"}
    )
    assert (refused.status_code, refused.json()) == (409, {"detail": "A team holds 2 books."})


async def test_a_book_is_not_given_more_tables_than_its_limit(
    join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await book_made(ada, team)
    monkeypatch.setattr(csv_import, "TABLES_PER_BOOK", 1)
    refused = await import_into(
        ada, team, b"a\n1\n", {"into": "table", "book": book["id"], "title": "X"}
    )
    assert (refused.status_code, refused.json()) == (409, {"detail": "A book holds 1 tables."})


async def test_a_free_team_takes_no_more_rows_than_its_limit(
    join: Join, settings: Settings
) -> None:
    settings.free_team_rows = 2
    ada = await join("ada")
    team = await make_team(ada)
    refused = await import_into(
        ada, team, b"a\n1\n2\n3\n", {"into": "book", "title": "X", "colour": "blue"}
    )
    assert refused.status_code == 409
    assert refused.json() == {
        "detail": "A free team holds 2 rows in all its books. Upgrade to Pro, or delete rows."
    }
    assert (await ok(ada.get(f"/api/teams/{team}/books"))).json() == []


async def test_a_table_takes_no_more_rows_than_its_limit(
    join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await book_made(ada, team)
    monkeypatch.setattr(rows, "ROWS_PER_TABLE", 2)
    refused = await import_into(
        ada,
        team,
        b"Name\na\nb\nc\n",
        {
            "into": "existing",
            "table": book["tables"][0]["id"],
            "columns": [{"from": "Name", "to": by_title(book["tables"][0])["Name"]["id"]}],
        },
    )
    assert (refused.status_code, refused.json()) == (409, {"detail": "A table holds 2 rows."})


async def test_a_file_of_many_rows_is_written_in_batches(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    raw = text_of({"Name": [f"row {number}" for number in range(2500)]})
    response = await import_into(
        ada, team, raw, {"into": "book", "title": "Long", "colour": "blue"}
    )
    assert response.status_code == 201
    assert response.json()["rows"] == 2500
    table = response.json()["table_id"]
    assert (await table_rows(ada, table))["total"] == 2500


async def test_a_file_with_more_than_a_hundred_columns_is_refused(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    header = ",".join(f"C{number}" for number in range(101))
    refused = await import_into(
        ada, team, header.encode(), {"into": "book", "title": "X", "colour": "blue"}
    )
    assert refused.status_code == 422
    assert refused.json() == {"detail": "A table holds 100 columns. This file has 101."}


def test_the_destination_keeps_its_kind_and_its_fields() -> None:
    book = into_of('{"into": "book", "title": "X", "colour": "red"}')
    assert isinstance(book, IntoBook) and book.title == "X"
    table = into_of(f'{{"into": "table", "book": "{uuid4()}", "title": "X"}}')
    assert isinstance(table, IntoTable) and table.title == "X"
    existing = into_of(
        f'{{"into": "existing", "table": "{uuid4()}", '
        f'"columns": [{{"from": "a", "to": "{uuid4()}"}}]}}'
    )
    assert isinstance(existing, IntoExisting)
    assert isinstance(existing.columns[0], Pairing)
    assert existing.columns[0].from_ == "a"
    with pytest.raises(HTTPException) as refused:
        into_of('{"into": "existing", "table": "x", "columns": []}')
    assert refused.value.status_code == 422


def test_each_new_column_keeps_the_order_of_the_file_and_the_guess() -> None:
    sheet = read_sheet(b"Name,Qty\nAnn,1\n")
    columns, targets = new_columns(uuid4(), sheet)
    assert [column.position for column in columns] == [1, 2]
    assert [target.index for target in targets] == [0, 1]
    assert [column.kind for column in columns] == ["text", "number"]


def column(title: str, kind: str, column_id: str | None = None) -> TableColumn:
    return TableColumn(
        id=column_id or uuid4(),
        table_id=uuid4(),
        title=title,
        kind=kind,
        options={},
        position=1,
    )


def test_a_mapping_is_checked_and_each_target_is_used_once() -> None:
    sheet = read_sheet(b"Name,Qty\nAnn,1\n")
    name = column("Name", "text")
    qty = column("Qty", "number")
    pairs = [Pairing.model_validate({"from": "Qty", "to": str(qty.id)})]
    [target] = mapped(sheet, [name, qty], pairs)
    assert (target.title, target.index, target.kind) == ("Qty", 1, "number")
    with pytest.raises(HTTPException) as worked:
        mapped(
            sheet,
            [column("Made", "formula")],
            [Pairing.model_validate({"from": "Qty", "to": str(uuid4())})],
        )
    assert worked.value.detail == PICK_COLUMN
    made = column("Made", "rollup")
    with pytest.raises(HTTPException) as refused:
        mapped(sheet, [made], [Pairing.model_validate({"from": "Qty", "to": str(made.id)})])
    assert refused.value.detail == NOT_TARGET


def test_choices_are_found_by_name_whole_or_in_parts() -> None:
    options = {
        "choices": [
            {"id": "c1", "name": "Red", "colour": "red"},
            {"id": "c2", "name": "Blue", "colour": "blue"},
            {"id": "c3", "name": "A, B", "colour": "grey"},
        ]
    }
    assert choices_of(options, "red") == ["c1"]
    assert choices_of(options, "A, B") == ["c3"]
    assert choices_of(options, "Red, blue") == ["c1", "c2"]
    with pytest.raises(ValueError, match="Pick choices from the list"):
        choices_of(options, "Red, Pink")


async def test_each_kind_stores_what_the_text_means_or_refuses_it() -> None:
    scope = Scope(cast(AsyncSession, None), uuid4())
    options = {"choices": [{"id": "c1", "name": "Red", "colour": "red"}]}
    assert await stored(scope, "text", {}, "") is None
    assert await stored(scope, "checkbox", {}, "Yes") is True
    assert await stored(scope, "checkbox", {}, "no") is None
    with pytest.raises(ValueError, match="Tick it or leave it empty"):
        await stored(scope, "checkbox", {}, "maybe")
    assert await stored(scope, "choice", options, "RED") == "c1"
    with pytest.raises(ValueError, match="Pick one of the choices"):
        await stored(scope, "choice", options, "Pink")
    assert await stored(scope, "choices", options, "Red") == ["c1"]
    with pytest.raises(ValueError, match="Pick each choice once"):
        await stored(scope, "choices", options, "Red, Red")
    assert await stored(scope, "date", {"time": False}, "2026-01-02") == "2026-01-02"
    with pytest.raises(ValueError, match="Use a date like"):
        await stored(scope, "date", {"time": False}, "01/02/2026")
    assert await stored(scope, "date", {"time": True}, "2026-01-02") == "2026-01-02T00:00:00+00:00"
    assert (
        await stored(scope, "date", {"time": True}, "2026-01-02T10:00:00+02:00")
        == "2026-01-02T08:00:00+00:00"
    )
    with pytest.raises(ValueError, match="Use a time zone"):
        await stored(scope, "date", {"time": True}, "2026-01-02T10:00:00")
    with pytest.raises(ValueError, match="Use a number"):
        await stored(scope, "number", {"decimals": 0, "sign": ""}, "1,5")
    assert await stored(scope, "rating", {}, "4") == 4
    with pytest.raises(ValueError, match="Use ordinary characters"):
        await stored(scope, "text", {}, "a\x00b")
