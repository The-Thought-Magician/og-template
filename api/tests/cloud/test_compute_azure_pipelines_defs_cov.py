"""The definition calls of Azure Pipelines through the server's door: create, read, list, update and
delete, with the name and count limits, the keys that may and may not use each name, and the
secret variables that are never sent back. No container starts."""

from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.cloud.compute import azure_pipelines_run as run_mod
from app.cloud.compute.tables_azure_pipelines import AzurePipelineBuild, AzurePipelineDefinition
from app.config import Settings
from tests.cloud.azure_pipelines_support import (
    BUILD_API,
    STEP,
    Door,
    Recorder,
    seed_build,
    seed_definition,
)

DEFS = f"{BUILD_API}/definitions"


@pytest.fixture
async def door(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Door]:
    monkeypatch.setenv("AZURE_PIPELINES_ENABLED", "true")
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    recorder = Recorder()
    run_mod.use_runner(cast(run_mod.AzureRunner, recorder))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(cloud), base_url="http://test"
        ) as http:
            yield Door(cloud, cloud_settings, http, recorder)
    finally:
        run_mod.use_runner(None)


def definition(name: str = "ci", **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "process": {
            "type": 1,
            "phases": [{"name": "Agent job", "target": {"type": 1}, "steps": [STEP]}],
        },
    }
    body.update(extra)
    return body


def refused(response: httpx.Response) -> tuple[int, str, str]:
    body = response.json()
    return response.status_code, body["typeKey"], body["message"]


async def count_builds(cloud: FastAPI) -> int:
    async with cloud.state.sessions.begin() as session:
        return int(
            (
                await session.execute(select(func.count()).select_from(AzurePipelineBuild))
            ).scalar_one()
        )


async def test_create_keeps_the_definition_in_its_normal_form_at_revision_one(door: Door) -> None:
    response = await door.send("POST", DEFS, await door.key(""), body=definition("ci"))
    assert response.status_code == 200
    out = response.json()
    assert out["name"] == "ci" and out["revision"] == 1 and out["type"] == "build"
    assert out["path"] == "\\" and out["queueStatus"] == "enabled"
    assert out["url"].endswith(f"/_apis/build/definitions/{out['id']}")
    step = out["process"]["phases"][0]["steps"][0]
    assert step["inputs"] == {"script": "echo hi", "workingDirectory": ""}
    assert step["condition"] == "succeeded()" and step["enabled"] is True


async def test_create_needs_a_definition_that_is_an_object(door: Door) -> None:
    response = await door.send("POST", DEFS, await door.key(""), raw=b"[]")
    assert refused(response) == (400, "ValidationException", "The definition is a JSON object.")


async def test_create_of_a_name_the_key_may_not_use_is_refused(door: Door) -> None:
    response = await door.send("POST", DEFS, await door.key("app-"), body=definition("other"))
    assert refused(response) == (
        403,
        "UnauthorizedRequestException",
        "This key may not use a definition with that name.",
    )


async def test_create_with_a_name_already_in_the_project_is_a_conflict(door: Door) -> None:
    key = await door.key("")
    await seed_definition(door.cloud, "ci")
    response = await door.send("POST", DEFS, key, body=definition("ci"))
    assert refused(response) == (
        409,
        "ValidationException",
        "A definition with that name already exists in this project.",
    )


