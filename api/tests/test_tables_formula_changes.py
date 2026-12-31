"""What a formula may refuse and what a change may break: loops, size, unknown titles, names, the
columns a total uses, and a change of kind to or from a worked-out kind."""

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from test_tables_books import column_named, ok
from test_tables_rows import add_rows, new_column, new_table, row_order, setup
from test_teams import Join

from app.config import Settings
from app.models import TableColumn

LOOP = '"First" leads back to itself.'
DOUBLE_USES = '"Double" uses this column.'
NAMES_USES = '"Names" uses this column.'
TOO_LONG = "has more than 500 steps. Use fewer columns in it."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def table_with_amount(app: FastAPI, join: Join) -> tuple[AsyncClient, str, str, str]:
    """Table 1 with an Amount column that Ana has the value 2.5 in. Returns client, book, table
    and amount."""
    ada, _, book, table, _ = await setup(join, app)
    name = await column_named(app, table, "Name")
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    await add_rows(ada, table, [{"cells": {name: "Ana", amount: "2.5"}}])
    return ada, book, table, amount


async def refusal(
    client: AsyncClient, method: str, url: str, body: dict[str, Any] | None = None
) -> str:
    """The sentence a request is refused with, which must be a 409 or a 422."""
    if method == "delete":
        response = await client.delete(url)
    else:
        response = await getattr(client, method)(url, json=body)
    assert response.status_code in (409, 422), response.text
    return str(response.json()["detail"])


async def last_row(client: AsyncClient, table: str) -> dict[str, Any]:
    response = await ok(client.post(f"/api/tables/{table}/query", json={}))
    return response.json()["rows"][-1]["cells"]


async def partner_of(app: FastAPI, column: str) -> str:
    async with app.state.sessions() as session:
        loaded = await session.scalar(select(TableColumn).where(TableColumn.id == column))
        assert loaded is not None
        return str(loaded.options["partner"])


async def test_formulas_that_lead_back_to_each_other_are_refused(app: FastAPI, join: Join) -> None:
    ada, _, table, _ = await table_with_amount(app, join)
    first = (await new_column(ada, table, "First", "formula", {"formula": "{Amount}"}))["id"]
    await new_column(ada, table, "Second", "formula", {"formula": "{First} + 1"})
    url = f"/api/columns/{first}"
    assert await refusal(ada, "post", url, {"options": {"formula": "{Second} + 1"}}) == LOOP
    assert await refusal(ada, "post", url, {"options": {"formula": "{First}"}}) == LOOP


async def test_a_loop_is_named_by_the_title_the_column_is_saved_with(
    app: FastAPI, join: Join
) -> None:
    ada, _, table, _ = await table_with_amount(app, join)
    first = (await new_column(ada, table, "First", "formula", {"formula": "{Amount}"}))["id"]
    await new_column(ada, table, "Second", "formula", {"formula": "{First} + 1"})
    body = {"title": "Loop", "options": {"formula": "{Second} + 1"}}
    refused = await refusal(ada, "post", f"/api/columns/{first}", body)
    assert refused == '"Loop" leads back to itself.'


async def test_a_total_with_more_than_500_steps_is_refused(app: FastAPI, join: Join) -> None:
    ada, _, table, _ = await table_with_amount(app, join)
    formula = "{Amount}"
    for level in range(1, 30):
        response = await ada.post(
            f"/api/tables/{table}/columns",
            json={"title": f"Level {level}", "kind": "formula", "options": {"formula": formula}},
        )
        if response.status_code == 422:
            assert response.json()["detail"] == f'"Level {level}" {TOO_LONG}'
            assert level > 2
            return
        formula = f"{{Level {level}}} + {{Level {level}}}"
    raise AssertionError("the doubling totals never reached the limit")


async def test_an_unknown_title_names_the_column(app: FastAPI, join: Join) -> None:
    ada, _, table, _ = await table_with_amount(app, join)
    body = {"title": "Bad", "kind": "formula", "options": {"formula": "{Nope} + 1"}}
    assert await refusal(ada, "post", f"/api/tables/{table}/columns", body) == (
        "There is no column called Nope in this table."
    )


async def test_a_formula_takes_only_its_formula_and_a_value_cannot_be_written_into_it(
    app: FastAPI, join: Join
) -> None:
    ada, _, table, _ = await table_with_amount(app, join)
    extra = {"title": "Extra", "kind": "formula", "options": {"formula": "1", "result": "number"}}
    assert (await ada.post(f"/api/tables/{table}/columns", json=extra)).status_code == 422
    double = (await new_column(ada, table, "Double", "formula", {"formula": "{Amount} * 2"}))["id"]
    row = (await row_order(app, table))[-1]
    body = {"rows": [{"id": row, "cells": {double: "5"}}]}
    assert await refusal(ada, "post", f"/api/tables/{table}/rows/change", body) == (
        "Row 1, Double: The table works this out. It cannot be set."
    )


async def test_a_nul_in_a_formula_is_refused(app: FastAPI, join: Join) -> None:
    ada, _, table, _ = await table_with_amount(app, join)
    body = {"title": "Bad", "kind": "formula", "options": {"formula": '"a\x00b"'}}
    assert await refusal(ada, "post", f"/api/tables/{table}/columns", body) == (
        "Use ordinary characters."
    )


