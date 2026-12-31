"""Saved views of a table: kinds, options, limits, who may change them, and what a change to a
column does to them."""

from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import event
from test_tables_books import (
    column_named,
    column_named_or_new,
    first_table,
    make_book,
    ok,
    settings,  # noqa: F401 - the fixture turns tables on
    shown,
)
from test_teams import Join, add, make_team

from app.models import TableColumn
from app.tables.shape import context_of
from app.tables.view_options import Table, gallery_rules, pick, without
from app.teams import RANK

COLUMNS: list[tuple[str, str, dict[str, Any]]] = [
    ("Notes", "long_text", {}),
    ("Status", "choice", {}),
    ("Tags", "choices", {"choices": [{"name": "Hot", "colour": "red"}]}),
    ("Amount", "number", {}),
    ("Due", "date", {}),
    ("Ends", "date", {}),
    ("Done", "checkbox", {}),
]


async def setup_table(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str, dict[str, str]]:
    """Ada's book, its first table with every column of COLUMNS, and the ids by title."""
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    # The book starts with Name, Notes and Status (see make_book), so only the others are made.
    ids = {title: await column_named(app, table, title) for title in ("Name", "Notes", "Status")}
    for title, kind, options in COLUMNS:
        if title not in ids:
            ids[title] = await column_named_or_new(ada, table, title, kind, options)
    return ada, team, table, ids


KEYS = {"NAME": "Name", "NOTES": "Notes", "STATUS": "Status", "TAGS": "Tags"}
KEYS |= {"AMOUNT": "Amount", "DUE": "Due", "ENDS": "Ends", "DONE": "Done"}


def fill(value: object, ids: dict[str, str]) -> object:
    """Replaces each text that is a column's title, in capitals, with that column's id."""
    if isinstance(value, str):
        return ids[KEYS[value]] if value in KEYS else value
    if isinstance(value, list):
        return [fill(item, ids) for item in value]
    if isinstance(value, dict):
        return {fill(key, ids): fill(item, ids) for key, item in value.items()}
    return value


async def add_view(
    client: AsyncClient, table: str, kind: str, options: dict[str, Any], title: str = "Open"
) -> Response:
    return await client.post(
        f"/api/tables/{table}/views", json={"title": title, "kind": kind, "options": options}
    )


async def views_of(client: AsyncClient, team: str, table_index: int = 0) -> list[dict[str, Any]]:
    book = (await ok(client.get(f"/api/teams/{team}/books"))).json()[0]["id"]
    return list((await shown(client, book))["tables"][table_index]["views"])


@pytest.mark.parametrize(
    ("kind", "options"),
    [
        ("grid", {"group": "STATUS", "height": "tall", "hidden": ["AMOUNT"]}),
        ("grid", {"sort": [{"column": "DUE", "dir": "desc"}], "order": ["DUE"]}),
        ("grid", {"widths": {"NOTES": 120}, "filter": {"all": []}}),
        ("grid", {"filter": {"any": [{"column": "NOTES", "op": "contains", "value": "a"}]}}),
        ("board", {"by": "STATUS"}),
        ("calendar", {"date": "DUE", "end": "ENDS"}),
        ("calendar", {"date": "DUE"}),
        ("chart", {"chart": "bar", "measure": "count", "by": "STATUS"}),
        (
            "chart",
            {"chart": "line", "measure": "sum", "column": "AMOUNT", "by": "DUE", "step": "week"},
        ),
        ("chart", {"chart": "pie", "measure": "checked", "column": "DONE", "split": "STATUS"}),
        ("chart", {"chart": "number", "measure": "min", "column": "DUE"}),
        ("chart", {"chart": "number", "measure": "filled", "column": "NOTES"}),
        ("chart", {"chart": "number", "measure": "max", "column": "AMOUNT"}),
        ("chart", {"chart": "number", "measure": "average", "column": "AMOUNT"}),
        ("chart", {"chart": "number", "measure": "empty", "column": "NOTES"}),
        ("chart", {"chart": "bar", "measure": "count", "by": "DUE", "step": "month"}),
        (
            "chart",
            {"chart": "bar", "measure": "count", "by": "STATUS", "split": "DUE", "step": "year"},
        ),
        (
            "chart",
            {"chart": "bar", "measure": "sum", "column": "AMOUNT", "by": "DUE", "step": "day"},
        ),
    ],
)
async def test_a_view_is_made_in_each_kind_with_its_options(
    join: Join, app: FastAPI, kind: str, options: dict[str, Any]
) -> None:
    ada, _, table, ids = await setup_table(join, app)
    filled = cast(dict[str, Any], fill(options, ids))
    response = await add_view(ada, table, kind, filled)
    assert response.status_code == 201, response.text
    assert response.json()["options"] == filled


