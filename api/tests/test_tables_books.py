"""Books, their tables and their columns, and who may use each route."""

from collections.abc import Awaitable
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from live_fake import Silent, use
from sqlalchemy import event, select
from test_teams import Join, add, make_pro, make_team, user_id

from app.config import Settings
from app.main import create_app
from app.models import BookTable, TableColumn, TableRow
from app.tables import books, columns, tables
from app.teams import RANK

Route = tuple[str, str, dict[str, Any] | None, str, int]

ROUTES: list[Route] = [
    ("GET", "/api/teams/{team}/books", None, "viewer", 200),
    ("POST", "/api/teams/{team}/books", {"title": "Next", "colour": "blue"}, "member", 201),
    ("GET", "/api/books/{book}", None, "viewer", 200),
    ("POST", "/api/books/{book}", {"title": "Renamed"}, "member", 204),
    ("DELETE", "/api/books/{book}", None, "owner", 204),
    ("POST", "/api/books/{book}/tables", {"title": "More"}, "member", 201),
    ("POST", "/api/tables/{table}", {"title": "Renamed"}, "member", 204),
    ("POST", "/api/tables/{table}/move", {"before": None}, "member", 204),
    ("DELETE", "/api/tables/{table}", None, "member", 204),
    ("POST", "/api/tables/{table}/columns", {"title": "Extra", "kind": "text"}, "member", 201),
    ("POST", "/api/columns/{column}", {"title": "Renamed"}, "member", 204),
    ("POST", "/api/columns/{column}/move", {"before": None}, "member", 204),
    ("DELETE", "/api/columns/{column}", None, "member", 204),
]


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


@pytest.fixture(params=ROUTES, ids=lambda route: f"{route[0]} {route[1]}")
def route(request: pytest.FixtureRequest) -> Route:
    return cast(Route, request.param)


@pytest.fixture(params=["owner", "member", "viewer", "outsider", "unknown"])
def who(request: pytest.FixtureRequest) -> str:
    return cast(str, request.param)


async def ok(request: Awaitable[Response]) -> Response:
    response = await request
    assert response.status_code in (200, 201, 204), response.text
    return response


async def make_book(client: AsyncClient, team: str, title: str = "Plan") -> str:
    response = await ok(
        client.post(f"/api/teams/{team}/books", json={"title": title, "colour": "blue"})
    )
    return str(response.json()["id"])


async def shown(client: AsyncClient, book: str) -> dict[str, Any]:
    return (await ok(client.get(f"/api/books/{book}"))).json()


async def first_table(app: FastAPI, book: str) -> str:
    async with app.state.sessions() as session:
        found = await session.scalar(
            select(BookTable.id).where(BookTable.book_id == book, BookTable.position == 1)
        )
    assert found is not None
    return str(found)


async def column_named(app: FastAPI, table: str, title: str) -> str:
    async with app.state.sessions() as session:
        found = await session.scalar(
            select(TableColumn.id).where(TableColumn.table_id == table, TableColumn.title == title)
        )
    assert found is not None
    return str(found)


async def column_kind(app: FastAPI, column: str) -> str:
    async with app.state.sessions() as session:
        found = await session.scalar(select(TableColumn.kind).where(TableColumn.id == column))
    assert found is not None
    return found


async def column_count(app: FastAPI, table: str) -> int:
    async with app.state.sessions() as session:
        found = await session.scalars(select(TableColumn.id).where(TableColumn.table_id == table))
        return len(list(found))


async def put_cells(app: FastAPI, table: str, column: str, values: list[Any]) -> None:
    """One row for each value, holding it under the column. None leaves the cell empty."""
    async with app.state.sessions.begin() as session:
        for position, value in enumerate(values, 1):
            cells = {} if value is None else {column: value}
            session.add(TableRow(table_id=table, position=position, cells=cells))


async def cells_of(app: FastAPI, table: str) -> list[dict[str, Any]]:
    async with app.state.sessions() as session:
        return list(await session.scalars(select(TableRow.cells).where(TableRow.table_id == table)))


def kept_cells(cells: list[dict[str, Any]], column: str) -> list[Any]:
    return [cell[column] for cell in cells if column in cell]


async def column_named_or_new(
    client: AsyncClient, table: str, title: str, kind: str, options: dict[str, Any] | None = None
) -> str:
    body = {"title": title, "kind": kind, "options": options or {}}
    return str((await ok(client.post(f"/api/tables/{table}/columns", json=body))).json()["id"])


