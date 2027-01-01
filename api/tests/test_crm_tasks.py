"""CRM tasks: who makes and changes them, what "today" lists, and what a task may be about."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from test_crm_books import crm_with_roles, make_crm
from test_crm_timeline import add_row
from test_teams import Join, add, user_id

from app.config import Settings


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.crm_enabled = True
    return settings


def day(offset: int) -> str:
    return (datetime.now(UTC).date() + timedelta(days=offset)).isoformat()


async def task(
    client: AsyncClient, crm: str, text: str, offset: int, **extra: str | None
) -> dict[str, Any]:
    body: dict[str, Any] = {"text": text, "day": day(offset), **extra}
    response = await client.post(f"/api/crm/{crm}/tasks", json=body)
    assert response.status_code == 201, response.text
    return dict(response.json())


async def today(client: AsyncClient, crm: str, everyone: bool = False) -> dict[str, Any]:
    response = await client.get(f"/api/crm/{crm}/tasks", params={"everyone": everyone})
    assert response.status_code == 200, response.text
    return dict(response.json())


def ids(items: list[dict[str, Any]]) -> list[str]:
    return [item["id"] for item in items]


async def test_a_task_is_mine_by_default_and_listed_today(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    made = await task(ada, crm["id"], "Call Ana", 0)
    assert made["done"] is False
    assert made["row"] is None
    assert made["person"]["name"] == "Team member"
    listed = await today(ada, crm["id"])
    assert ids(listed["today"]) == [made["id"]]
    assert listed["late"] == [] and listed["next"] == []


async def test_today_lists_the_late_today_and_the_next_seven_days(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    late = await task(ada, crm["id"], "Late", -1)
    now = await task(ada, crm["id"], "Now", 0)
    soon = await task(ada, crm["id"], "Soon", 1)
    edge = await task(ada, crm["id"], "Edge", 7)
    await task(ada, crm["id"], "Far", 8)
    finished = await task(ada, crm["id"], "Done", 0)
    await ada.post(f"/api/crm-tasks/{finished['id']}", json={"done": True})
    listed = await today(ada, crm["id"])
    assert ids(listed["late"]) == [late["id"]]
    assert ids(listed["today"]) == [now["id"]]
    assert ids(listed["next"]) == [soon["id"], edge["id"]]


async def test_everybodys_tasks_are_listed_when_asked(join: Join, app: FastAPI) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    mia = await join("mia")
    await add(app, team, "mia", "member")
    mine = await task(ada, crm["id"], "Mine", 0)
    hers = await task(mia, crm["id"], "Hers", 0)
    everyones = await task(ada, crm["id"], "Everyone", 0, person=None)
    assert everyones["person"] is None
    assert ids((await today(ada, crm["id"]))["today"]) == [mine["id"]]
    assert ids((await today(mia, crm["id"]))["today"]) == [hers["id"]]
    everybody = await today(ada, crm["id"], everyone=True)
    assert set(ids(everybody["today"])) == {mine["id"], hers["id"], everyones["id"]}


async def test_a_task_is_about_a_row_of_the_crm_or_none(join: Join, app: FastAPI) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    ana = await add_row(app, ada, crm["roles"]["people"], "Name", "Ana")
    made = await task(ada, crm["id"], "Call", 0, row=ana)
    assert made["row"] == {"id": ana, "name": "Ana"}
    other = await make_crm(ada, team, "EUR")
    other_row = await add_row(app, ada, other["roles"]["people"], "Name", "Cy")
    refused = await ada.post(
        f"/api/crm/{crm['id']}/tasks", json={"text": "x", "day": day(0), "row": other_row}
    )
    assert refused.status_code == 422
    missing = await ada.post(
        f"/api/crm/{crm['id']}/tasks", json={"text": "x", "day": day(0), "row": str(uuid4())}
    )
    assert missing.status_code == 422


async def test_a_task_goes_to_someone_in_the_team(join: Join, app: FastAPI) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    await join("oli")
    outsider = await ada.post(
        f"/api/crm/{crm['id']}/tasks", json={"text": "x", "day": day(0), "person": str(uuid4())}
    )
    assert outsider.status_code == 422
    not_member = await ada.post(
        f"/api/crm/{crm['id']}/tasks",
        json={"text": "x", "day": day(0), "person": str(await user_id(app, "oli"))},
    )
    assert not_member.status_code == 422
    assert not_member.json() == {"detail": "Pick someone in the team."}


async def test_a_task_is_changed_moved_cleared_and_deleted(join: Join, app: FastAPI) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    mia = await join("mia")
    await add(app, team, "mia", "member")
    ana = await add_row(app, ada, crm["roles"]["people"], "Name", "Ana")
    made = await task(ada, crm["id"], "Call", 0)
    changed = await ada.post(
        f"/api/crm-tasks/{made['id']}",
        json={"text": "Email", "day": day(2), "row": ana, "person": str(await user_id(app, "mia"))},
    )
    assert changed.status_code == 204
    listed = await today(mia, crm["id"])
    assert listed["next"][0]["text"] == "Email"
    assert listed["next"][0]["row"] == {"id": ana, "name": "Ana"}
    cleared = await ada.post(f"/api/crm-tasks/{made['id']}", json={"row": None, "person": None})
    assert cleared.status_code == 204
    everyone = await today(ada, crm["id"], everyone=True)
    assert everyone["next"][0]["row"] is None and everyone["next"][0]["person"] is None
    assert (await ada.post(f"/api/crm-tasks/{made['id']}", json={"done": True})).status_code == 204
    assert (await today(ada, crm["id"], everyone=True))["next"] == []
    assert (await ada.delete(f"/api/crm-tasks/{made['id']}")).status_code == 204
    assert (await ada.delete(f"/api/crm-tasks/{made['id']}")).status_code == 404


async def test_a_change_to_a_task_is_checked(join: Join, app: FastAPI) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    made = await task(ada, crm["id"], "Call", 0)
    await join("oli")
    wrong_person = await ada.post(
        f"/api/crm-tasks/{made['id']}", json={"person": str(await user_id(app, "oli"))}
    )
    assert wrong_person.status_code == 422
    other = await make_crm(ada, team, "EUR")
    other_row = await add_row(app, ada, other["roles"]["people"], "Name", "Cy")
    wrong_row = await ada.post(f"/api/crm-tasks/{made['id']}", json={"row": other_row})
    assert wrong_row.status_code == 422
    blank = await ada.post(f"/api/crm-tasks/{made['id']}", json={"text": "   "})
    assert blank.status_code == 422


async def test_every_role_on_the_task_routes(join: Join, app: FastAPI) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    made = await task(ada, crm["id"], "Call", 0)
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    oli = await join("oli")
    assert (await vic.get(f"/api/crm/{crm['id']}/tasks")).status_code == 200
    assert (
        await vic.post(f"/api/crm/{crm['id']}/tasks", json={"text": "x", "day": day(0)})
    ).status_code == 403
    assert (await vic.post(f"/api/crm-tasks/{made['id']}", json={"done": True})).status_code == 403
    assert (await vic.delete(f"/api/crm-tasks/{made['id']}")).status_code == 403
    assert (await oli.get(f"/api/crm/{crm['id']}/tasks")).status_code == 404
    assert (await oli.post(f"/api/crm-tasks/{made['id']}", json={"done": True})).status_code == 404
    assert (await oli.delete(f"/api/crm-tasks/{made['id']}")).status_code == 404
    unknown = await ada.post(f"/api/crm-tasks/{uuid4()}", json={"done": True})
    assert unknown.status_code == 404
    assert (await ada.get(f"/api/crm/{uuid4()}/tasks")).status_code == 404


async def test_a_task_day_must_be_a_day(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    response = await ada.post(f"/api/crm/{crm['id']}/tasks", json={"text": "x", "day": "soon"})
    assert response.status_code == 422