@pytest.mark.parametrize(
    ("kind", "options"),
    [
        ("grid", {"surprise": 1}),
        ("grid", {"search": "x"}),
        ("grid", {"hidden": "AMOUNT"}),
        ("grid", {"hidden": [1]}),
        ("grid", {"hidden": ["nope"]}),
        ("grid", {"hidden": ["AMOUNT", "AMOUNT"]}),
        ("grid", {"hidden": ["NAME"]}),
        ("grid", {"order": ["nope"]}),
        ("grid", {"filter": {"column": "nope", "op": "is", "value": 1}}),
        ("grid", {"filter": {"oops": 1}}),
        ("grid", {"filter": {"column": "NAME", "op": "bogus", "value": "x"}}),
        ("grid", {"sort": "AMOUNT"}),
        ("grid", {"sort": [{"column": "AMOUNT", "dir": "up"}]}),
        ("grid", {"sort": [{}]}),
        ("grid", {"sort": [{"column": "NAME"}, {"column": "NAME"}]}),
        ("grid", {"sort": [{"column": "NAME"}] * 4}),
        ("grid", {"sort": [{"column": "TAGS"}]}),
        ("grid", {"sort": [{"column": "nope"}]}),
        ("grid", {"widths": [1]}),
        ("grid", {"widths": {"nope": 100}}),
        ("grid", {"widths": {"AMOUNT": 59}}),
        ("grid", {"widths": {"AMOUNT": 801}}),
        ("grid", {"widths": {"AMOUNT": True}}),
        ("grid", {"group": "NOTES"}),
        ("grid", {"group": "nope"}),
        ("grid", {"height": "huge"}),
        ("board", {}),
        ("board", {"by": "DUE"}),
        ("board", {"by": "nope"}),
        ("calendar", {}),
        ("calendar", {"date": "AMOUNT"}),
        ("calendar", {"date": "DUE", "end": "NOTES"}),
        ("gallery", {"cover": "NOTES"}),
        ("gallery", {"cover": "nope"}),
        ("chart", {"measure": "count"}),
        ("chart", {"chart": "area", "measure": "count"}),
        ("chart", {"chart": "bar"}),
        ("chart", {"chart": "bar", "measure": "median"}),
        ("chart", {"chart": "bar", "measure": "count", "column": "AMOUNT"}),
        ("chart", {"chart": "bar", "measure": "sum"}),
        ("chart", {"chart": "bar", "measure": "sum", "column": "NOTES"}),
        ("chart", {"chart": "bar", "measure": "checked", "column": "AMOUNT"}),
        ("chart", {"chart": "bar", "measure": "min", "column": "NOTES"}),
        ("chart", {"chart": "bar", "measure": "count", "by": "NOTES"}),
        ("chart", {"chart": "bar", "measure": "count", "by": "DUE"}),
        ("chart", {"chart": "bar", "measure": "count", "by": "DUE", "step": "hour"}),
        ("chart", {"chart": "bar", "measure": "count", "by": "STATUS", "step": "week"}),
        ("chart", {"chart": "bar", "measure": "count", "by": "STATUS", "split": "DUE"}),
    ],
)
async def test_bad_view_options_are_refused_with_a_sentence(
    join: Join, app: FastAPI, kind: str, options: dict[str, Any]
) -> None:
    ada, _, table, ids = await setup_table(join, app)
    response = await add_view(ada, table, kind, cast(dict[str, Any], fill(options, ids)))
    assert response.status_code == 422, response.text
    assert response.json()["detail"]


