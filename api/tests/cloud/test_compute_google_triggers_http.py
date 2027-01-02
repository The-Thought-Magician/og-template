"""Cloud Build triggers through `google_functions.answer` with the database: the create, read, list,
change, delete and run calls, the pages of the list, the visibility of a key's own triggers, and the
refusals of the sources a trigger is not built with. Only the Google sign-in is stubbed, and the
runner's hand-off is a fake that records each build."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from starlette.responses import Response

from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused, Request
from app.cloud.compute import google_functions, google_functions_handoff
from app.cloud.compute.tables_google_functions import GoogleBuild
from app.config import Settings

PROJECT = "/v1/projects/p1"
TRIGGERS = f"{PROJECT}/triggers"
STEP = {"name": "ubuntu", "args": ["echo", "hi"]}


class FakeRunner:
    def __init__(self) -> None:
        self.started: list[str] = []

    def start(self, build_id: str) -> None:
        self.started.append(build_id)


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeRunner]:
    fake = FakeRunner()
    google_functions_handoff.set_runner(fake)
    monkeypatch.setenv("GOOGLE_FUNCTIONS_ENABLED", "true")
    yield fake
    google_functions_handoff.set_runner(None)


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    async def caller(call: Call, api: str = "cloudbuild") -> Caller:
        return Caller(key_id="test", queue_prefix="", group_prefix=None, function_prefix="fn-")

    monkeypatch.setattr(auth, "google_caller", caller)


async def send(
    cloud: FastAPI,
    settings: Settings,
    method: str,
    path: str,
    payload: Any = None,
    query: str = "",
) -> dict[str, Any]:
    raw = b"" if payload is None else json.dumps(payload).encode()
    request = Request(
        method=method, raw_path=path, query=query, headers={}, body=raw, request_id="req-1"
    )
    async with cloud.state.sessions.begin() as session:
        call = Call(request, session, settings, datetime.now(UTC), cloud.state.sessions, None)
        reply = await google_functions.answer(call)
    assert isinstance(reply, Response)
    return json.loads(bytes(reply.body))


def trigger(name: str = "fn-a", **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"name": name, "build": {"steps": [STEP]}}
    body.update(extra)
    return body


async def make(cloud: FastAPI, settings: Settings, name: str = "fn-a") -> dict[str, Any]:
    return await send(cloud, settings, "POST", TRIGGERS, trigger(name))


async def test_a_trigger_is_made_read_changed_and_deleted(
    cloud: FastAPI, cloud_settings: Settings, key: None, runner: FakeRunner
) -> None:
    made = await make(cloud, cloud_settings, name="fn-a")
    trigger_id = made["id"]
    assert made["resourceName"] == f"projects/p1/triggers/{trigger_id}"
    assert made["disabled"] is False
    got = await send(cloud, cloud_settings, "GET", f"{TRIGGERS}/{trigger_id}")
    assert got["name"] == "fn-a"
    changed = await send(
        cloud,
        cloud_settings,
        "PATCH",
        f"{TRIGGERS}/{trigger_id}",
        {"description": "new", "name": "fn-a"},
        query="updateMask=description",
    )
    assert changed["description"] == "new"
    assert await send(cloud, cloud_settings, "DELETE", f"{TRIGGERS}/{trigger_id}") == {}
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", f"{TRIGGERS}/{trigger_id}")
    assert refused.value.status == 404


async def test_a_trigger_the_key_may_not_use_is_refused_by_its_name(
    cloud: FastAPI, cloud_settings: Settings, key: None
) -> None:
    with pytest.raises(Refused) as refused:
        await make(cloud, cloud_settings, name="other")
    assert refused.value.status == 403


async def test_a_trigger_is_hidden_from_a_key_without_its_prefix(
    cloud: FastAPI, cloud_settings: Settings, key: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = await make(cloud, cloud_settings)
    trigger_id = made["id"]

    async def other(call: Call, api: str = "cloudbuild") -> Caller:
        return Caller(key_id="other", queue_prefix="", group_prefix=None, function_prefix="zz-")

    monkeypatch.setattr(auth, "google_caller", other)
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", f"{TRIGGERS}/{trigger_id}")
    assert refused.value.status == 404
    listed = await send(cloud, cloud_settings, "GET", TRIGGERS)
    assert listed == {"triggers": []}


async def test_the_list_pages_by_a_size_and_an_offset(
    cloud: FastAPI, cloud_settings: Settings, key: None
) -> None:
    await make(cloud, cloud_settings, name="fn-a")
    await make(cloud, cloud_settings, name="fn-b")
    first = await send(cloud, cloud_settings, "GET", TRIGGERS, query="pageSize=1")
    assert len(first["triggers"]) == 1
    assert first["nextPageToken"] == "1"
    second = await send(cloud, cloud_settings, "GET", TRIGGERS, query="pageSize=1&pageToken=1")
    assert [item["name"] for item in second["triggers"]] == ["fn-b"]
    assert "nextPageToken" not in second
    for query in ("pageSize=0", "pageSize=x", "pageToken=9", "pageToken=x"):
        with pytest.raises(Refused) as refused:
            await send(cloud, cloud_settings, "GET", TRIGGERS, query=query)
        assert refused.value.status == 400


async def test_a_patch_without_a_mask_replaces_the_trigger(
    cloud: FastAPI, cloud_settings: Settings, key: None
) -> None:
    trigger_id = (await make(cloud, cloud_settings))["id"]
    replaced = await send(
        cloud, cloud_settings, "PATCH", f"{TRIGGERS}/{trigger_id}", trigger("fn-c", disabled=True)
    )
    assert replaced["name"] == "fn-c"
    assert replaced["disabled"] is True
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PATCH", f"{TRIGGERS}/{trigger_id}", [1])
    assert refused.value.status == 400
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "PATCH",
            f"{TRIGGERS}/{trigger_id}",
            {},
            query="updateMask=filter",
        )
    assert refused.value.status == 400


async def test_a_masked_patch_drops_a_field_the_body_does_not_give(
    cloud: FastAPI, cloud_settings: Settings, key: None
) -> None:
    trigger_id = (await make(cloud, cloud_settings, name="fn-a"))["id"]
    await send(
        cloud,
        cloud_settings,
        "PATCH",
        f"{TRIGGERS}/{trigger_id}",
        {"description": "x"},
        query="updateMask=description",
    )
    await send(
        cloud,
        cloud_settings,
        "PATCH",
        f"{TRIGGERS}/{trigger_id}",
        {"tags": ["t"]},
        query="updateMask=tags",
    )
    kept = await send(cloud, cloud_settings, "GET", f"{TRIGGERS}/{trigger_id}")
    assert kept["tags"] == ["t"]
    await send(
        cloud, cloud_settings, "PATCH", f"{TRIGGERS}/{trigger_id}", {}, query="updateMask=tags"
    )
    dropped = await send(cloud, cloud_settings, "GET", f"{TRIGGERS}/{trigger_id}")
    assert "tags" not in dropped


async def test_a_trigger_runs_its_build_with_the_substitutions_given(
    cloud: FastAPI, cloud_settings: Settings, key: None, runner: FakeRunner
) -> None:
    trigger_id = (
        await send(cloud, cloud_settings, "POST", TRIGGERS, trigger(substitutions={"_A": "1"}))
    )["id"]
    operation = await send(
        cloud,
        cloud_settings,
        "POST",
        f"{TRIGGERS}/{trigger_id}:run",
        {"substitutions": {"_B": "2"}},
    )
    assert operation["done"] is False
    assert len(runner.started) == 1
    build_op = operation["name"].rsplit("/", 1)[1]
    cancelled = await send(
        cloud,
        cloud_settings,
        "POST",
        f"/v1/projects/p1/locations/global/operations/{build_op}:cancel",
    )
    assert cancelled == {}
    async with cloud.state.sessions.begin() as session:
        build = (await session.scalars(select(GoogleBuild))).first()
        assert build is not None
        await session.delete(build)
    with pytest.raises(Refused) as refused:
        await send(
            cloud, cloud_settings, "GET", f"/v1/projects/p1/locations/global/operations/{build_op}"
        )
    assert refused.value.status == 404


async def test_a_run_is_refused_when_builds_are_off_or_the_trigger_uses_a_commit(
    cloud: FastAPI,
    cloud_settings: Settings,
    key: None,
    runner: FakeRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trigger_id = (await make(cloud, cloud_settings))["id"]
    with pytest.raises(Refused) as refused:
        await send(
            cloud, cloud_settings, "POST", f"{TRIGGERS}/{trigger_id}:run", {"branchName": "main"}
        )
    assert refused.value.code == "UNIMPLEMENTED"
    with pytest.raises(Refused) as refused:
        await send(
            cloud, cloud_settings, "POST", f"{TRIGGERS}/{trigger_id}:run", {"substitutions": "x"}
        )
    assert refused.value.status == 400
    monkeypatch.setenv("GOOGLE_FUNCTIONS_ENABLED", "false")
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{TRIGGERS}/{trigger_id}:run", {})
    assert refused.value.status == 400


async def test_an_unknown_trigger_call_and_an_unbuilt_webhook_are_refused(
    cloud: FastAPI, cloud_settings: Settings, key: None
) -> None:
    trigger_id = (await make(cloud, cloud_settings))["id"]
    for method, path in (
        ("PUT", f"{TRIGGERS}/{trigger_id}"),
        ("GET", f"{TRIGGERS}/{trigger_id}/extra"),
        ("GET", f"{TRIGGERS}/{trigger_id}:run"),
        ("PUT", TRIGGERS),
        ("POST", f"{TRIGGERS}/{trigger_id}:webhook"),
    ):
        with pytest.raises(Refused) as refused:
            await send(cloud, cloud_settings, method, path, {} if method == "POST" else None)
        assert refused.value.status in (404, 501)


async def test_a_trigger_with_a_source_or_an_event_is_refused_with_a_sentence(
    cloud: FastAPI, cloud_settings: Settings, key: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", TRIGGERS, trigger(github={"owner": "x"}))
    assert refused.value.code == "UNIMPLEMENTED"
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "POST",
            TRIGGERS,
            {"name": "fn-a", "build": {"steps": [STEP], "source": {}}},
        )
    assert refused.value.code == "UNIMPLEMENTED"
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", TRIGGERS, trigger(disabled="yes"))
    assert refused.value.status == 400


async def test_a_trigger_in_another_location_is_not_found(
    cloud: FastAPI, cloud_settings: Settings, key: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            cloud, cloud_settings, "POST", "/v1/projects/p1/locations/elsewhere/triggers", trigger()
        )
    assert refused.value.status == 404


async def test_a_trigger_needs_steps_and_at_most_the_most_steps_allowed(
    cloud: FastAPI, cloud_settings: Settings, key: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            cloud, cloud_settings, "POST", TRIGGERS, {"name": "fn-a", "build": {"steps": []}}
        )
    assert refused.value.status == 400
    too_many = {"name": "fn-a", "build": {"steps": [STEP] * 101}}
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", TRIGGERS, too_many)
    assert refused.value.status == 400


async def test_a_run_without_substitutions_queues_the_build_as_it_is(
    cloud: FastAPI, cloud_settings: Settings, key: None, runner: FakeRunner
) -> None:
    trigger_id = (await make(cloud, cloud_settings))["id"]
    operation = await send(cloud, cloud_settings, "POST", f"{TRIGGERS}/{trigger_id}:run", {})
    assert operation["done"] is False
    assert len(runner.started) == 1
