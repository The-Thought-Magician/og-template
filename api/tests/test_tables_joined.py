"""The joined work of the views and the formulas: a view takes a worked-out column as its family
allows, the summary and a chart share their rules, a change of a column is checked against the
formulas and the views before anything is written, row history leaves worked-out columns out and
names a linked row by its formula, and book search finds what the query route finds."""

from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import event
from test_tables_books import column_named, column_named_or_new, ok, settings, shown  # noqa: F401
from test_tables_views import add_view, setup_table
from test_teams import Join

from app.models import TableColumn
from app.tables.shape import context_of
from app.tables.view_options import Table, gallery_rules, pick


async def formula(client: AsyncClient, table: str, title: str, text: str) -> str:
    return await column_named_or_new(client, table, title, "formula", {"formula": text})


async def add_row(client: AsyncClient, table: str, cells: dict[str, Any]) -> str:
    response = await ok(client.post(f"/api/tables/{table}/rows", json={"rows": [{"cells": cells}]}))
    return str(response.json()[0]["id"])


async def change(client: AsyncClient, table: str, row: str, cells: dict[str, Any]) -> None:
    await ok(
        client.post(
            f"/api/tables/{table}/rows/change", json={"rows": [{"id": row, "cells": cells}]}
        )
    )


async def history(client: AsyncClient, row: str) -> list[dict[str, Any]]:
    return list((await ok(client.get(f"/api/rows/{row}/history"))).json())


async def summary(client: AsyncClient, table: str, body: dict[str, object]) -> Response:
    return await client.post(f"/api/tables/{table}/summary", json=body)


# A view takes a worked-out column as its family allows.


async def test_a_formula_text_groups_a_grid_and_a_long_text_does_not(
    join: Join, app: FastAPI
) -> None:
    ada, _, table, ids = await setup_table(join, app)
    label = await formula(ada, table, "Label", "UPPER({Name})")
    assert (await add_view(ada, table, "grid", {"group": label})).status_code == 201
    assert (await add_view(ada, table, "grid", {"group": ids["Notes"]})).status_code == 422


async def test_a_formula_number_sums_in_a_chart_and_a_formula_text_does_not(
    join: Join, app: FastAPI
) -> None:
    ada, _, table, ids = await setup_table(join, app)
    tax = await formula(ada, table, "Tax", "{Amount} * 2")
    label = await formula(ada, table, "Label", "UPPER({Name})")
    good = {"chart": "bar", "measure": "sum", "column": tax}
    assert (await add_view(ada, table, "chart", good)).status_code == 201
    bad = {"chart": "bar", "measure": "sum", "column": label}
    assert (await add_view(ada, table, "chart", bad)).status_code == 422


async def test_a_rating_counts_as_a_number_in_a_chart(join: Join, app: FastAPI) -> None:
    ada, _, table, _ = await setup_table(join, app)
    stars = await column_named_or_new(ada, table, "Stars", "rating", {})
    chart = {"chart": "number", "measure": "average", "column": stars}
    assert (await add_view(ada, table, "chart", chart)).status_code == 201


async def test_a_formula_date_is_a_calendar_date_and_a_number_is_not(
    join: Join, app: FastAPI
) -> None:
    ada, _, table, _ = await setup_table(join, app)
    soon = await formula(ada, table, "Soon", 'DATEADD(TODAY(), 1, "days")')
    tax = await formula(ada, table, "Tax", "{Amount} * 2")
    assert (await add_view(ada, table, "calendar", {"date": soon})).status_code == 201
    assert (await add_view(ada, table, "calendar", {"date": tax})).status_code == 422


async def test_a_formula_filters_and_sorts_a_grid(join: Join, app: FastAPI) -> None:
    ada, _, table, _ = await setup_table(join, app)
    tax = await formula(ada, table, "Tax", "{Amount} * 2")
    filtered = {"filter": {"all": [{"column": tax, "op": ">", "value": 1}]}}
    assert (await add_view(ada, table, "grid", filtered)).status_code == 201
    sorted_by = {"sort": [{"column": tax, "dir": "desc"}]}
    assert (await add_view(ada, table, "grid", sorted_by)).status_code == 201


async def test_a_board_takes_only_a_choice(join: Join, app: FastAPI) -> None:
    ada, _, table, ids = await setup_table(join, app)
    tax = await formula(ada, table, "Tax", "{Amount} * 2")
    assert (await add_view(ada, table, "board", {"by": ids["Status"]})).status_code == 201
    assert (await add_view(ada, table, "board", {"by": tax})).status_code == 422


