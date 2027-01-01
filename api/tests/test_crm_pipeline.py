"""The pipeline of a CRM, the rules of moving a deal to Lost or Won, and who may set the chances."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import update
from test_crm_books import crm_with_roles, stage_choices
from test_crm_imports import into
from test_crm_timeline import change, stage_id
from test_tables_books import ok, shown
from test_teams import Join, add

from app.config import Settings
from app.crm.sample import CHANCES
from app.models import CrmEntry, TableRow


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.crm_enabled = True
    return settings


async def deal(
    client: AsyncClient,
    crm: dict[str, Any],
    book: dict[str, Any],
    title: str,
    stage: str | None,
    value: str | None = None,
) -> str:
    """A deal with its title, stage and value. Its stage is a name of the pipeline, or none."""
    roles = crm["roles"]
    cells: dict[str, Any] = {roles["deals.title"]: title}
    if stage is not None:
        cells[roles["deals.stage"]] = stage_id(book, stage)
    if stage == "Lost":
        cells[roles["deals.lost_because"]] = "Price"
    if value is not None:
        cells[roles["deals.value"]] = value
    body = {"rows": [{"cells": cells}]}
    return str(
        (await ok(client.post(f"/api/tables/{roles['deals']}/rows", json=body))).json()[0]["id"]
    )


async def pipeline(client: AsyncClient, crm: str) -> dict[str, Any]:
    response = await client.get(f"/api/crm/{crm}/pipeline")
    assert response.status_code == 200, response.text
    return dict(response.json())


def line(body: dict[str, Any], name: str) -> dict[str, Any]:
    return next(found for found in body["stages"] if found["stage"] == name)


async def test_each_stage_counts_and_sums_its_deals_with_the_expected_value(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    book = await shown(ada, crm["book_id"])
    await deal(ada, crm, book, "A", "New", "100")
    await deal(ada, crm, book, "B", "Talking", "50.5")
    await deal(ada, crm, book, "C", "Offer", "200")
    await deal(ada, crm, book, "D", "Won", "10")
    await deal(ada, crm, book, "E", "Lost", "20")
    await deal(ada, crm, book, "F", None, "999")
    body = await pipeline(ada, crm["id"])
    assert [found["stage"] for found in body["stages"]] == [
        "New",
        "Talking",
        "Offer",
        "Won",
        "Lost",
    ]
    # F has no stage, so it is a new deal and gets the first stage, New.
    assert (line(body, "New")["count"], line(body, "New")["total"]) == (2, "1099")
    assert line(body, "New")["expected"] == "109.9"
    assert line(body, "Talking")["total"] == "50.5"
    assert line(body, "Talking")["expected"] == "15.15"
    assert line(body, "Offer")["expected"] == "120"
    assert line(body, "Won")["expected"] == "10"
    assert line(body, "Lost")["expected"] == "0"
    assert {name: body["chances"][stage_id(book, name)] for name in CHANCES} == CHANCES


async def test_an_empty_pipeline_counts_nothing(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    body = await pipeline(ada, crm["id"])
    assert all(found["count"] == 0 and found["total"] == "0" for found in body["stages"])
    assert all(found["stale"] == [] for found in body["stages"])


async def test_a_deal_standing_too_long_in_an_open_stage_is_marked(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    book = await shown(ada, crm["book_id"])
    old = await deal(ada, crm, book, "Old", "New")
    won = await deal(ada, crm, book, "Won", "Won")
    fresh = await deal(ada, crm, book, "Fresh", "Talking")
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(TableRow)
            .where(TableRow.id.in_([old, won]))
            .values(created_at=TableRow.created_at - timedelta(days=20))
        )
    body = await pipeline(ada, crm["id"])
    stale = line(body, "New")["stale"]
    assert [(item["name"], item["days"]) for item in stale] == [("Old", 20)]
    assert line(body, "Won")["stale"] == []
    assert fresh not in [item["id"] for item in body["stages"][1]["stale"]]
    await ada.post(f"/api/crm/{crm['id']}/pipeline", json={"stale_days": 30})
    assert line(await pipeline(ada, crm["id"]), "New")["stale"] == []


async def test_a_moved_deal_counts_its_days_from_the_move(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    book = await shown(ada, crm["book_id"])
    moved = await deal(ada, crm, book, "Moved", "New")
    await change(
        ada, crm["roles"]["deals"], moved, {crm["roles"]["deals.stage"]: stage_id(book, "Talking")}
    )
    async with app.state.sessions.begin() as session:
        await session.execute(update(CrmEntry).values(at=CrmEntry.at - timedelta(days=20)))
    body = await pipeline(ada, crm["id"])
    assert [(item["name"], item["days"]) for item in line(body, "Talking")["stale"]] == [
        ("Moved", 20)
    ]


async def test_the_owner_sets_the_chances_and_the_stale_days(join: Join, app: FastAPI) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    book = await shown(ada, crm["book_id"])
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    mia = await join("mia")
    await add(app, team, "mia", "member")
    oli = await join("oli")
    url = f"/api/crm/{crm['id']}/pipeline"
    assert (await vic.get(url)).status_code == 200
    assert (await mia.post(url, json={"stale_days": 5})).status_code == 403
    assert (await vic.post(url, json={"stale_days": 5})).status_code == 403
    assert (await oli.get(url)).status_code == 404
    assert (await oli.post(url, json={"stale_days": 5})).status_code == 404
    assert (await ada.post(url, json={"chances": {"Maybe": 5}})).status_code == 422
    offer = stage_id(book, "Offer")
    assert (await ada.post(url, json={"chances": {offer: 101}})).status_code == 422
    assert (await ada.post(url, json={"stale_days": 0})).status_code == 422
    assert (await ada.post(url, json={"stale_days": 366})).status_code == 422
    saved = await ada.post(url, json={"chances": {offer: 80}, "stale_days": 21})
    assert saved.status_code == 204
    body = await pipeline(ada, crm["id"])
    assert body["chances"][offer] == 80 and body["chances"][stage_id(book, "New")] == 10
    assert body["stale_days"] == 21


async def test_a_move_to_lost_needs_the_reason_and_changes_nothing_without_it(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    roles = crm["roles"]
    book = await shown(ada, crm["book_id"])
    lost = await deal(ada, crm, book, "Lost one", "Talking")
    refused = await ada.post(
        f"/api/tables/{roles['deals']}/rows/change",
        json={"rows": [{"id": lost, "cells": {roles["deals.stage"]: stage_id(book, "Lost")}}]},
    )
    assert refused.status_code == 422
    assert refused.json() == {"detail": "Say why the deal was lost."}
    assert line(await pipeline(ada, crm["id"]), "Talking")["count"] == 1
    await change(
        ada,
        roles["deals"],
        lost,
        {roles["deals.stage"]: stage_id(book, "Lost"), roles["deals.lost_because"]: "Price"},
    )
    assert line(await pipeline(ada, crm["id"]), "Lost")["count"] == 1


async def test_a_reason_kept_before_is_enough_for_lost(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    roles = crm["roles"]
    book = await shown(ada, crm["book_id"])
    lost = await deal(ada, crm, book, "Again", "Offer")
    await change(ada, roles["deals"], lost, {roles["deals.lost_because"]: "Budget"})
    await change(ada, roles["deals"], lost, {roles["deals.stage"]: stage_id(book, "Lost")})
    assert line(await pipeline(ada, crm["id"]), "Lost")["count"] == 1


async def test_a_move_to_won_sets_the_close_day_when_it_is_empty(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    roles = crm["roles"]
    book = await shown(ada, crm["book_id"])
    today = datetime.now(UTC).date().isoformat()
    won = await deal(ada, crm, book, "Won one", "Offer")
    await change(ada, roles["deals"], won, {roles["deals.stage"]: stage_id(book, "Won")})
    rows = await ok(ada.get(f"/api/rows/{won}"))
    assert rows.json()["cells"][roles["deals.close_day"]] == today
    kept = await deal(ada, crm, book, "Kept", "Offer")
    await change(
        ada,
        roles["deals"],
        kept,
        {roles["deals.stage"]: stage_id(book, "Won"), roles["deals.close_day"]: "2026-06-01"},
    )
    kept_row = await ok(ada.get(f"/api/rows/{kept}"))
    assert kept_row.json()["cells"][roles["deals.close_day"]] == "2026-06-01"


async def test_a_pipeline_of_an_unknown_crm_is_not_found(join: Join) -> None:
    ada = await join("ada")
    assert (await ada.get(f"/api/crm/{uuid4()}/pipeline")).status_code == 404


async def set_stage_choices(
    client: AsyncClient, column: str, choices: list[dict[str, Any]]
) -> None:
    sent = [{"id": c.get("id"), "name": c["name"], "colour": c["colour"]} for c in choices]
    response = await client.post(
        f"/api/columns/{column}", json={"kind": "choice", "options": {"choices": sent}}
    )
    assert response.status_code == 204, response.text


async def test_a_renamed_stage_keeps_its_deals_and_its_chance(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    book = await shown(ada, crm["book_id"])
    await deal(ada, crm, book, "A", "Talking", "100")
    url = f"/api/crm/{crm['id']}/pipeline"
    assert (
        await ada.post(url, json={"chances": {stage_id(book, "Talking"): 50}})
    ).status_code == 204
    renamed = [dict(c, name="Call") if c["name"] == "Talking" else c for c in stage_choices(book)]
    await set_stage_choices(ada, crm["roles"]["deals.stage"], renamed)
    body = await pipeline(ada, crm["id"])
    assert [found["stage"] for found in body["stages"]] == ["New", "Call", "Offer", "Won", "Lost"]
    assert (line(body, "Call")["count"], line(body, "Call")["expected"]) == (1, "50")


async def test_an_added_stage_is_open_in_its_place_with_chance_zero(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    book = await shown(ada, crm["book_id"])
    choices = stage_choices(book)
    added = [*choices[:3], {"name": "Demo", "colour": "pink"}, *choices[3:]]
    await set_stage_choices(ada, crm["roles"]["deals.stage"], added)
    book = await shown(ada, crm["book_id"])
    demo = stage_id(book, "Demo")
    await deal(ada, crm, book, "A", "Demo", "10")
    body = await pipeline(ada, crm["id"])
    assert [found["stage"] for found in body["stages"]][3] == "Demo"
    assert body["chances"][demo] == 0
    assert line(body, "Demo")["count"] == 1
    assert line(body, "Demo")["expected"] == "0"


async def test_a_new_deal_without_a_stage_gets_the_first_stage(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    book = await shown(ada, crm["book_id"])
    await deal(ada, crm, book, "A", None, "10")
    body = await pipeline(ada, crm["id"])
    assert (line(body, "New")["count"], line(body, "New")["total"]) == (1, "10")


async def test_a_deal_made_by_hand_as_lost_needs_its_reason(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    book = await shown(ada, crm["book_id"])
    cells = {
        crm["roles"]["deals.title"]: "Pilot",
        crm["roles"]["deals.stage"]: stage_id(book, "Lost"),
    }
    url = f"/api/tables/{crm['roles']['deals']}/rows"
    refused = await ada.post(url, json={"rows": [{"cells": cells}]})
    assert refused.status_code == 422
    assert refused.json() == {"detail": "Say why the deal was lost."}
    cells[crm["roles"]["deals.lost_because"]] = "Price"
    await ok(ada.post(url, json={"rows": [{"cells": cells}]}))
    assert line(await pipeline(ada, crm["id"]), "Lost")["count"] == 1


async def test_a_deal_imported_as_lost_needs_no_reason_and_an_empty_stage_gets_the_first(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    query = await into(app, crm, "deals", [("Title", "Title"), ("Stage", "Stage")])
    text = "Title,Stage\nPilot,\nOld,Lost\n"
    response = await ada.post(
        f"/api/teams/{crm['team_id']}/import/csv",
        params={"into": query},
        content=text.encode(),
        headers={"Content-Type": "text/csv"},
    )
    assert response.status_code == 201, response.text
    body = await pipeline(ada, crm["id"])
    assert (line(body, "New")["count"], line(body, "Lost")["count"]) == (1, 1)


async def test_at_most_50_standing_deals_are_listed_and_the_count_of_all_is_given(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    book = await shown(ada, crm["book_id"])
    roles = crm["roles"]
    cells = [
        {roles["deals.title"]: f"Deal {n}", roles["deals.stage"]: stage_id(book, "New")}
        for n in range(55)
    ]
    made = await ok(
        ada.post(f"/api/tables/{roles['deals']}/rows", json={"rows": [{"cells": c} for c in cells]})
    )
    ids = [row["id"] for row in made.json()]
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(TableRow)
            .where(TableRow.id.in_(ids))
            .values(created_at=TableRow.created_at - timedelta(days=20))
        )
    new = line(await pipeline(ada, crm["id"]), "New")
    assert (new["count"], new["stale_count"], len(new["stale"])) == (55, 55, 50)
    assert all(item["days"] == 20 for item in new["stale"])
