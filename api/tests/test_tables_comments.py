"""Comments on a row: who may write, change and delete them, and the limit per row."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import insert
from test_tables_books import (
    column_named,
    first_table,
    make_book,
    ok,
    settings,  # noqa: F401 - the fixture turns tables on
)
from test_teams import Join, add, make_team

from app.models import RowComment


async def setup(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str]:
    """Ada's table with one row. Returns her client, the team and the row."""
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    name = await column_named(app, table, "Name")
    made = await ok(
        ada.post(f"/api/tables/{table}/rows", json={"rows": [{"cells": {name: "Eggs"}}]})
    )
    return ada, team, str(made.json()[0]["id"])


async def comment(client: AsyncClient, row: str, text: str = "Looks good") -> dict[str, Any]:
    response = await ok(client.post(f"/api/rows/{row}/comments", json={"text": text}))
    return dict(response.json())


async def test_a_member_comments_and_the_row_counts_its_comments(join: Join, app: FastAPI) -> None:
    ada, team, row = await setup(join, app)
    made = await comment(ada, row)
    assert made["text"] == "Looks good"
    assert made["user_id"] is not None
    listed = (await ok(ada.get(f"/api/rows/{row}/comments"))).json()
    assert [item["id"] for item in listed] == [made["id"]]
    assert (await ok(ada.get(f"/api/rows/{row}"))).json()["comments"] == 1


async def test_only_the_author_changes_a_comment(join: Join, app: FastAPI) -> None:
    ada, team, row = await setup(join, app)
    bo = await join("bo")
    await add(app, team, "bo", "member")
    made = await comment(bo, row)
    assert (
        await ada.post(f"/api/row-comments/{made['id']}", json={"text": "No"})
    ).status_code == 403
    await ok(bo.post(f"/api/row-comments/{made['id']}", json={"text": "Changed"}))
    assert (await ok(ada.get(f"/api/rows/{row}/comments"))).json()[0]["text"] == "Changed"


async def test_the_author_or_an_owner_deletes_a_comment(join: Join, app: FastAPI) -> None:
    ada, team, row = await setup(join, app)
    bo = await join("bo")
    await add(app, team, "bo", "member")
    cy = await join("cy")
    await add(app, team, "cy", "member")
    by_bo = await comment(bo, row)
    by_cy = await comment(cy, row)
    assert (await bo.delete(f"/api/row-comments/{by_cy['id']}")).status_code == 403
    await ok(ada.delete(f"/api/row-comments/{by_cy['id']}"))
    await ok(bo.delete(f"/api/row-comments/{by_bo['id']}"))
    assert (await ok(ada.get(f"/api/rows/{row}"))).json()["comments"] == 0


async def test_a_row_holds_a_thousand_comments(join: Join, app: FastAPI) -> None:
    ada, _, row = await setup(join, app)
    async with app.state.sessions.begin() as session:
        await session.execute(
            insert(RowComment),
            [{"row_id": UUID(row), "user_id": None, "text": "old"} for _ in range(1000)],
        )
    response = await ada.post(f"/api/rows/{row}/comments", json={"text": "one more"})
    assert response.status_code == 409
    assert response.json()["detail"] == "A row holds 1000 comments."


@pytest.mark.parametrize("text", ["", "   ", "x" * 20_001, "bad\x00text"])
async def test_a_comment_must_be_readable(join: Join, app: FastAPI, text: str) -> None:
    ada, _, row = await setup(join, app)
    assert (await ada.post(f"/api/rows/{row}/comments", json={"text": text})).status_code == 422


@pytest.mark.parametrize(
    ("who", "status"),
    [("owner", 201), ("member", 201), ("viewer", 403), ("outsider", 404), ("unknown", 404)],
)
async def test_every_role_may_comment_only_if_it_is_a_member(
    join: Join, app: FastAPI, who: str, status: int
) -> None:
    ada, team, row = await setup(join, app)
    client = ada
    if who in ("member", "viewer", "outsider"):
        client = await join(who)
        if who != "outsider":
            await add(app, team, who, who)
    target = str(uuid4()) if who == "unknown" else row
    response = await client.post(f"/api/rows/{target}/comments", json={"text": "hi"})
    assert response.status_code == status, response.text


async def test_a_comment_of_an_unknown_id_is_not_found(join: Join, app: FastAPI) -> None:
    ada, _, _ = await setup(join, app)
    assert (await ada.post(f"/api/row-comments/{uuid4()}", json={"text": "x"})).status_code == 404
    assert (await ada.delete(f"/api/row-comments/{uuid4()}")).status_code == 404
    assert (await ada.get(f"/api/rows/{uuid4()}/comments")).status_code == 404