async def test_a_view_needs_a_title_a_known_kind_and_a_table_column_for_each_name(
    join: Join, app: FastAPI
) -> None:
    ada, _, table, ids = await setup_table(join, app)
    assert (await add_view(ada, table, "spreadsheet", {})).status_code == 422
    assert (await add_view(ada, table, "grid", {}, title="  ")).status_code == 422
    assert (await add_view(ada, table, "grid", {"group": ids["Name"]})).status_code == 201


async def test_the_name_column_cannot_be_hidden_in_a_view(join: Join, app: FastAPI) -> None:
    ada, _, table, ids = await setup_table(join, app)
    assert (await add_view(ada, table, "grid", {"hidden": [ids["Name"]]})).status_code == 422


async def test_a_view_names_only_columns_of_its_own_table(join: Join, app: FastAPI) -> None:
    ada, team, table, ids = await setup_table(join, app)
    other = await first_table(app, await make_book(ada, team, "Other"))
    other_name = await column_named(app, other, "Name")
    assert (await add_view(ada, table, "grid", {"hidden": [other_name]})).status_code == 422
    assert (await add_view(ada, table, "board", {"by": other_name})).status_code == 422


async def test_a_view_title_and_options_are_changed(join: Join, app: FastAPI) -> None:
    ada, team, table, ids = await setup_table(join, app)
    view = (await add_view(ada, table, "grid", {"hidden": [ids["Amount"]]})).json()["id"]
    await ok(ada.post(f"/api/views/{view}", json={"title": "Closed"}))
    assert (await views_of(ada, team))[1]["title"] == "Closed"
    assert (await views_of(ada, team))[1]["options"] == {"hidden": [ids["Amount"]]}
    await ok(ada.post(f"/api/views/{view}", json={"options": {"height": "short"}}))
    assert (await views_of(ada, team))[1]["options"] == {"height": "short"}
    assert (
        await ada.post(f"/api/views/{view}", json={"options": {"hidden": [1]}})
    ).status_code == 422


async def test_a_view_is_copied_with_a_suffix_and_a_long_title_is_cut(
    join: Join, app: FastAPI
) -> None:
    ada, team, table, _ = await setup_table(join, app)
    view = (
        await add_view(ada, table, "chart", {"chart": "bar", "measure": "count"}, "x" * 200)
    ).json()
    copied = (await ok(ada.post(f"/api/views/{view['id']}/copy"))).json()
    assert copied["title"] == "x" * 200
    assert copied["kind"] == "chart"
    assert copied["options"] == view["options"]
    short = (await add_view(ada, table, "grid", {}, "Open")).json()
    assert (await ok(ada.post(f"/api/views/{short['id']}/copy"))).json()["title"] == "Open copy"


async def test_views_move_and_the_last_one_stays(join: Join, app: FastAPI) -> None:
    ada, team, table, _ = await setup_table(join, app)
    grid = (await views_of(ada, team))[0]["id"]
    board = (await add_view(ada, table, "grid", {}, "Board")).json()["id"]
    await ok(ada.post(f"/api/views/{board}/move", json={"before": grid}))
    assert [view["title"] for view in await views_of(ada, team)] == ["Board", "Grid"]
    assert (
        await ada.post(f"/api/views/{board}/move", json={"before": str(uuid4())})
    ).status_code == 422
    await ok(ada.delete(f"/api/views/{grid}"))
    assert (await ada.delete(f"/api/views/{board}")).status_code == 409
    assert [view["title"] for view in await views_of(ada, team)] == ["Board"]


async def test_a_table_holds_at_most_fifty_views(join: Join, app: FastAPI) -> None:
    ada, team, table, _ = await setup_table(join, app)
    for number in range(49):
        await ok(add_view(ada, table, "grid", {}, f"View {number}"))
    assert (await add_view(ada, table, "grid", {})).status_code == 409
    first = (await views_of(ada, team))[0]["id"]
    assert (await ada.post(f"/api/views/{first}/copy")).status_code == 409


