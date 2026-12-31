"""What a page costs with worked-out columns: one query for all of its formula, lookup and rollup
values, and the time of a page of 200 from 50,000 rows and of a rollup over 20,000 links."""

import random
import time
from collections.abc import Awaitable, Callable

import pytest
from fastapi import FastAPI
from sqlalchemy import event
from test_tables_books import column_named, ok
from test_tables_filters import made_table
from test_tables_paging import fill
from test_tables_rows import add_rows, new_column, new_table, setup
from test_teams import Join

from app.config import Settings

FORMULAS = [
    "{Amount} * 2",
    '{Name} & "!"',
    "LEN({Name})",
    "ROUND({Amount} / 3, 2)",
    'IF({Amount} > 500, "big", "small")',
]


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def count_statements(app: FastAPI, run: Callable[[], Awaitable[None]]) -> int:
    """How many statements the database runs while `run` is awaited."""
    statements: list[str] = []
    engine = app.state.sessions.kw["bind"].sync_engine

    def seen(connection: object, cursor: object, statement: str, *rest: object) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        await run()
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    return len(statements)


async def test_worked_out_values_of_a_page_come_in_one_query(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    await add_rows(ada, table, [{"cells": {name: "one", amount: "1"}}])

    async def page() -> None:
        await ok(ada.post(f"/api/tables/{table}/query", json={}))

    plain = await count_statements(app, page)
    for number, formula in enumerate(FORMULAS, start=1):
        await new_column(ada, table, f"F{number}", "formula", {"formula": formula})
    rows = [{"cells": {name: f"more {n}", amount: str(n)}} for n in range(199)]
    await add_rows(ada, table, rows)
    assert await count_statements(app, page) == plain + 1


async def test_a_page_of_200_from_50000_rows_with_formulas_a_filter_and_a_sort_is_quick(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    await fill(app, table, amount, name, 50_000)
    for number, formula in enumerate(FORMULAS, start=1):
        await new_column(ada, table, f"F{number}", "formula", {"formula": formula})
    third = (await new_column(ada, table, "Third", "formula", {"formula": FORMULAS[3]}))["id"]
    body = {
        "filter": {"column": name, "op": "contains", "value": "row 1"},
        "sort": [{"column": third, "dir": "desc"}],
        "limit": 200,
    }
    started = time.perf_counter()
    page = (await ok(ada.post(f"/api/tables/{table}/query", json=body))).json()
    elapsed = time.perf_counter() - started
    assert len(page["rows"]) == 200
    assert page["total"] > 200
    assert elapsed < 5.0, f"{elapsed:.2f} seconds"


async def test_a_rollup_sum_over_20000_links_sorted_by_it_is_quick(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, _ = await setup(join, app)
    name = await column_named(app, table, "Name")
    other = await new_table(ada, book, "Other")
    other_name = await column_named(app, other, "Name")
    amount = (await new_column(ada, other, "Amount", "number"))["id"]
    targets = (
        await add_rows(
            ada, other, [{"cells": {other_name: f"t{n}", amount: str(n)}} for n in range(100)]
        )
    ).json()
    target_ids = [row["id"] for row in targets]
    link = (await new_column(ada, table, "Links", "link", {"table": other}))["id"]
    total = (
        await new_column(
            ada, table, "Total", "rollup", {"link": link, "column": amount, "count": "sum"}
        )
    )["id"]
    rng = random.Random(7)
    picks = {n: rng.sample(range(100), 20) for n in range(1000)}
    made = []
    for start in range(0, 1000, 500):
        cells = [{"cells": {name: f"r{n}"}} for n in range(start, start + 500)]
        made += (await add_rows(ada, table, cells)).json()
    for start in range(0, 1000, 500):
        changes = [
            {"id": made[n]["id"], "cells": {link: [target_ids[i] for i in picks[n]]}}
            for n in range(start, start + 500)
        ]
        await ok(ada.post(f"/api/tables/{table}/rows/change", json={"rows": changes}))
    body = {"sort": [{"column": total, "dir": "desc"}], "limit": 200}
    started = time.perf_counter()
    page = (await ok(ada.post(f"/api/tables/{table}/query", json=body))).json()
    elapsed = time.perf_counter() - started
    assert len(page["rows"]) == 200
    shown = [int(row["cells"][total]) for row in page["rows"]]
    assert shown == sorted(shown, reverse=True)
    top = page["rows"][0]["cells"]
    worked_out = sum(picks[int(top[name][1:])])
    assert int(top[total]) == worked_out
    assert elapsed < 5.0, f"{elapsed:.2f} seconds"
