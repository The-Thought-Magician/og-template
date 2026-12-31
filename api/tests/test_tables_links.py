"""Link cells: what a cell reads (the first 100 rows by place, and the count of all of them), and
how it is written (a list, or some rows added and removed), with both sides kept in step."""

from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text
from test_tables_books import column_named, ok
from test_tables_rows import add_rows, new_column, new_table, setup
from test_teams import Join

from app.config import Settings


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def linked_tables(app: FastAPI, join: Join) -> tuple[AsyncClient, str, str, str, str, str]:
    """Ada's book: Projects (the first table) with a link column to Tasks, and Tasks.

    Returns the client, Projects, its link column, Tasks, the Name column of Tasks, and the
    partner column in Tasks.
    """
    ada, _, book, projects, _ = await setup(join, app)
    tasks = await new_table(ada, book, "Tasks")
    names = await column_named(app, tasks, "Name")
    link = await new_column(ada, projects, "Tasks", "link", {"table": tasks})
    return ada, projects, link["id"], tasks, names, link["options"]["partner"]


async def rows_with(ada: AsyncClient, table: str, name: str, titles: list[str]) -> list[str]:
    made = await add_rows(ada, table, [{"cells": {name: title}} for title in titles])
    return [row["id"] for row in made.json()]


async def cell(ada: AsyncClient, row: str, column: str) -> dict[str, Any]:
    return (await ok(ada.get(f"/api/rows/{row}"))).json()["cells"][column]


async def write(ada: AsyncClient, table: str, row: str, column: str, value: object) -> int:
    body = {"rows": [{"id": row, "cells": {column: value}}]}
    return (await ada.post(f"/api/tables/{table}/rows/change", json=body)).status_code


async def held_links(
    app: FastAPI, project: str, link: str, partner: str, names: str, count: int
) -> None:
    """Puts `count` tasks named u1, u2, ... into a project's cell, straight into the database.

    That is much quicker than one request for each row, and the cell reads the same.
    """
    stored = UUID(link) < UUID(partner)
    key = link if stored else partner
    statement = text(
        """
        WITH made AS (
            INSERT INTO table_rows (id, table_id, cells, position, created_at, updated_at)
            SELECT gen_random_uuid(), tasks.table_id,
                   jsonb_build_object(CAST(:names AS text), 'u' || g), g, now(), now()
            FROM generate_series(1, :count) AS g, (
                SELECT table_id FROM table_columns WHERE id = CAST(:partner AS uuid)
            ) AS tasks
            RETURNING id, position
        )
        INSERT INTO row_links (column_id, row_id, target_id, position)
        SELECT CAST(:key AS uuid),
               CASE WHEN :stored THEN CAST(:project AS uuid) ELSE made.id END,
               CASE WHEN :stored THEN made.id ELSE CAST(:project AS uuid) END,
               made.position
        FROM made
        """
    )
    async with app.state.sessions.begin() as session:
        await session.execute(
            statement,
            {
                "count": count,
                "partner": partner,
                "names": names,
                "key": key,
                "stored": stored,
                "project": project,
            },
        )


async def test_a_cell_reads_its_first_100_rows_by_place_and_counts_them_all(
    app: FastAPI, join: Join
) -> None:
    ada, projects, link, _, names, partner = await linked_tables(app, join)
    project = (await add_rows(ada, projects, [{"cells": {}}])).json()[0]["id"]
    await held_links(app, project, link, partner, names, 10_000)
    shown = await cell(ada, project, link)
    assert shown["total"] == 10_000
    assert [row["name"] for row in shown["rows"]] == [f"u{n}" for n in range(1, 101)]


async def test_a_list_replaces_the_cell_and_null_empties_it(app: FastAPI, join: Join) -> None:
    ada, projects, link, tasks, name, _ = await linked_tables(app, join)
    project = (await add_rows(ada, projects, [{"cells": {}}])).json()[0]["id"]
    a, b = await rows_with(ada, tasks, name, ["a", "b"])
    assert await write(ada, projects, project, link, [a, b]) == 200
    assert await cell(ada, project, link) == {
        "rows": [{"id": a, "name": "a"}, {"id": b, "name": "b"}],
        "total": 2,
    }
    assert await write(ada, projects, project, link, None) == 200
    assert await cell(ada, project, link) == {"rows": [], "total": 0}


async def test_a_list_or_a_change_of_more_than_100_rows_is_refused(
    app: FastAPI, join: Join
) -> None:
    ada, projects, link, tasks, name, _ = await linked_tables(app, join)
    project = (await add_rows(ada, projects, [{"cells": {}}])).json()[0]["id"]
    ids = await rows_with(ada, tasks, name, [f"t{n}" for n in range(101)])
    assert await write(ada, projects, project, link, ids) == 422
    assert await write(ada, projects, project, link, {"add": ids[:60], "remove": ids[60:]}) == 422