# The summary and a chart share their rules.


async def test_a_long_text_is_refused_by_the_summary_and_by_a_chart(
    join: Join, app: FastAPI
) -> None:
    ada, _, table, ids = await setup_table(join, app)
    body = {"by": ids["Notes"], "measures": [{"measure": "count"}]}
    assert (await summary(ada, table, body)).status_code == 422
    view = {"chart": "bar", "measure": "count", "by": ids["Notes"]}
    assert (await add_view(ada, table, "chart", view)).status_code == 422


async def test_a_chart_that_saves_runs_in_the_summary_and_the_other_way(
    join: Join, app: FastAPI
) -> None:
    ada, _, table, ids = await setup_table(join, app)
    view = {"chart": "bar", "measure": "sum", "column": ids["Amount"], "by": ids["Due"]}
    assert (await add_view(ada, table, "chart", {**view, "step": "month"})).status_code == 201
    body = {
        "by": ids["Due"],
        "step": "month",
        "measures": [{"measure": "sum", "column": ids["Amount"]}],
    }
    assert (await summary(ada, table, body)).status_code == 200
    assert (await summary(ada, table, {**body, "step": None})).status_code == 422


# A change of a column is checked against the formulas and the views before anything is written.


async def test_a_change_a_formula_reads_is_refused_even_as_a_dry_run(
    join: Join, app: FastAPI
) -> None:
    ada, _, table, ids = await setup_table(join, app)
    await formula(ada, table, "Tax", "{Amount} * 2")
    dry = await ada.post(f"/api/columns/{ids['Amount']}?dry=true", json={"kind": "text"})
    assert dry.status_code == 409, dry.text
    assert dry.json()["detail"] == '"Tax" uses this column.'
    real = await ada.post(f"/api/columns/{ids['Amount']}", json={"kind": "text"})
    assert real.status_code == 409


async def test_a_formula_that_changes_its_result_is_refused_while_a_view_filters_by_it(
    join: Join, app: FastAPI
) -> None:
    ada, _, table, _ = await setup_table(join, app)
    tax = await formula(ada, table, "Tax", "{Amount} * 2")
    filtered = {"filter": {"all": [{"column": tax, "op": ">", "value": 1}]}}
    await ok(add_view(ada, table, "grid", filtered))
    changed = await ada.post(f"/api/columns/{tax}", json={"options": {"formula": "UPPER({Name})"}})
    assert changed.status_code == 409, changed.text
    assert changed.json()["detail"] == 'The view "Open" uses this column.'
    again = await ada.post(
        f"/api/columns/{tax}?dry=true", json={"options": {"formula": "UPPER({Name})"}}
    )
    assert again.status_code == 409


async def test_a_formula_can_change_without_a_view_that_needs_it(join: Join, app: FastAPI) -> None:
    ada, _, table, _ = await setup_table(join, app)
    tax = await formula(ada, table, "Tax", "{Amount} * 2")
    changed = await ada.post(f"/api/columns/{tax}", json={"options": {"formula": "UPPER({Name})"}})
    assert changed.status_code == 204, changed.text


# Row history leaves worked-out columns out, and names a linked row by its formula.


async def test_history_leaves_out_the_formula_columns(join: Join, app: FastAPI) -> None:
    ada, _, table, ids = await setup_table(join, app)
    tax = await formula(ada, table, "Tax", "{Amount} * 2")
    row = await add_row(ada, table, {ids["Name"]: "Eggs"})
    await change(ada, table, row, {ids["Name"]: "Milk"})
    [entry] = await history(ada, row)
    assert [cell["column_id"] for cell in entry["cells"]] == [ids["Name"]]
    assert tax not in str(entry)


async def test_history_names_a_linked_row_by_a_formula_name(join: Join, app: FastAPI) -> None:
    ada, team, table, ids = await setup_table(join, app)
    book = await book_of(ada, team)
    await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Projects"}))
    other = (await shown(ada, book))["tables"][1]["id"]
    code = await column_named_or_new(ada, other, "Code", "text", {})
    await ok(
        ada.post(
            f"/api/columns/{await column_named(app, other, 'Name')}",
            json={"kind": "formula", "options": {"formula": '"P-" & {Code}'}},
        )
    )
    target = await add_row(ada, other, {code: "7"})
    projects = await column_named_or_new(ada, table, "Projects", "link", {"table": other})
    row = await add_row(ada, table, {ids["Name"]: "Eggs"})
    await change(ada, table, row, {projects: [target]})
    [entry] = await history(ada, row)
    [cell] = [cell for cell in entry["cells"] if cell["column_id"] == projects]
    assert cell["new"]["names"] == ["P-7"]


