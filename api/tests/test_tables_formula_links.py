"""Lookups and rollups over links, loops between columns, what a change may break, and formulas
as names. Each is checked against the real database."""

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from test_tables_books import column_named, ok
from test_tables_rows import add_rows, new_column, new_table, row_order, setup
from test_teams import Join

from app.config import Settings


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def linked(app: FastAPI, join: Join) -> dict[str, Any]:
    """Ana, in Table 1, is linked to Alpha and Beta of Projects. Her row is the last one."""
    ada, _, book, table, _ = await setup(join, app)
    projects = await new_table(ada, book, "Projects")
    project_name = await column_named(app, projects, "Name")
    amount = (await new_column(ada, projects, "Budget", "number"))["id"]
    await add_rows(ada, projects, [{"cells": {project_name: "Alpha", amount: "10"}}])
    await add_rows(ada, projects, [{"cells": {project_name: "Beta", amount: "2.5"}}])
    alpha, beta = await row_order(app, projects)
    name = await column_named(app, table, "Name")
    link = (await new_column(ada, table, "Projects", "link", {"table": projects}))["id"]
    await add_rows(ada, table, [{"cells": {name: "Ana"}}])
    ana = (await row_order(app, table))[-1]
    body = {"rows": [{"id": ana, "cells": {link: [alpha, beta]}}]}
    await ok(ada.post(f"/api/tables/{table}/rows/change", json=body))
    return {
        "ada": ada,
        "book": book,
        "table": table,
        "projects": projects,
        "link": link,
        "budget": amount,
        "name": name,
        "project_name": project_name,
    }


async def shown(ada: AsyncClient, table: str, column: str) -> object:
    return await shown_row(ada, table, -1, column)


async def shown_row(ada: AsyncClient, table: str, index: int, column: str) -> object:
    response = await ok(ada.post(f"/api/tables/{table}/query", json={}))
    return response.json()["rows"][index]["cells"][column]


async def test_a_lookup_shows_the_values_of_the_linked_rows_and_their_count(
    app: FastAPI, join: Join
) -> None:
    made = await linked(app, join)
    ada, table = made["ada"], made["table"]
    lookup = await new_column(
        ada, table, "Names", "lookup", {"link": made["link"], "column": made["project_name"]}
    )
    assert await shown(ada, table, lookup["id"]) == {"values": ["Alpha", "Beta"], "total": 2}


async def test_a_lookup_of_a_number_reads_it_as_text_and_an_empty_link_has_no_values(
    app: FastAPI, join: Join
) -> None:
    made = await linked(app, join)
    ada, table = made["ada"], made["table"]
    lookup = await new_column(
        ada, table, "Budgets", "lookup", {"link": made["link"], "column": made["budget"]}
    )
    assert await shown(ada, table, lookup["id"]) == {"values": ["10", "2.5"], "total": 2}
    text = await new_column(ada, table, "Joined", "formula", {"formula": '{Budgets} & "!"'})
    assert await shown(ada, table, text["id"]) == "10, 2.5!"


async def test_rollups_count_fill_add_average_and_take_the_least_and_greatest(
    app: FastAPI, join: Join
) -> None:
    made = await linked(app, join)
    ada, table, link, budget = made["ada"], made["table"], made["link"], made["budget"]
    cases = {
        "count": ("count", None, "2"),
        "filled": ("filled", budget, "2"),
        "sum": ("sum", budget, "12.5"),
        "average": ("average", budget, "6.25"),
        "min": ("min", budget, "2.5"),
        "max": ("max", budget, "10"),
    }
    for title, (count, column, expected) in cases.items():
        options = {"link": link, "count": count}
        if column is not None:
            options["column"] = column
        rollup = await new_column(ada, table, title, "rollup", options)
        assert await shown(ada, table, rollup["id"]) == expected, title


async def test_a_rollup_with_no_linked_rows_counts_zero_or_is_empty(
    app: FastAPI, join: Join
) -> None:
    made = await linked(app, join)
    ada, table, link, budget = made["ada"], made["table"], made["link"], made["budget"]
    await add_rows(ada, table, [{"cells": {made["name"]: "Empty"}}])
    count = await new_column(ada, table, "Count", "rollup", {"link": link, "count": "count"})
    sum_ = await new_column(
        ada, table, "Sum", "rollup", {"link": link, "column": budget, "count": "sum"}
    )
    assert await shown(ada, table, count["id"]) == "0"
    assert await shown(ada, table, sum_["id"]) == "0"
    assert await shown_row(ada, table, -1, link) == {"rows": [], "total": 0}


async def test_a_lookup_filters_as_text_and_is_not_sorted(app: FastAPI, join: Join) -> None:
    made = await linked(app, join)
    ada, table = made["ada"], made["table"]
    lookup = await new_column(
        ada, table, "Names", "lookup", {"link": made["link"], "column": made["project_name"]}
    )
    contains = {"filter": {"column": lookup["id"], "op": "contains", "value": "bet"}}
    response = await ok(ada.post(f"/api/tables/{table}/query", json=contains))
    assert response.json()["total"] == 1
    assert await shown_row(ada, table, 0, lookup["id"]) == {"values": [], "total": 0}
    refused = await ada.post(
        f"/api/tables/{table}/query",
        json={"sort": [{"column": lookup["id"]}]},
    )
    assert refused.status_code == 422