async def test_create_stops_at_the_definitions_this_machine_keeps(
    door: Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_PIPELINES_MAX_DEFINITIONS", "1")
    await seed_definition(door.cloud, "first")
    response = await door.send("POST", DEFS, await door.key(""), body=definition("second"))
    assert refused(response) == (
        400,
        "ValidationException",
        "This project has as many definitions as this machine keeps: delete one first.",
    )


async def test_a_secret_variable_is_kept_but_never_sent_back(door: Door) -> None:
    key = await door.key("")
    body = definition("ci", variables={"token": {"value": "s3", "isSecret": True}, "plain": "p"})
    created = (await door.send("POST", DEFS, key, body=body)).json()
    assert created["variables"]["token"] == {"value": None, "isSecret": True}
    assert created["variables"]["plain"] == {"value": "p", "isSecret": False}
    got = (await door.send("GET", f"{DEFS}/{created['id']}", key)).json()
    assert got["variables"]["token"]["value"] is None


async def test_get_reads_a_definition_the_key_may_use(door: Door) -> None:
    key = await door.key("")
    mine = await seed_definition(door.cloud, "ci")
    out = (await door.send("GET", f"{DEFS}/{mine}", key)).json()
    assert out["id"] == mine and out["name"] == "ci"


async def test_get_of_a_name_the_key_may_not_use_is_not_found(door: Door) -> None:
    other = await seed_definition(door.cloud, "other")
    response = await door.send("GET", f"{DEFS}/{other}", await door.key("app-"))
    assert refused(response) == (404, "NotFoundException", "The definition was not found.")


async def test_a_definition_id_that_is_not_a_whole_number_is_refused(door: Door) -> None:
    key = await door.key("")
    for method in ("GET", "PUT", "DELETE"):
        response = await door.send(method, f"{DEFS}/abc", key, body=definition())
        assert refused(response) == (
            400,
            "ValidationException",
            "The definition is a whole number.",
        ), method


async def test_the_list_holds_the_definitions_in_id_order_and_counts_them(door: Door) -> None:
    ids = [
        await seed_definition(door.cloud, "app-a"),
        await seed_definition(door.cloud, "app-b"),
        await seed_definition(door.cloud, "other"),
    ]
    out = (await door.send("GET", DEFS, await door.key(""))).json()
    assert out["count"] == 3
    assert [item["id"] for item in out["value"]] == ids
    assert out["value"][0]["url"].endswith(f"/definitions/{ids[0]}")


async def test_the_list_pages_by_top_and_filters_by_ids_and_name(door: Door) -> None:
    key = await door.key("")
    ids = [await seed_definition(door.cloud, name) for name in ("app-a", "app-b", "other")]
    page = (await door.send("GET", f"{DEFS}?$top=1", key)).json()
    assert [item["id"] for item in page["value"]] == [ids[0]]
    assert (await door.send("GET", f"{DEFS}?top=0", key)).json()["count"] == 1
    picked = (await door.send("GET", f"{DEFS}?definitionIds={ids[1]},{ids[2]}", key)).json()
    assert [item["id"] for item in picked["value"]] == [ids[1], ids[2]]
    named = (await door.send("GET", f"{DEFS}?name=app-b", key)).json()
    assert [item["id"] for item in named["value"]] == [ids[1]]


async def test_the_list_refuses_a_page_size_or_id_list_that_is_not_numbers(door: Door) -> None:
    key = await door.key("")
    page = await door.send("GET", f"{DEFS}?$top=many", key)
    assert refused(page)[2] == "$top is a whole number."
    ids = await door.send("GET", f"{DEFS}?definitionIds=1,x", key)
    assert refused(ids)[2] == "definitionIds is a list of whole numbers."


async def test_the_list_of_a_key_holds_only_the_names_it_may_use(door: Door) -> None:
    mine = await seed_definition(door.cloud, "app-a")
    await seed_definition(door.cloud, "other")
    out = (await door.send("GET", DEFS, await door.key("app-"))).json()
    assert [item["id"] for item in out["value"]] == [mine]


async def test_a_key_with_no_prefix_lists_no_definition(door: Door) -> None:
    await seed_definition(door.cloud, "app-a")
    out = (await door.send("GET", DEFS, await door.key(None))).json()
    assert out == {"count": 0, "value": []}


async def test_update_with_the_same_name_counts_a_new_revision(door: Door) -> None:
    key = await door.key("")
    mine = await seed_definition(door.cloud, "ci")
    response = await door.send("PUT", f"{DEFS}/{mine}", key, body=definition("ci"))
    assert response.status_code == 200
    out = response.json()
    assert out["name"] == "ci" and out["revision"] == 2


async def test_update_renames_to_a_free_name(door: Door) -> None:
    key = await door.key("")
    mine = await seed_definition(door.cloud, "ci")
    out = (await door.send("PUT", f"{DEFS}/{mine}", key, body=definition("release"))).json()
    assert out["name"] == "release" and out["revision"] == 2


async def test_rename_to_a_name_already_in_the_project_is_a_conflict(door: Door) -> None:
    key = await door.key("")
    mine = await seed_definition(door.cloud, "ci")
    await seed_definition(door.cloud, "other")
    response = await door.send("PUT", f"{DEFS}/{mine}", key, body=definition("other"))
    assert refused(response)[0] == 409


async def test_rename_to_a_name_the_key_may_not_use_is_refused(door: Door) -> None:
    key = await door.key("app-")
    mine = await seed_definition(door.cloud, "app-ci")
    response = await door.send("PUT", f"{DEFS}/{mine}", key, body=definition("other"))
    assert refused(response) == (
        403,
        "UnauthorizedRequestException",
        "This key may not use a definition with that name.",
    )


async def test_update_of_a_definition_the_key_may_not_use_is_not_found(door: Door) -> None:
    other = await seed_definition(door.cloud, "other")
    response = await door.send("PUT", f"{DEFS}/{other}", await door.key("app-"), body=definition())
    assert refused(response)[0] == 404


async def test_update_needs_a_definition_that_is_an_object(door: Door) -> None:
    key = await door.key("")
    mine = await seed_definition(door.cloud, "ci")
    response = await door.send("PUT", f"{DEFS}/{mine}", key, raw=b"[]")
    assert refused(response) == (400, "ValidationException", "The definition is a JSON object.")


async def test_delete_removes_a_definition_with_its_finished_builds(door: Door) -> None:
    key = await door.key("")
    mine = await seed_definition(door.cloud, "ci")
    await seed_build(door.cloud, mine)
    response = await door.send("DELETE", f"{DEFS}/{mine}", key)
    assert response.status_code == 204
    assert refused(await door.send("GET", f"{DEFS}/{mine}", key))[0] == 404
    assert await count_builds(door.cloud) == 0


async def test_delete_is_refused_while_a_build_of_the_definition_runs(door: Door) -> None:
    key = await door.key("")
    mine = await seed_definition(door.cloud, "ci")
    await seed_build(door.cloud, mine, status="inProgress", result=None)
    response = await door.send("DELETE", f"{DEFS}/{mine}", key)
    assert refused(response) == (
        400,
        "ValidationException",
        "A definition with builds still running cannot be deleted: wait for them to end.",
    )
    assert await count_builds(door.cloud) == 1


async def test_a_definition_route_this_machine_does_not_serve_is_refused(door: Door) -> None:
    key = await door.key("")
    mine = await seed_definition(door.cloud, "ci")
    routes = [
        ("PATCH", f"{DEFS}/{mine}"),
        ("POST", f"{DEFS}/{mine}"),
        ("GET", f"{DEFS}/{mine}/extra"),
    ]
    for method, path in routes:
        response = await door.send(method, path, key, body=definition())
        assert refused(response) == (
            400,
            "NotSupportedException",
            "This Azure DevOps call is not served on this machine.",
        ), (method, path)


async def test_the_definition_rows_are_not_touched_by_a_refused_create(door: Door) -> None:
    await door.send("POST", DEFS, await door.key("app-"), body=definition("other"))
    async with door.cloud.state.sessions.begin() as session:
        rows = (await session.execute(select(AzurePipelineDefinition))).scalars().all()
        assert rows == []