async def test_a_column_a_formula_uses_cannot_change_its_kind_or_go(
    app: FastAPI, join: Join
) -> None:
    ada, _, table, amount = await table_with_amount(app, join)
    await new_column(ada, table, "Double", "formula", {"formula": "{Amount} * 2"})
    assert (
        await refusal(ada, "post", f"/api/columns/{amount}?dry=true", {"kind": "text"})
        == DOUBLE_USES
    )
    assert await refusal(ada, "post", f"/api/columns/{amount}", {"kind": "text"}) == DOUBLE_USES
    assert await refusal(ada, "delete", f"/api/columns/{amount}") == DOUBLE_USES
    await ok(ada.post(f"/api/columns/{amount}", json={"title": "Sum"}))
    assert (await last_row(ada, table))[amount] == "2.5"


async def test_a_column_used_by_a_lookup_cannot_be_removed_on_either_side(
    app: FastAPI, join: Join
) -> None:
    ada, book, table, _ = await table_with_amount(app, join)
    projects = await new_table(ada, book, "Projects")
    link = (await new_column(ada, table, "Projects", "link", {"table": projects}))["id"]
    partner = await partner_of(app, link)
    project_name = await column_named(app, projects, "Name")
    await new_column(ada, table, "Names", "lookup", {"link": link, "column": project_name})
    assert await refusal(ada, "delete", f"/api/columns/{link}") == NAMES_USES
    assert await refusal(ada, "delete", f"/api/columns/{partner}") == NAMES_USES


async def test_removing_a_table_counts_only_the_users_outside_it(app: FastAPI, join: Join) -> None:
    ada, book, table, _ = await table_with_amount(app, join)
    projects = await new_table(ada, book, "Projects")
    link = (await new_column(ada, table, "Projects", "link", {"table": projects}))["id"]
    project_name = await column_named(app, projects, "Name")
    await new_column(ada, table, "Names", "lookup", {"link": link, "column": project_name})
    assert await refusal(ada, "delete", f"/api/tables/{projects}") == NAMES_USES


async def test_a_name_column_can_be_a_formula_of_text_number_or_date_only(
    app: FastAPI, join: Join
) -> None:
    ada, _, table, _ = await table_with_amount(app, join)
    checked = (await new_column(ada, table, "Checked", "formula", {"formula": "1 = 1"}))["id"]
    words = (await new_column(ada, table, "Words", "formula", {"formula": '"a" & "b"'}))["id"]
    name = await column_named(app, table, "Name")
    refused = await refusal(ada, "post", f"/api/columns/{checked}/move", {"before": name})
    assert refused == (
        "The first column is the name of its table. Use text, a number or a date for it."
    )
    await ok(ada.post(f"/api/columns/{words}/move", json={"before": name}))
    assert (await last_row(ada, table))[words] == "ab"


async def test_a_lookup_shows_the_name_of_a_linked_row_as_its_formula_value(
    app: FastAPI, join: Join
) -> None:
    ada, book, table, _ = await table_with_amount(app, join)
    projects = await new_table(ada, book, "Projects")
    label = await new_column(ada, projects, "Label", "formula", {"formula": '"Project " & "A"'})
    name = await column_named(app, projects, "Name")
    await ok(ada.post(f"/api/columns/{label['id']}/move", json={"before": name}))
    await add_rows(ada, projects, [{"cells": {}}])
    project = (await row_order(app, projects))[-1]
    link = (await new_column(ada, table, "Projects", "link", {"table": projects}))["id"]
    row = (await row_order(app, table))[-1]
    body = {"rows": [{"id": row, "cells": {link: [project]}}]}
    await ok(ada.post(f"/api/tables/{table}/rows/change", json=body))
    shown = await last_row(ada, table)
    assert shown[link] == {"rows": [{"id": project, "name": "Project A"}], "total": 1}


async def test_a_kind_change_to_a_formula_drops_the_values_and_counts_them(
    app: FastAPI, join: Join
) -> None:
    ada, _, table, amount = await table_with_amount(app, join)
    body = {"kind": "formula", "options": {"formula": "1"}}
    assert (await ada.post(f"/api/columns/{amount}?dry=true", json=body)).json() == {"lost": 1}
    await ok(ada.post(f"/api/columns/{amount}", json=body))
    assert (await last_row(ada, table))[amount] == "1"


async def test_a_formula_changed_to_text_keeps_its_values_as_text(app: FastAPI, join: Join) -> None:
    ada, _, table, _ = await table_with_amount(app, join)
    double = (await new_column(ada, table, "Double", "formula", {"formula": "{Amount} * 2"}))["id"]
    dry = await ada.post(f"/api/columns/{double}?dry=true", json={"kind": "text"})
    assert dry.json() == {"lost": 0}
    await ok(ada.post(f"/api/columns/{double}", json={"kind": "text"}))
    assert (await last_row(ada, table))[double] == "5"


async def position_of(app: FastAPI, column: str) -> int:
    async with app.state.sessions() as session:
        found = await session.scalar(select(TableColumn.position).where(TableColumn.id == column))
    assert found is not None
    return found


async def test_a_move_to_the_front_that_makes_a_loop_through_the_names_is_refused(
    app: FastAPI, join: Join
) -> None:
    ada, book, table, _ = await table_with_amount(app, join)
    projects = await new_table(ada, book, "Projects")
    await new_column(ada, table, "Projects", "link", {"table": projects})
    project_name = await column_named(app, projects, "Name")
    # The link's partner in Projects is titled after its table, Table 1.
    head = (await new_column(ada, projects, "Head", "formula", {"formula": "{Table 1}"}))["id"]
    await ok(ada.post(f"/api/columns/{head}/move", json={"before": project_name}))
    name = await column_named(app, table, "Name")
    front = (await new_column(ada, table, "Front", "formula", {"formula": "{Projects}"}))["id"]
    refused = await refusal(ada, "post", f"/api/columns/{front}/move", {"before": name})
    assert refused in ('"Front" leads back to itself.', '"Head" leads back to itself.')
    assert await position_of(app, front) > await position_of(app, name)
