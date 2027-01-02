"""The errors screens' calls with people signed in: the owner's projects, groups, events and
releases, and a 404 for everyone else, for an owner who has not confirmed the email, and while
errors are off."""

import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select, update

from app.config import Settings
from app.errors.tables_errors import ErrorEvent, ErrorGroup, ErrorRelease
from app.models import User

NOW = datetime(2026, 12, 30, 8, tzinfo=UTC)
OWNER = "ada@example.com"
Join = Callable[[str], Awaitable[AsyncClient]]


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.errors_enabled = True
    settings.errors_owner_email = OWNER
    settings.errors_public_url = "https://errors.example.com"
    return settings


async def confirm(app: FastAPI, name: str) -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(User).where(User.email == f"{name}@example.com").values(email_confirmed_at=NOW)
        )


@pytest.fixture
async def owner(app: FastAPI, join: Join) -> AsyncClient:
    client = await join("ada")
    await confirm(app, "ada")
    return client


async def seed_project(owner: AsyncClient, name: str = "Web app") -> str:
    made = await owner.post("/api/errors/projects", json={"name": name})
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def seed_group(
    app: FastAPI,
    project: str,
    title: str,
    *,
    status: str = "open",
    seen: datetime = NOW,
    release: str | None = None,
) -> UUID:
    group_id = uuid4()
    async with app.state.sessions.begin() as session:
        session.add(
            ErrorGroup(
                id=group_id,
                project_id=UUID(project),
                fingerprint=uuid4().hex,
                title=title,
                kind="exception",
                culprit="app/x.py in f",
                level="error",
                status=status,
                first_seen=seen,
                last_seen=seen,
                count=1,
                last_release=release,
            )
        )
    return group_id


async def seed_event(app: FastAPI, project: str, group_id: UUID) -> None:
    data = {"exception": {"type": "ValueError", "value": "bad", "frames": []}}
    async with app.state.sessions.begin() as session:
        session.add(
            ErrorEvent(
                id=uuid4(),
                project_id=UUID(project),
                group_id=group_id,
                event_id=uuid4().hex,
                occurred_at=NOW,
                received_at=NOW,
                level="error",
                release="1.2.0",
                environment="production",
                message="",
                data=data,
            )
        )


async def test_the_owner_sees_no_project_at_first(owner: AsyncClient) -> None:
    response = await owner.get("/api/errors/projects")
    assert response.status_code == 200
    assert response.json() == []


async def test_a_project_is_made_with_its_dsn(owner: AsyncClient) -> None:
    made = await owner.post("/api/errors/projects", json={"name": "  Web app  "})
    assert made.status_code == 201
    body = made.json()
    assert body["name"] == "Web app"
    assert body["revoked_at"] is None
    assert re.fullmatch(r"https://[0-9a-f]{32}@errors\.example\.com/[0-9]+", body["dsn"])
    listed = await owner.get("/api/errors/projects")
    assert [project["id"] for project in listed.json()] == [body["id"]]


async def test_no_public_address_means_no_dsn(app: FastAPI, owner: AsyncClient) -> None:
    app.state.settings.errors_public_url = None
    made = await owner.post("/api/errors/projects", json={"name": "Web app"})
    assert made.status_code == 201
    assert made.json()["dsn"] is None


@pytest.mark.parametrize("name", ["", "   ", "x" * 121])
async def test_a_bad_name_is_refused(owner: AsyncClient, name: str) -> None:
    response = await owner.post("/api/errors/projects", json={"name": name})
    assert response.status_code == 422
    assert (await owner.get("/api/errors/projects")).json() == []


async def test_revoking_keeps_the_first_time_and_unknown_is_404(owner: AsyncClient) -> None:
    project = await seed_project(owner)
    assert (await owner.post(f"/api/errors/projects/{project}/revoke")).status_code == 204
    first = (await owner.get("/api/errors/projects")).json()[0]["revoked_at"]
    assert first is not None
    assert (await owner.post(f"/api/errors/projects/{project}/revoke")).status_code == 204
    assert (await owner.get("/api/errors/projects")).json()[0]["revoked_at"] == first
    missing = await owner.post(f"/api/errors/projects/{uuid4()}/revoke")
    assert missing.status_code == 404
    assert missing.json() == {"detail": "No project has that number."}


async def test_groups_are_newest_first_and_can_be_filtered(
    app: FastAPI, owner: AsyncClient
) -> None:
    project = await seed_project(owner)
    await seed_group(app, project, "old one", seen=NOW - timedelta(days=1))
    await seed_group(app, project, "new one", seen=NOW)
    await seed_group(app, project, "done one", status="resolved", seen=NOW - timedelta(hours=1))
    listed = (await owner.get(f"/api/errors/projects/{project}/groups")).json()
    assert [group["title"] for group in listed["groups"]] == ["new one", "done one", "old one"]
    assert listed["next"] is None
    groups = f"/api/errors/projects/{project}/groups"
    resolved = await owner.get(groups, params={"status": "resolved"})
    assert [group["title"] for group in resolved.json()["groups"]] == ["done one"]
    bad = await owner.get(f"/api/errors/projects/{project}/groups", params={"status": "closed"})
    assert bad.status_code == 400
    assert bad.json() == {"detail": "The status must be open, resolved or ignored."}