async def setup(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str, str]:
    """Ada owns a team with a book. Returns her client, the team, the book and its first table."""
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    return ada, team, book, await first_table(app, book)


async def test_a_new_book_comes_with_one_table_three_columns_and_three_rows(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    made = await ok(ada.post(f"/api/teams/{team}/books", json={"title": "Plan", "colour": "blue"}))
    assert made.status_code == 201
    assert made.json()["title"] == "Plan"
    assert made.json()["archived"] is False
    book = await shown(ada, made.json()["id"])
    [table] = book["tables"]
    assert (table["title"], table["rows"]) == ("Table 1", 3)
    assert [(c["title"], c["kind"]) for c in table["columns"]] == [
        ("Name", "text"),
        ("Notes", "long_text"),
        ("Status", "choice"),
    ]
    choices = table["columns"][2]["options"]["choices"]
    assert [choice["name"] for choice in choices] == ["To do", "Doing", "Done"]


@pytest.mark.parametrize("title", ["", "   ", "a\x07b", "x" * 201])
async def test_a_book_title_must_be_readable(join: Join, title: str) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    response = await ada.post(f"/api/teams/{team}/books", json={"title": title, "colour": "blue"})
    assert response.status_code == 422


async def test_books_are_listed_oldest_first_and_archived_ones_too(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    first = await make_book(ada, team, "First")
    second = await make_book(ada, team, "Second")
    await ok(ada.post(f"/api/books/{first}", json={"archived": True}))
    listed = (await ok(ada.get(f"/api/teams/{team}/books"))).json()
    assert [(book["id"], book["archived"]) for book in listed] == [(first, True), (second, False)]


async def test_a_book_is_renamed_recoloured_archived_and_deleted(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    url = f"/api/books/{book}"
    await ok(ada.post(url, json={"title": "Road", "colour": "pink"}))
    await ok(ada.post(url, json={"archived": True}))
    info = await shown(ada, book)
    assert (info["title"], info["colour"], info["archived"]) == ("Road", "pink", True)
    assert (await ada.post(url, json={"colour": "black"})).status_code == 422
    await ok(ada.delete(url))
    assert (await ada.get(url)).status_code == 404


async def test_a_team_holds_a_limited_number_of_books(
    monkeypatch: pytest.MonkeyPatch, join: Join
) -> None:
    monkeypatch.setattr(books, "BOOKS_PER_TEAM", 2)
    ada = await join("ada")
    team = await make_team(ada)
    await make_book(ada, team)
    await make_book(ada, team)
    response = await ada.post(f"/api/teams/{team}/books", json={"title": "Third", "colour": "blue"})
    assert (response.status_code, response.json()) == (409, {"detail": "A team holds 2 books."})


async def test_two_books_made_at_once_for_the_last_place_give_one(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, join: Join
) -> None:
    from test_teams import codes_of, together

    monkeypatch.setattr(books, "BOOKS_PER_TEAM", 1)
    ada = await join("ada")
    team = await make_team(ada)
    body = {"title": "Next", "colour": "blue"}
    url = f"/api/teams/{team}/books"
    answers = await together(app, "books", ada.post(url, json=body), ada.post(url, json=body))
    assert codes_of(answers) == [201, 409]


async def test_reading_a_book_takes_the_same_queries_for_one_table_and_ten(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table = await setup(join, app)
    statements: list[str] = []
    engine = app.state.sessions.kw["bind"].sync_engine

    def seen(connection: object, cursor: object, statement: str, *rest: object) -> None:
        statements.append(statement)

    async def count_reads() -> int:
        statements.clear()
        await ok(ada.get(f"/api/books/{book}"))
        return len(statements)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        before = await count_reads()
        for number in range(9):
            await ok(ada.post(f"/api/books/{book}/tables", json={"title": f"T{number}"}))
            await ok(
                ada.post(
                    f"/api/tables/{table}/columns", json={"title": f"C{number}", "kind": "text"}
                )
            )
        after = await count_reads()
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert before == after


async def test_every_role_on_every_book_route(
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
    column = await column_named(app, table, "Notes")
    ids = {"book": book, "table": table, "column": column}
    if who == "unknown":
        ids = {key: str(uuid4()) for key in ids}
    url = path.format(team=uuid4() if who == "unknown" else team, **ids)

    response = await clients[who].request(method, url, json=body)

    if who in ("outsider", "unknown"):
        assert response.status_code == 404, response.text
    elif RANK[who] < RANK[lowest]:
        assert response.status_code == 403, response.text
    else:
        assert response.status_code == done, response.text


async def test_signed_out_visitors_are_refused(client: AsyncClient) -> None:
    for method, path, body, _, _ in ROUTES:
        url = path.format(team=uuid4(), book=uuid4(), table=uuid4(), column=uuid4())
        response = await client.request(method, url, json=body)
        assert response.status_code == 401, url


async def test_the_book_routes_are_off_until_tables_are_turned_on(settings: Settings) -> None:
    for enabled in (False, True):
        settings.tables_enabled = enabled
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
        ):
            response = await client.get(f"/api/books/{uuid4()}")
            assert response.status_code == (401 if enabled else 404)


async def test_ids_in_a_body_from_another_book_or_team_are_refused(
    app: FastAPI, join: Join
) -> None:
    ada, team, book, table = await setup(join, app)
    other_book = await make_book(ada, team, "Other")
    other_table = await first_table(app, other_book)
    column = await column_named(app, table, "Notes")
    other_column = await column_named(app, other_table, "Notes")
    outsider = await join("outsider")
    foreign_book = await make_book(outsider, await make_team(outsider), "Foreign")
    foreign_table = await first_table(app, foreign_book)
    foreign_column = await column_named(app, foreign_table, "Notes")
    for url, before in (
        (f"/api/tables/{table}/move", other_table),
        (f"/api/tables/{table}/move", foreign_table),
        (f"/api/columns/{column}/move", other_column),
        (f"/api/columns/{column}/move", foreign_column),
    ):
        response = await ada.post(url, json={"before": before})
        assert response.status_code == 422, url


async def test_a_book_change_tells_the_team_with_kind_book(app: FastAPI, join: Join) -> None:
    platform = use(app, Silent())
    ada, _, book, _ = await setup(join, app)
    platform.sent.clear()
    await ok(ada.post(f"/api/books/{book}", json={"title": "Renamed"}))
    channel = f"private-user-{await user_id(app, 'ada')}"
    assert platform.sent == [(channel, "changed", {"kind": "book", "id": book})]


async def test_tables_are_made_renamed_moved_and_deleted(app: FastAPI, join: Join) -> None:
    ada, _, book, first = await setup(join, app)
    made = await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Two"}))
    second = made.json()["id"]
    await ok(ada.post(f"/api/tables/{second}", json={"title": "Second"}))
    await ok(ada.post(f"/api/tables/{second}/move", json={"before": first}))
    assert [t["title"] for t in (await shown(ada, book))["tables"]] == ["Second", "Table 1"]
    await ok(ada.post(f"/api/tables/{second}/move", json={"before": None}))
    assert [t["title"] for t in (await shown(ada, book))["tables"]] == ["Table 1", "Second"]
    await ok(ada.delete(f"/api/tables/{second}"))
    assert [t["title"] for t in (await shown(ada, book))["tables"]] == ["Table 1"]


async def test_a_book_holds_a_limited_number_of_tables(
    monkeypatch: pytest.MonkeyPatch, join: Join, app: FastAPI
) -> None:
    monkeypatch.setattr(tables, "TABLES_PER_BOOK", 2)
    ada, _, book, _ = await setup(join, app)
    await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Two"}))
    response = await ada.post(f"/api/books/{book}/tables", json={"title": "Three"})
    assert (response.status_code, response.json()) == (
        409,
        {"detail": "A book holds 2 tables."},
    )


async def test_a_table_title_must_be_readable(app: FastAPI, join: Join) -> None:
    ada, _, book, table = await setup(join, app)
    response = await ada.post(f"/api/books/{book}/tables", json={"title": "\x07"})
    assert response.status_code == 422
    assert (await ada.post(f"/api/tables/{table}", json={"title": ""})).status_code == 422


async def test_a_column_title_is_unique_in_its_table_whatever_the_case(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table = await setup(join, app)
    response = await ada.post(
        f"/api/tables/{table}/columns", json={"title": "NOTES", "kind": "url"}
    )
    assert (response.status_code, response.json()) == (
        409,
        {"detail": "A column in this table already has that title."},
    )
    notes = await column_named(app, table, "Notes")
    response = await ada.post(f"/api/columns/{notes}", json={"title": "status"})
    assert response.status_code == 409


@pytest.mark.parametrize(
    ("kind", "options"),
    [
        ("text", {}),
        ("long_text", {}),
        ("number", {"decimals": 2, "sign": "$"}),
        ("checkbox", {}),
        ("date", {"time": True}),
        ("choice", {"choices": [{"name": "Red", "colour": "red"}]}),
        ("choices", {"choices": [{"name": "Red", "colour": "red"}]}),
        ("person", {}),
        ("url", {}),
        ("email", {}),
        ("phone", {}),
        ("rating", {}),
        ("created_at", {}),
        ("updated_at", {}),
        ("created_by", {}),
    ],
)
async def test_each_kind_can_be_added_with_its_options(
    app: FastAPI, join: Join, kind: str, options: dict[str, Any]
) -> None:
    ada, _, _, table = await setup(join, app)
    body = {"title": f"Made {kind}", "kind": kind, "options": options}
    response = await ok(ada.post(f"/api/tables/{table}/columns", json=body))
    assert response.status_code == 201
    assert response.json()["kind"] == kind


async def test_file_columns_need_files_to_be_on(app: FastAPI, join: Join) -> None:
    ada, _, _, table = await setup(join, app)
    response = await ada.post(
        f"/api/tables/{table}/columns", json={"title": "Docs", "kind": "file"}
    )
    assert response.status_code == 422


async def test_options_are_strict_for_their_kind(app: FastAPI, join: Join) -> None:
    ada, _, _, table = await setup(join, app)
    one = {"name": "A", "colour": "blue"}
    refused: list[tuple[str, dict[str, Any]]] = [
        ("text", {"extra": 1}),
        ("number", {"decimals": 7}),
        ("number", {"sign": "x"}),
        ("date", {"time": "yes"}),
        ("choice", {"choices": [{**one, "extra": 1}]}),
        ("choice", {"choices": [{"name": "A", "colour": "black"}]}),
        ("choice", {"choices": [{**one, "id": str(uuid4())}] * 2}),
        ("choice", {"choices": [one] * 201}),
        ("link", {}),
        ("text", {"choices": []}),
    ]
    for number, (kind, options) in enumerate(refused):
        body = {"title": f"Bad {number}", "kind": kind, "options": options}
        response = await ada.post(f"/api/tables/{table}/columns", json=body)
        assert response.status_code == 422, (kind, options)


async def test_a_table_holds_a_limited_number_of_columns(
    monkeypatch: pytest.MonkeyPatch, app: FastAPI, join: Join
) -> None:
    monkeypatch.setattr(columns, "COLUMNS_PER_TABLE", 3)
    ada, _, _, table = await setup(join, app)
    response = await ada.post(f"/api/tables/{table}/columns", json={"title": "Four", "kind": "url"})
    assert (response.status_code, response.json()) == (
        409,
        {"detail": "A table holds 3 columns."},
    )


async def test_the_first_column_is_a_name_kind_and_cannot_be_deleted(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table = await setup(join, app)
    name = await column_named(app, table, "Name")
    notes = await column_named(app, table, "Notes")
    assert (await ada.delete(f"/api/columns/{name}")).status_code == 422
    assert (await ada.post(f"/api/columns/{name}", json={"kind": "url"})).status_code == 422
    assert (await ada.post(f"/api/columns/{notes}/move", json={"before": name})).status_code == 422
    assert (await ada.post(f"/api/columns/{name}/move", json={"before": None})).status_code == 422
    assert (await ada.post(f"/api/columns/{notes}/move", json={"before": None})).status_code == 204
    assert (await ada.post(f"/api/columns/{name}", json={"kind": "number"})).status_code == 204


async def test_a_link_makes_a_partner_in_the_other_table_that_goes_with_it(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table = await setup(join, app)
    clients = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Clients"}))).json()
    body = {"title": "Client", "kind": "link", "options": {"table": clients["id"]}}
    link = (await ok(ada.post(f"/api/tables/{table}/columns", json=body))).json()
    assert await column_count(app, clients["id"]) == 2
    assert await column_named(app, clients["id"], "Table 1")
    await ok(ada.delete(f"/api/columns/{link['id']}"))
    assert await column_count(app, clients["id"]) == 1


async def test_a_link_needs_a_table_of_the_same_book(app: FastAPI, join: Join) -> None:
    ada, team, book, table = await setup(join, app)
    foreign = await make_book(ada, team, "Other")
    body = {"title": "Away", "kind": "link", "options": {"table": await first_table(app, foreign)}}
    response = await ada.post(f"/api/tables/{table}/columns", json=body)
    assert response.status_code == 422


async def test_deleting_a_table_removes_the_links_that_lead_to_it_and_their_partners(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table = await setup(join, app)
    made = await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Clients"}))
    clients = made.json()["id"]
    body = {"title": "Client", "kind": "link", "options": {"table": clients}}
    await ok(ada.post(f"/api/tables/{table}/columns", json=body))
    assert await column_count(app, clients) == 2
    await ok(ada.delete(f"/api/tables/{clients}"))
    assert await column_count(app, table) == 3


async def test_a_dry_change_of_kind_counts_what_would_be_lost_and_changes_nothing(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    await put_cells(app, table, notes, ["12", "twelve", None, "3.5"])
    response = await ok(ada.post(f"/api/columns/{notes}?dry=true", json={"kind": "number"}))
    assert response.json() == {"lost": 1}
    assert await column_kind(app, notes) == "long_text"


async def test_a_change_of_kind_converts_what_it_can(app: FastAPI, join: Join) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    await put_cells(app, table, notes, ["12", "twelve", None, "3.5"])
    body = {"kind": "number", "options": {"decimals": 1}}
    await ok(ada.post(f"/api/columns/{notes}", json=body))
    kept = sorted(cell[notes] for cell in await cells_of(app, table) if notes in cell)
    assert kept == ["12", "3.5"]
    assert await column_kind(app, notes) == "number"


async def test_removing_a_choice_counts_the_cells_that_hold_it_and_clears_them(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table = await setup(join, app)
    status = await column_named(app, table, "Status")
    info = await shown(ada, book)
    todo, _, done = info["tables"][0]["columns"][2]["options"]["choices"]
    await put_cells(app, table, status, [todo["id"], done["id"], todo["id"]])
    keep = [{"id": done["id"], "name": "Done", "colour": "green"}]
    dry = await ok(ada.post(f"/api/columns/{status}?dry=true", json={"options": {"choices": keep}}))
    assert dry.json() == {"lost": 2}
    await ok(ada.post(f"/api/columns/{status}", json={"options": {"choices": keep}}))
    kept_cells = [cell[status] for cell in await cells_of(app, table) if status in cell]
    assert kept_cells == [done["id"]]


async def test_a_change_of_kind_for_a_link_is_refused(app: FastAPI, join: Join) -> None:
    ada, _, book, table = await setup(join, app)
    clients = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Clients"}))).json()
    body = {"title": "Client", "kind": "link", "options": {"table": clients["id"]}}
    link = (await ok(ada.post(f"/api/tables/{table}/columns", json=body))).json()["id"]
    assert (await ada.post(f"/api/columns/{link}", json={"kind": "text"})).status_code == 422


async def test_a_column_with_no_change_counts_nothing_and_is_kept(app: FastAPI, join: Join) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    dry = await ok(ada.post(f"/api/columns/{notes}?dry=true", json={}))
    assert dry.json() == {"lost": 0}
    assert (await ada.post(f"/api/columns/{notes}", json={})).status_code == 204


async def test_moving_and_deleting_columns_keeps_the_rest_in_order(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    status = await column_named(app, table, "Status")
    await ok(ada.post(f"/api/columns/{status}/move", json={"before": notes}))
    await ok(ada.delete(f"/api/columns/{notes}"))
    titles = [c["title"] for c in (await shown(ada, book))["tables"][0]["columns"]]
    assert titles == ["Name", "Status"]


async def test_an_unknown_kind_is_refused(app: FastAPI, join: Join) -> None:
    ada, _, _, table = await setup(join, app)
    response = await ada.post(
        f"/api/tables/{table}/columns", json={"title": "Calc", "kind": "formula"}
    )
    assert response.status_code == 422


async def test_a_linked_table_already_holding_the_title_gives_the_partner_the_next_number(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table = await setup(join, app)
    clients = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Clients"}))).json()
    url = f"/api/tables/{clients['id']}/columns"
    await ok(ada.post(url, json={"title": "Table 1", "kind": "url"}))
    body = {"title": "Link", "kind": "link", "options": {"table": clients["id"]}}
    await ok(ada.post(f"/api/tables/{table}/columns", json=body))
    titles = [c["title"] for c in (await shown(ada, book))["tables"][1]["columns"]]
    assert titles == ["Name", "Table 1", "Table 1 2"]


async def test_a_new_table_takes_more_columns_after_its_name(app: FastAPI, join: Join) -> None:
    ada, _, book, _ = await setup(join, app)
    made = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "More"}))).json()["id"]
    await ok(ada.post(f"/api/tables/{made}/columns", json={"title": "Url", "kind": "url"}))
    assert await column_count(app, made) == 2


async def test_link_options_cannot_change_on_a_link(app: FastAPI, join: Join) -> None:
    ada, _, book, table = await setup(join, app)
    clients = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Clients"}))).json()
    body = {"title": "Client", "kind": "link", "options": {"table": clients["id"]}}
    link = (await ok(ada.post(f"/api/tables/{table}/columns", json=body))).json()["id"]
    response = await ada.post(f"/api/columns/{link}", json={"options": {"table": clients["id"]}})
    assert response.status_code == 422
    assert (await ada.post(f"/api/columns/{link}", json={"title": "Customer"})).status_code == 204


async def test_a_table_can_be_changed_without_a_title(app: FastAPI, join: Join) -> None:
    ada, _, book, table = await setup(join, app)
    assert (await ada.post(f"/api/tables/{table}", json={})).status_code == 204
    assert (await shown(ada, book))["tables"][0]["title"] == "Table 1"


async def test_a_date_changes_its_time_and_keeps_its_day_in_the_zone(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table = await setup(join, app)
    due = await column_named_or_new(ada, table, "Due", "date")
    await put_cells(app, table, due, ["2026-03-05"])
    url = f"/api/columns/{due}"
    await ok(ada.post(url, json={"options": {"time": True}, "zone": "Asia/Kolkata"}))
    assert kept_cells(await cells_of(app, table), due) == ["2026-03-04T18:30:00+00:00"]
    await ok(ada.post(url, json={"options": {"time": False}, "zone": "Asia/Kolkata"}))
    assert kept_cells(await cells_of(app, table), due) == ["2026-03-05"]


async def test_a_time_without_a_zone_is_its_day_in_utc(app: FastAPI, join: Join) -> None:
    ada, _, _, table = await setup(join, app)
    due = await column_named_or_new(ada, table, "Due", "date", {"time": True})
    await put_cells(app, table, due, ["2026-03-05T23:30:00+00:00"])
    response = await ada.post(f"/api/columns/{due}", json={"options": {"time": False}})
    assert response.status_code == 204
    assert kept_cells(await cells_of(app, table), due) == ["2026-03-05"]
    response = await ada.post(
        f"/api/columns/{due}", json={"options": {"time": True}, "zone": "Nowhere/Town"}
    )
    assert (response.status_code, response.json()) == (
        422,
        {"detail": "Use a time zone name like Europe/London."},
    )


async def test_a_choice_becomes_choices_and_keeps_its_choices_and_their_ids(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table = await setup(join, app)
    status = await column_named(app, table, "Status")
    todo, doing, done = (await shown(ada, book))["tables"][0]["columns"][2]["options"]["choices"]
    await put_cells(app, table, status, [todo["id"], done["id"]])
    await ok(ada.post(f"/api/columns/{status}", json={"kind": "choices"}))
    assert await column_kind(app, status) == "choices"
    chosen = (await shown(ada, book))["tables"][0]["columns"][2]["options"]["choices"]
    assert [c["id"] for c in chosen] == [todo["id"], doing["id"], done["id"]]
    cells = [tuple(cell[status]) for cell in await cells_of(app, table) if status in cell]
    assert sorted(cells) == sorted([(todo["id"],), (done["id"],)])


async def test_sent_choice_ids_of_the_old_column_stay_and_the_rest_is_lost(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table = await setup(join, app)
    status = await column_named(app, table, "Status")
    todo, _, done = (await shown(ada, book))["tables"][0]["columns"][2]["options"]["choices"]
    await put_cells(app, table, status, [todo["id"], done["id"]])
    body = {
        "kind": "choices",
        "options": {
            "choices": [
                {"id": done["id"], "name": "Done", "colour": "green"},
                {"name": "Later", "colour": "blue"},
            ]
        },
    }
    dry = await ok(ada.post(f"/api/columns/{status}?dry=true", json=body))
    assert dry.json() == {"lost": 1}
    await ok(ada.post(f"/api/columns/{status}", json=body))
    chosen = (await shown(ada, book))["tables"][0]["columns"][2]["options"]["choices"]
    assert chosen[0]["id"] == done["id"]
    assert chosen[1]["id"] not in (todo["id"], done["id"])
    assert kept_cells(await cells_of(app, table), status) == [[done["id"]]]


async def test_a_text_column_becomes_choices_made_from_its_values(app: FastAPI, join: Join) -> None:
    ada, _, book, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    await put_cells(app, table, notes, ["Red", "Red", "Red", "blue", "blue", "red", "green"])
    body = {"kind": "choice"}
    assert (await ok(ada.post(f"/api/columns/{notes}?dry=true", json=body))).json() == {"lost": 0}
    await ok(ada.post(f"/api/columns/{notes}", json=body))
    chosen = (await shown(ada, book))["tables"][0]["columns"][1]["options"]["choices"]
    assert [(c["name"], c["colour"]) for c in chosen] == [
        ("Red", "blue"),
        ("blue", "green"),
        ("green", "yellow"),
    ]
    names = {c["id"]: c["name"] for c in chosen}
    kept = kept_cells(await cells_of(app, table), notes)
    assert sorted(names[value] for value in kept) == ["Red"] * 4 + ["blue"] * 2 + ["green"]


async def test_the_most_used_two_hundred_values_become_choices(app: FastAPI, join: Join) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    await put_cells(app, table, notes, [f"item{number:03d}" for number in range(201)])
    assert (
        await ok(ada.post(f"/api/columns/{notes}?dry=true", json={"kind": "choice"}))
    ).json() == {"lost": 1}
    await ok(ada.post(f"/api/columns/{notes}", json={"kind": "choice"}))
    async with app.state.sessions() as session:
        loaded = await session.get(TableColumn, UUID(notes))
    assert loaded is not None
    assert len(loaded.options["choices"]) == 200
    assert len(kept_cells(await cells_of(app, table), notes)) == 200


async def test_two_choices_with_one_name_are_refused_whatever_the_case(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table = await setup(join, app)
    body = {
        "title": "Pick",
        "kind": "choice",
        "options": {
            "choices": [{"name": "Red", "colour": "red"}, {"name": " RED ", "colour": "blue"}]
        },
    }
    response = await ada.post(f"/api/tables/{table}/columns", json=body)
    assert response.status_code == 422


async def test_a_link_takes_a_column_of_the_other_table_into_the_count(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(columns, "COLUMNS_PER_TABLE", 3)
    ada, _, book, first = await setup(join, app)
    projects = await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Projects"}))
    response = await ada.post(
        f"/api/tables/{projects.json()['id']}/columns",
        json={"title": "Tasks", "kind": "link", "options": {"table": first}},
    )
    assert (response.status_code, response.json()) == (409, {"detail": "A table holds 3 columns."})


async def test_a_link_to_its_own_table_needs_two_places(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(columns, "COLUMNS_PER_TABLE", 4)
    ada, _, _, table = await setup(join, app)
    body = {"title": "Next", "kind": "link", "options": {"table": table}}
    response = await ada.post(f"/api/tables/{table}/columns", json=body)
    assert (response.status_code, response.json()) == (409, {"detail": "A table holds 4 columns."})
    monkeypatch.setattr(columns, "COLUMNS_PER_TABLE", 5)
    await ok(ada.post(f"/api/tables/{table}/columns", json=body))


async def test_a_new_book_at_the_row_limit_is_made_without_the_rows_that_do_not_fit(
    join: Join, settings: Settings
) -> None:
    settings.free_team_rows = 2
    ada = await join("ada")
    team = await make_team(ada)
    first = (
        await ok(ada.post(f"/api/teams/{team}/books", json={"title": "One", "colour": "blue"}))
    ).json()
    second = await make_book(ada, team, "Two")
    assert (await shown(ada, first["id"]))["tables"][0]["rows"] == 2
    assert (await shown(ada, second))["tables"][0]["rows"] == 0


async def test_a_second_link_to_the_same_table_takes_a_free_title_for_its_partner(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, first = await setup(join, app)
    projects = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Projects"}))).json()
    for title in ("Tasks", "Other tasks", "Last tasks"):
        body = {"title": title, "kind": "link", "options": {"table": first}}
        await ok(ada.post(f"/api/tables/{projects['id']}/columns", json=body))
    titles = [c["title"] for c in (await shown(ada, book))["tables"][0]["columns"]]
    assert titles[3:] == ["Projects", "Projects 2", "Projects 3"]


async def test_a_new_table_starts_with_a_name_column(app: FastAPI, join: Join) -> None:
    ada, _, book, _ = await setup(join, app)
    await ok(ada.post(f"/api/books/{book}/tables", json={"title": "More"}))
    more = [t for t in (await shown(ada, book))["tables"] if t["title"] == "More"][0]
    assert [(c["title"], c["kind"]) for c in more["columns"]] == [("Name", "text")]


async def test_a_change_of_kind_writes_one_statement_per_thousand_rows(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table = await setup(join, app)
    notes = await column_named_or_new(ada, table, "Amount", "long_text")
    await put_cells(app, table, notes, [f"{number}.50" for number in range(1500)])
    statements: list[str] = []
    engine = app.state.sessions.kw["bind"].sync_engine

    def seen(connection: object, cursor: object, statement: str, *rest: object) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        await ok(ada.post(f"/api/columns/{notes}", json={"kind": "number"}))
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert sum(s.startswith("UPDATE table_rows") for s in statements) == 2


async def test_a_change_of_kind_takes_the_same_queries_for_one_row_and_five_hundred(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table = await setup(join, app)
    one = await column_named_or_new(ada, table, "One", "long_text")
    many = await column_named_or_new(ada, table, "Many", "long_text")
    await put_cells(app, table, one, ["12"])
    await put_cells(app, table, many, [str(number) for number in range(500)])
    statements: list[str] = []
    engine = app.state.sessions.kw["bind"].sync_engine

    def seen(connection: object, cursor: object, statement: str, *rest: object) -> None:
        statements.append(statement)

    async def count(column: str) -> int:
        statements.clear()
        await ok(ada.post(f"/api/columns/{column}", json={"kind": "number"}))
        return len(statements)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        assert await count(one) == await count(many)
    finally:
        event.remove(engine, "before_cursor_execute", seen)


async def test_deleting_a_table_reads_only_the_columns_of_that_table(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table = await setup(join, app)
    other = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Other"}))).json()
    await ok(
        ada.post(
            f"/api/tables/{other['id']}/columns",
            json={"title": "Link", "kind": "link", "options": {"table": table}},
        )
    )
    statements: list[str] = []
    engine = app.state.sessions.kw["bind"].sync_engine

    def seen(connection: object, cursor: object, statement: str, *rest: object) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        await ok(ada.delete(f"/api/tables/{table}"))
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert not any("options ->" in statement for statement in statements)
    remaining = (await shown(ada, book))["tables"]
    assert [c["title"] for c in remaining[0]["columns"]] == ["Name"]


async def test_a_pro_team_gets_all_three_rows_whatever_the_free_limit(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    settings.free_team_rows = 1
    ada = await join("ada")
    team = await make_team(ada)
    await make_pro(app, "ada")
    book = await make_book(ada, team)
    assert (await shown(ada, book))["tables"][0]["rows"] == 3


async def test_a_text_too_long_for_a_name_is_left_out_of_the_choices(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table = await setup(join, app)
    notes = await column_named(app, table, "Notes")
    await put_cells(app, table, notes, ["x" * 201, "short"])
    await ok(ada.post(f"/api/columns/{notes}", json={"kind": "choice"}))
    chosen = (await shown(ada, book))["tables"][0]["columns"][1]["options"]["choices"]
    assert [c["name"] for c in chosen] == ["short"]


async def test_a_day_before_1970_in_the_zone_is_lost_when_the_time_goes(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table = await setup(join, app)
    due = await column_named_or_new(ada, table, "Due", "date", {"time": True})
    await put_cells(app, table, due, ["1970-01-01T00:00:00+00:00"])
    body = {"options": {"time": False}, "zone": "America/New_York"}
    assert (await ok(ada.post(f"/api/columns/{due}?dry=true", json=body))).json() == {"lost": 1}
    await ok(ada.post(f"/api/columns/{due}", json=body))
    assert kept_cells(await cells_of(app, table), due) == []
