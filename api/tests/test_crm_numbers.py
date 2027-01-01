"""Numbers of a CRM's deals: by month, the share won, the mean days to win, and by owner."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import update
from test_crm_books import crm_with_roles
from test_crm_timeline import change, stage_id
from test_tables_books import ok, shown
from test_teams import Join, add, user_id

from app.config import Settings
from app.models import CrmEntry, TableRow


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.crm_enabled = True
    return settings


async def deal(
    client: AsyncClient,
    crm: dict[str, Any],
    title: str,
    stage: str,
    value: str,
    owner: str | None,
) -> str:
    roles = crm["roles"]
    book = await shown(client, crm["book_id"])
    cells: dict[str, Any] = {
        roles["deals.title"]: title,
        roles["deals.stage"]: stage_id(book, stage),
        roles["deals.value"]: value,
    }
    if owner is not None:
        cells[roles["deals.owner"]] = owner
    body = {"rows": [{"cells": cells}]}
    return str(
        (await ok(client.post(f"/api/tables/{roles['deals']}/rows", json=body))).json()[0]["id"]
    )


async def age(app: FastAPI, deal_id: str, created: datetime | None, moved: datetime | None) -> None:
    """Sets when a deal was made and when its stage last moved, for the numbers."""
    async with app.state.sessions.begin() as session:
        if created is not None:
            await session.execute(
                update(TableRow).where(TableRow.id == UUID(deal_id)).values(created_at=created)
            )
        if moved is not None:
            await session.execute(
                update(CrmEntry).where(CrmEntry.row_id == UUID(deal_id)).values(at=moved)
            )


async def test_the_numbers_count_the_decided_deals_by_month_and_owner(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    mia = await join("mia")
    await add(app, team, "mia", "member")
    ada_id = str(await user_id(app, "ada"))
    mia_id = str(await user_id(app, "mia"))
    book = await shown(ada, crm["book_id"])
    stage = crm["roles"]["deals.stage"]
    won_old = await deal(ada, crm, "Old win", "New", "100", ada_id)
    lost_old = await deal(ada, crm, "Old loss", "Talking", "50", None)
    new_win = await deal(mia, crm, "New win", "Won", "25", mia_id)
    await deal(ada, crm, "Open", "Offer", "900", ada_id)
    await change(ada, crm["roles"]["deals"], won_old, {stage: stage_id(book, "Won")})
    await change(
        ada,
        crm["roles"]["deals"],
        lost_old,
        {stage: stage_id(book, "Lost"), crm["roles"]["deals.lost_because"]: "Price"},
    )
    await age(app, won_old, datetime(2026, 11, 5, tzinfo=UTC), datetime(2026, 11, 15, tzinfo=UTC))
    await age(app, lost_old, None, datetime(2026, 12, 3, tzinfo=UTC))
    await age(app, new_win, datetime(2027, 1, 2, tzinfo=UTC), None)
    numbers = (await ok(ada.get(f"/api/crm/{crm['id']}/numbers"))).json()
    assert numbers["months"] == [
        {"month": "2026-11", "won": 1, "lost": 0, "won_total": "100", "lost_total": "0"},
        {"month": "2026-12", "won": 0, "lost": 1, "won_total": "0", "lost_total": "50"},
        {"month": "2027-01", "won": 1, "lost": 0, "won_total": "25", "lost_total": "0"},
    ]
    assert numbers["share_won"] == pytest.approx(2 / 3)
    assert numbers["mean_days_to_win"] == pytest.approx(5.0)
    by_person = sorted((line["name"], line["won"], line["lost"]) for line in numbers["by_person"])
    assert by_person == [("No owner", 0, 1), ("Team member", 1, 0), ("Team member", 1, 0)]


async def test_a_team_without_decided_deals_has_no_share_or_mean(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    await deal(ada, crm, "Open", "New", "10", None)
    numbers = (await ok(ada.get(f"/api/crm/{crm['id']}/numbers"))).json()
    assert numbers == {"months": [], "share_won": None, "mean_days_to_win": None, "by_person": []}


async def test_the_numbers_are_read_by_viewers_only(join: Join, app: FastAPI) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    assert (await vic.get(f"/api/crm/{crm['id']}/numbers")).status_code == 200
    outsider = await join("oli")
    assert (await outsider.get(f"/api/crm/{crm['id']}/numbers")).status_code == 404