async def test_the_search_matches_the_text_as_written(app: FastAPI, owner: AsyncClient) -> None:
    project = await seed_project(owner)
    await seed_group(app, project, "100% done")
    await seed_group(app, project, "1000 things")
    found = await owner.get(f"/api/errors/projects/{project}/groups", params={"q": "100%"})
    assert [group["title"] for group in found.json()["groups"]] == ["100% done"]
    too_long = await owner.get(f"/api/errors/projects/{project}/groups", params={"q": "x" * 201})
    assert too_long.status_code == 422


async def test_a_long_list_comes_in_pages(app: FastAPI, owner: AsyncClient) -> None:
    project = await seed_project(owner)
    for index in range(51):
        await seed_group(app, project, f"error {index}", seen=NOW - timedelta(minutes=index))
    first = (await owner.get(f"/api/errors/projects/{project}/groups")).json()
    assert len(first["groups"]) == 50
    assert first["next"] is not None
    groups = f"/api/errors/projects/{project}/groups"
    second = await owner.get(groups, params={"before": first["next"]})
    assert [group["title"] for group in second.json()["groups"]] == ["error 50"]
    assert second.json()["next"] is None


async def test_releases_are_listed_newest_first(app: FastAPI, owner: AsyncClient) -> None:
    project = await seed_project(owner)
    async with app.state.sessions.begin() as session:
        session.add_all(
            [
                ErrorRelease(
                    project_id=UUID(project), version="1.1.0", first_seen=NOW - timedelta(days=2)
                ),
                ErrorRelease(project_id=UUID(project), version="1.2.0", first_seen=NOW),
            ]
        )
    response = await owner.get(f"/api/errors/projects/{project}/releases")
    assert response.json() == ["1.2.0", "1.1.0"]


async def test_a_group_shows_its_recent_events(app: FastAPI, owner: AsyncClient) -> None:
    project = await seed_project(owner)
    group = await seed_group(app, project, "ValueError: bad", release="1.2.0")
    await seed_event(app, project, group)
    shown = (await owner.get(f"/api/errors/groups/{group}")).json()
    assert shown["group"]["title"] == "ValueError: bad"
    assert shown["group"]["last_release"] == "1.2.0"
    assert [event["message"] for event in shown["events"]] == [""]
    assert shown["events"][0]["data"]["exception"]["type"] == "ValueError"
    missing = await owner.get(f"/api/errors/groups/{uuid4()}")
    assert missing.status_code == 404
    assert missing.json() == {"detail": "No error group has that number."}


async def test_a_status_is_changed_and_a_wrong_one_is_refused(
    app: FastAPI, owner: AsyncClient
) -> None:
    project = await seed_project(owner)
    group = await seed_group(app, project, "ValueError: bad")
    changed = await owner.patch(f"/api/errors/groups/{group}", json={"status": "ignored"})
    assert changed.status_code == 200
    assert changed.json()["status"] == "ignored"
    path = f"/api/errors/groups/{group}"
    assert (await owner.patch(path, json={"status": "closed"})).status_code == 422
    gone = await owner.patch(f"/api/errors/groups/{uuid4()}", json={"status": "open"})
    assert gone.status_code == 404


async def test_a_group_is_deleted_with_its_events(app: FastAPI, owner: AsyncClient) -> None:
    project = await seed_project(owner)
    group = await seed_group(app, project, "ValueError: bad")
    await seed_event(app, project, group)
    assert (await owner.delete(f"/api/errors/groups/{group}")).status_code == 204
    assert (await owner.get(f"/api/errors/groups/{group}")).status_code == 404
    assert (await owner.delete(f"/api/errors/groups/{group}")).status_code == 404
    async with app.state.sessions() as session:
        events = await session.scalar(select(func.count()).select_from(ErrorEvent))
    assert events == 0


async def test_a_signed_in_person_who_is_not_the_owner_gets_404_everywhere(
    app: FastAPI, owner: AsyncClient, join: Join
) -> None:
    project = await seed_project(owner)
    group = await seed_group(app, project, "ValueError: bad")
    mia = await join("mia")
    await confirm(app, "mia")
    calls = [
        ("GET", "/api/errors/projects", None),
        ("POST", "/api/errors/projects", {"name": "Shop"}),
        ("POST", f"/api/errors/projects/{project}/revoke", None),
        ("GET", f"/api/errors/projects/{project}/groups", None),
        ("GET", f"/api/errors/projects/{project}/releases", None),
        ("GET", f"/api/errors/groups/{group}", None),
        ("PATCH", f"/api/errors/groups/{group}", {"status": "ignored"}),
        ("DELETE", f"/api/errors/groups/{group}", None),
    ]
    for method, path, body in calls:
        response = await mia.request(method, path, json=body)
        assert response.status_code == 404, path
    kept = (await owner.get(f"/api/errors/groups/{group}")).json()["group"]
    listed = (await owner.get("/api/errors/projects")).json()
    assert kept["status"] == "open"
    assert listed[0]["revoked_at"] is None


async def test_an_owner_who_has_not_confirmed_the_email_gets_404(join: Join) -> None:
    ada = await join("ada")
    assert (await ada.get("/api/errors/projects")).status_code == 404


async def test_the_owner_gets_404_while_errors_are_off(app: FastAPI, owner: AsyncClient) -> None:
    app.state.settings.errors_enabled = False
    assert (await owner.get("/api/errors/projects")).status_code == 404


async def test_the_owner_email_matches_whatever_its_case(app: FastAPI, join: Join) -> None:
    app.state.settings.errors_owner_email = "ADA@Example.com"
    ada = await join("ada")
    await confirm(app, "ada")
    assert (await ada.get("/api/errors/projects")).status_code == 200