async def test_every_role_on_every_view_route(app: FastAPI, join: Join) -> None:
    routes: list[tuple[str, str, dict[str, Any] | None, str, int]] = [
        ("POST", "/api/tables/{table}/views", {"title": "More", "kind": "grid"}, "member", 201),
        ("POST", "/api/views/{view}", {"title": "Renamed"}, "member", 204),
        ("POST", "/api/views/{view}/move", {"before": None}, "member", 204),
        ("POST", "/api/views/{view}/copy", None, "member", 201),
        ("DELETE", "/api/views/{view}", None, "member", 204),
    ]
    owner = await join("owner")
    team = await make_team(owner)
    clients = {"owner": owner, "unknown": owner}
    for name, role in (("member", "member"), ("viewer", "viewer"), ("outsider", None)):
        clients[name] = await join(name)
        if role is not None:
            await add(app, team, name, role)
    book = await make_book(owner, team)
    table = await first_table(app, book)
    view = (await views_of(owner, team))[0]["id"]
    await ok(add_view(owner, table, "grid", {}, "Second"))
    for method, path, body, lowest, done in routes:
        for who in ("owner", "member", "viewer", "outsider", "unknown"):
            real = who != "unknown"
            url = path.format(table=table if real else uuid4(), view=view if real else uuid4())
            if method == "DELETE" and who in ("owner", "member") and path.endswith("{view}"):
                await ok(
                    owner.post(
                        f"/api/tables/{table}/views", json={"title": "Spare", "kind": "grid"}
                    )
                )
            response = await clients[who].request(method, url, json=body)
            if who in ("outsider", "unknown"):
                assert response.status_code == 404, (path, who, response.text)
            elif RANK[who] < RANK[lowest]:
                assert response.status_code == 403, (path, who, response.text)
            else:
                assert response.status_code == done, (path, who, response.text)
            if method == "DELETE" and response.status_code == 204:
                await ok(
                    owner.post(
                        f"/api/tables/{table}/views", json={"title": "Again", "kind": "grid"}
                    )
                )
                view = (await views_of(owner, team))[-1]["id"]


async def test_deleting_a_column_takes_it_out_of_the_view_shape(join: Join, app: FastAPI) -> None:
    ada, team, table, ids = await setup_table(join, app)
    shaped = {
        "date": ids["Due"],
        "end": ids["Ends"],
        "hidden": [ids["Amount"]],
        "order": [ids["Status"], ids["Due"]],
        "widths": {ids["Status"]: 200, ids["Amount"]: 100},
        "sort": [{"column": ids["Status"], "dir": "asc"}, {"column": ids["Due"]}],
    }
    await ok(add_view(ada, table, "calendar", shaped))
    await ok(ada.delete(f"/api/columns/{ids['Status']}"))
    await ok(ada.delete(f"/api/columns/{ids['Ends']}"))
    shape = (await views_of(ada, team))[1]["options"]
    assert shape == {
        "date": ids["Due"],
        "hidden": [ids["Amount"]],
        "order": [ids["Due"]],
        "widths": {ids["Amount"]: 100},
        "sort": [{"column": ids["Due"], "dir": "asc"}],
    }


async def test_a_grid_group_on_a_removed_column_is_taken_out(join: Join, app: FastAPI) -> None:
    ada, team, table, ids = await setup_table(join, app)
    await ok(add_view(ada, table, "grid", {"group": ids["Status"]}, "Grouped"))
    await ok(ada.delete(f"/api/columns/{ids['Status']}"))
    assert (await views_of(ada, team))[1]["options"] == {}


async def test_a_view_that_filters_by_a_column_stops_its_removal(join: Join, app: FastAPI) -> None:
    ada, _, table, ids = await setup_table(join, app)
    filtered = {"filter": {"all": [{"column": ids["Status"], "op": "empty"}]}}
    await ok(add_view(ada, table, "grid", filtered, "Open"))
    response = await ada.delete(f"/api/columns/{ids['Status']}")
    assert response.status_code == 409
    assert response.json()["detail"] == 'The view "Open" uses this column.'


async def test_a_board_calendar_or_chart_needs_its_column(join: Join, app: FastAPI) -> None:
    ada, _, table, ids = await setup_table(join, app)
    await ok(add_view(ada, table, "board", {"by": ids["Status"]}, "Board"))
    await ok(add_view(ada, table, "calendar", {"date": ids["Due"]}, "Cal"))
    await ok(
        add_view(
            ada,
            table,
            "chart",
            {"chart": "bar", "measure": "sum", "column": ids["Amount"], "split": ids["Status"]},
            "Bar",
        )
    )
    assert (await ada.delete(f"/api/columns/{ids['Status']}")).status_code == 409
    assert (await ada.delete(f"/api/columns/{ids['Due']}")).status_code == 409
    assert (await ada.delete(f"/api/columns/{ids['Amount']}")).status_code == 409