async def test_a_list_is_refused_when_the_cell_holds_more_than_100_and_nothing_changes(
    app: FastAPI, join: Join
) -> None:
    ada, projects, link, tasks, name, partner = await linked_tables(app, join)
    project = (await add_rows(ada, projects, [{"cells": {}}])).json()[0]["id"]
    await held_links(app, project, link, partner, name, 150)
    ids = await rows_with(ada, tasks, name, ["new"])
    assert await write(ada, projects, project, link, ids) == 409
    assert await write(ada, projects, project, link, None) == 409
    assert (await cell(ada, project, link))["total"] == 150
    assert await write(ada, projects, project, link, {"add": ids}) == 200
    assert (await cell(ada, project, link))["total"] == 151


async def test_add_and_remove_change_some_rows_and_adding_a_held_row_changes_nothing(
    app: FastAPI, join: Join
) -> None:
    ada, projects, link, tasks, name, _ = await linked_tables(app, join)
    project = (await add_rows(ada, projects, [{"cells": {}}])).json()[0]["id"]
    a, b, c = await rows_with(ada, tasks, name, ["a", "b", "c"])
    assert await write(ada, projects, project, link, {"add": [a, b]}) == 200
    assert await write(ada, projects, project, link, {"add": [b, c]}) == 200
    assert [row["id"] for row in (await cell(ada, project, link))["rows"]] == [a, b, c]
    assert await write(ada, projects, project, link, {"remove": [a]}) == 200
    assert await write(ada, projects, project, link, {"remove": [a]}) == 200
    assert await cell(ada, project, link) == {
        "rows": [{"id": b, "name": "b"}, {"id": c, "name": "c"}],
        "total": 2,
    }


async def test_both_sides_stay_in_step_for_a_list_and_for_add_and_remove(
    app: FastAPI, join: Join
) -> None:
    ada, projects, link, tasks, name, partner = await linked_tables(app, join)
    project = (await add_rows(ada, projects, [{"cells": {}}])).json()[0]["id"]
    (task,) = await rows_with(ada, tasks, name, ["a"])
    assert await write(ada, projects, project, link, [task]) == 200
    assert (await cell(ada, task, partner))["rows"] == [{"id": project, "name": ""}]
    assert await write(ada, tasks, task, partner, {"remove": [project]}) == 200
    assert await cell(ada, project, link) == {"rows": [], "total": 0}
    assert await write(ada, tasks, task, partner, {"add": [project]}) == 200
    assert await cell(ada, project, link) == {"rows": [{"id": task, "name": "a"}], "total": 1}


async def test_a_link_to_its_own_table_is_written_on_both_sides(app: FastAPI, join: Join) -> None:
    ada, _, book, _, _ = await setup(join, app)
    items = await new_table(ada, book, "Items")
    name = await column_named(app, items, "Name")
    parent = await new_column(ada, items, "Parent", "link", {"table": items})
    partner = parent["options"]["partner"]
    a, b = await rows_with(ada, items, name, ["a", "b"])
    assert await write(ada, items, a, parent["id"], {"add": [b, a]}) == 200
    assert await cell(ada, a, parent["id"]) == {
        "rows": [{"id": b, "name": "b"}, {"id": a, "name": "a"}],
        "total": 2,
    }
    assert await cell(ada, b, partner) == {"rows": [{"id": a, "name": "a"}], "total": 1}
    assert await write(ada, items, b, partner, {"remove": [a]}) == 200
    assert await cell(ada, a, parent["id"]) == {"rows": [{"id": a, "name": "a"}], "total": 1}


async def test_a_link_write_that_is_not_a_list_or_add_and_remove_is_refused(
    app: FastAPI, join: Join
) -> None:
    ada, projects, link, tasks, name, _ = await linked_tables(app, join)
    project = (await add_rows(ada, projects, [{"cells": {}}])).json()[0]["id"]
    (task,) = await rows_with(ada, tasks, name, ["a"])
    for value in ({"other": []}, {"add": "x"}, {"add": [task], "remove": [task]}):
        assert await write(ada, projects, project, link, value) == 422, value
    assert await cell(ada, project, link) == {"rows": [], "total": 0}


async def test_the_other_side_holds_any_number_of_rows_and_reads_the_first_100(
    app: FastAPI, join: Join
) -> None:
    ada, projects, link, tasks, name, partner = await linked_tables(app, join)
    (task,) = await rows_with(ada, tasks, name, ["task"])
    project_names = await column_named(app, projects, "Name")
    ids = await rows_with(ada, projects, project_names, [f"p{n}" for n in range(120)])
    assert await write(ada, tasks, task, partner, {"add": ids[:60]}) == 200
    assert await write(ada, tasks, task, partner, {"add": ids[60:]}) == 200
    shown = await cell(ada, task, partner)
    assert shown["total"] == 120
    assert [row["name"] for row in shown["rows"]] == [f"p{n}" for n in range(100)]
    assert await write(ada, tasks, task, partner, {"add": ids[:60]}) == 200
    assert (await cell(ada, task, partner))["total"] == 120
