"""Formulas: how a formula is written, checked, stored and worked out, against the real database."""

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from test_tables_books import column_named, ok
from test_tables_rows import add_rows, new_column, setup
from test_teams import Join

from app.config import Settings


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def cells_of(client: AsyncClient, table: str) -> list[dict[str, Any]]:
    response = await ok(client.post(f"/api/tables/{table}/query", json={}))
    return [row["cells"] for row in response.json()["rows"]]


async def test_a_formula_works_out_its_value_for_each_row(app: FastAPI, join: Join) -> None:
    ada, _, _, table, _ = await setup(join, app)
    name = await column_named(app, table, "Name")
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    await add_rows(ada, table, [{"cells": {name: "Ana", amount: "2.5"}}])
    double = await new_column(ada, table, "Double", "formula", {"formula": "{Amount} * 2"})
    assert double["options"] == {"formula": "{Amount} * 2", "result": "number"}
    cells = await cells_of(ada, table)
    assert (cells[-1][name], cells[-1][double["id"]]) == ("Ana", "5")