async def test_a_kind_change_a_view_cannot_take_is_refused_even_as_a_dry_run(
    join: Join, app: FastAPI
) -> None:
    ada, _, table, ids = await setup_table(join, app)
    await ok(
        add_view(
            ada, table, "chart", {"chart": "bar", "measure": "sum", "column": ids["Amount"]}, "Bar"
        )
    )
    dry = await ada.post(f"/api/columns/{ids['Amount']}?dry=true", json={"kind": "text"})
    assert dry.status_code == 409, dry.text
    assert dry.json()["detail"] == 'The view "Bar" uses this column.'
    real = await ada.post(f"/api/columns/{ids['Amount']}", json={"kind": "text"})
    assert real.status_code == 409
    notes = await ada.post(f"/api/columns/{ids['Notes']}?dry=true", json={"kind": "text"})
    assert notes.status_code == 200
    assert notes.json() == {"lost": 0}


async def test_moving_a_hidden_column_to_the_front_is_refused(join: Join, app: FastAPI) -> None:
    ada, _, table, ids = await setup_table(join, app)
    await ok(add_view(ada, table, "grid", {"hidden": [ids["Amount"]]}, "Hide"))
    response = await ada.post(f"/api/columns/{ids['Amount']}/move", json={"before": ids["Name"]})
    assert response.status_code == 409


async def test_a_table_deleted_with_its_link_takes_the_view_that_filters_by_the_partner_down(
    join: Join, app: FastAPI
) -> None:
    ada, team, table, _ = await setup_table(join, app)
    book = (await ok(ada.get(f"/api/teams/{team}/books"))).json()[0]["id"]
    second = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "People"}))).json()[
        "id"
    ]
    await column_named_or_new(ada, table, "Owner", "link", {"table": second})
    partner = await column_named(app, second, "Table 1")
    partner_filter = {"filter": {"all": [{"column": partner, "op": "empty"}]}}
    await ok(add_view(ada, second, "grid", partner_filter, "Linked"))
    response = await ada.delete(f"/api/tables/{table}")
    assert response.status_code == 409
    assert response.json()["detail"] == 'The view "Linked" uses this column.'


async def test_a_table_deleted_with_its_link_leaves_the_views_that_do_not_use_it(
    join: Join, app: FastAPI
) -> None:
    ada, team, table, _ = await setup_table(join, app)
    book = (await ok(ada.get(f"/api/teams/{team}/books"))).json()[0]["id"]
    second = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "People"}))).json()[
        "id"
    ]
    await column_named_or_new(ada, table, "Owner", "link", {"table": second})
    partner = await column_named(app, second, "Table 1")
    await ok(add_view(ada, second, "grid", {"hidden": [partner]}, "Shown"))
    await ok(ada.delete(f"/api/tables/{table}"))
    assert [view["title"] for view in await views_of(ada, team, 0)] == ["Grid", "Shown"]


async def test_a_link_column_removed_checks_the_other_side_too(join: Join, app: FastAPI) -> None:
    ada, team, table, _ = await setup_table(join, app)
    book = (await ok(ada.get(f"/api/teams/{team}/books"))).json()[0]["id"]
    second = (await ok(ada.post(f"/api/books/{book}/tables", json={"title": "People"}))).json()[
        "id"
    ]
    link = await column_named_or_new(ada, table, "Owner", "link", {"table": second})
    partner = await column_named(app, second, "Table 1")
    await ok(add_view(ada, second, "grid", {"hidden": [partner]}, "Shown"))
    await ok(
        add_view(
            ada,
            second,
            "grid",
            {"filter": {"all": [{"column": partner, "op": "empty"}]}},
            "Filtered",
        )
    )
    assert (await ada.delete(f"/api/columns/{link}")).status_code == 409