async def book_of(client: AsyncClient, team: str) -> str:
    """The first book of the team, which the setup of a table makes."""
    return str((await ok(client.get(f"/api/teams/{team}/books"))).json()[0]["id"])


# Book search finds what the query route finds, and shows the piece that holds the text.


async def search_book(client: AsyncClient, book: str, text: str) -> list[dict[str, Any]]:
    return list((await ok(client.post(f"/api/books/{book}/search", json={"search": text}))).json())


async def test_search_finds_a_formula_and_shows_its_piece(join: Join, app: FastAPI) -> None:
    ada, team, table, ids = await setup_table(join, app)
    book = await book_of(ada, team)
    label = await formula(ada, table, "Label", '"Item " & {Name}')
    row = await add_row(ada, table, {ids["Name"]: "apple"})
    [hit] = [h for h in await search_book(ada, book, "item apple") if h["row_id"] == row]
    assert hit["column_id"] == label
    assert "Item apple" in hit["text"]
    assert hit["name"] == "apple"
    query = await ok(ada.post(f"/api/tables/{table}/query", json={"search": "item apple"}))
    assert query.json()["total"] == 1


async def test_search_shows_the_name_when_the_name_column_is_a_formula(
    join: Join, app: FastAPI
) -> None:
    ada, team, table, ids = await setup_table(join, app)
    book = await book_of(ada, team)
    name = await ok(
        ada.post(
            f"/api/columns/{ids['Name']}",
            json={"kind": "formula", "options": {"formula": '"N-" & {Notes}'}},
        )
    )
    assert name.status_code == 204
    row = await add_row(ada, table, {ids["Notes"]: "apple"})
    [hit] = [h for h in await search_book(ada, book, "apple") if h["row_id"] == row]
    assert hit["name"] == "N-apple"
    assert hit["column_id"] == ids["Name"]
    assert hit["text"] == "N-apple"


async def test_search_finds_a_lookup_value(join: Join, app: FastAPI) -> None:
    ada, team, table, ids = await setup_table(join, app)
    book = await book_of(ada, team)
    await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Projects"}))
    other = (await shown(ada, book))["tables"][1]["id"]
    code = await column_named_or_new(ada, other, "Code", "text", {})
    target = await add_row(ada, other, {code: "zq9"})
    projects = await column_named_or_new(ada, table, "Projects", "link", {"table": other})
    codes = await column_named_or_new(
        ada, table, "Codes", "lookup", {"link": projects, "column": code}
    )
    row = await add_row(ada, table, {ids["Name"]: "Eggs"})
    await change(ada, table, row, {projects: [target]})
    hits = [h for h in await search_book(ada, book, "zq9") if h["row_id"] == row]
    assert [h["column_id"] for h in hits] == [codes]
    assert "zq9" in hits[0]["text"]


async def test_search_takes_the_same_queries_for_any_number_of_rows(
    join: Join, app: FastAPI
) -> None:
    ada, team, table, ids = await setup_table(join, app)
    book = await book_of(ada, team)
    await formula(ada, table, "Label", '"Item " & {Name}')
    await add_row(ada, table, {ids["Name"]: "apple"})
    statements: list[str] = []
    engine = app.state.sessions.kw["bind"].sync_engine

    def seen(connection: object, cursor: object, statement: str, *rest: object) -> None:
        statements.append(statement)

    async def count() -> int:
        statements.clear()
        await search_book(ada, book, "apple")
        return len(statements)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        one = await count()
        made = [{"cells": {ids["Name"]: f"apple {n}"}} for n in range(30)]
        await ok(ada.post(f"/api/tables/{table}/rows", json={"rows": made}))
        many = await count()
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert one == many


# The view option helpers keep their own rules for a table of one column.


def test_a_gallery_cover_takes_only_a_file_column() -> None:
    photo = uuid4()
    column = TableColumn(id=photo, table_id=uuid4(), title="Photo", kind="file", options={})
    table = Table([column], {str(photo): column}, context_of([column]))
    assert gallery_rules(table, {"cover": str(photo)}) == {"cover": str(photo)}
    assert pick(table, str(photo), "cover").id == photo


@pytest.mark.parametrize("value", [None, 3, "missing"])
def test_a_name_that_is_not_a_column_is_refused(value: object) -> None:
    table = Table([], {}, context_of([]))
    with pytest.raises(Exception, match="Pick a column"):
        pick(table, value, "sort")