async def test_the_book_page_lists_the_views_of_every_table_in_order(
    join: Join, app: FastAPI
) -> None:
    ada, team, table, ids = await setup_table(join, app)
    await ok(add_view(ada, table, "board", {"by": ids["Status"]}, "Board"))
    assert [view["kind"] for view in await views_of(ada, team)] == ["grid", "board"]


async def test_a_view_route_names_a_view_that_does_not_exist(join: Join, app: FastAPI) -> None:
    ada, _, _, _ = await setup_table(join, app)
    assert (await ada.post(f"/api/views/{uuid4()}", json={"title": "x"})).status_code == 404


def test_a_gallery_cover_is_a_file_column() -> None:
    photo = uuid4()
    column = TableColumn(id=photo, table_id=uuid4(), title="Photo", kind="file", options={})
    table = Table([column], {str(photo): column}, context_of([column]))
    assert gallery_rules(table, {"cover": str(photo)}) == {"cover": str(photo)}
    assert gallery_rules(table, {}) == {}


def test_a_name_that_is_not_a_column_is_refused() -> None:
    column = TableColumn(id=uuid4(), table_id=uuid4(), title="Text", kind="text", options={})
    table = Table([], {}, context_of([]))
    with pytest.raises(Exception, match="Pick a column"):
        pick(table, str(column.id), "sort")


def test_a_removed_column_leaves_the_options_that_show_it_and_keeps_the_rest() -> None:
    gone, kept = str(uuid4()), str(uuid4())
    options = {
        "hidden": [gone, kept],
        "order": [kept, gone],
        "widths": {gone: 100, kept: 200},
        "sort": [{"column": gone, "dir": "asc"}, {"column": kept, "dir": "desc"}],
        "group": gone,
        "cover": gone,
        "end": kept,
    }
    assert without(options, {gone}) == {
        "hidden": [kept],
        "order": [kept],
        "widths": {kept: 200},
        "sort": [{"column": kept, "dir": "desc"}],
        "end": kept,
    }
    assert without(options, set()) == options


async def test_a_new_book_and_a_new_table_start_with_a_grid_view(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    [first] = (await shown(ada, book))["tables"][0]["views"]
    assert (first["title"], first["kind"], first["options"]) == ("Grid", "grid", {})
    await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Second"}))
    [second] = (await shown(ada, book))["tables"][1]["views"]
    assert (second["title"], second["kind"]) == ("Grid", "grid")


async def test_the_book_page_takes_the_same_queries_for_any_number_of_tables(
    join: Join, app: FastAPI
) -> None:
    ada, team, _, _ = await setup_table(join, app)
    book_id = (await ok(ada.get(f"/api/teams/{team}/books"))).json()[0]["id"]
    statements: list[str] = []
    engine = app.state.sessions.kw["bind"].sync_engine

    def seen(connection: object, cursor: object, statement: str, *rest: object) -> None:
        statements.append(statement)

    async def count() -> int:
        statements.clear()
        await ok(ada.get(f"/api/books/{book_id}"))
        return len(statements)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        one = await count()
        for number in range(5):
            made = await ok(ada.post(f"/api/books/{book_id}/tables", json={"title": f"T{number}"}))
            await add_view(ada, made.json()["id"], "grid", {}, f"V{number}")
        many = await count()
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert one == many


async def test_a_removed_choice_leaves_a_board_view_working(join: Join, app: FastAPI) -> None:
    ada, team, table, ids = await setup_table(join, app)
    options = cast(dict[str, Any], fill({"by": "STATUS"}, ids))
    board = (await add_view(ada, table, "board", options, "Board")).json()
    book = (await ok(ada.get(f"/api/teams/{team}/books"))).json()[0]["id"]
    columns = (await shown(ada, book))["tables"][0]["columns"]
    status = next(column for column in columns if column["title"] == "Status")
    await ok(
        ada.post(
            f"/api/columns/{ids['Status']}",
            json={"options": {"choices": status["options"]["choices"][1:]}},
        )
    )
    [*_, last] = await views_of(ada, team)
    assert last["id"] == board["id"]
    columns = (await shown(ada, book))["tables"][0]["columns"]
    status = next(column for column in columns if column["title"] == "Status")
    assert len(status["options"]["choices"]) == 2
