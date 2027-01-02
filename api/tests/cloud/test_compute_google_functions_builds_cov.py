"""Cloud Build through the door: the switches and the key that may make a build, the running limit,
the list and its pages, a build read by its ID, a cancel that waits for the runner, a retry, an
approval that is refused, and a final status that must be final.

The build runner is the queued one of the calls tests, so a build stays QUEUED until a test moves
it.
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.compute import google_functions_builds as builds
from app.cloud.compute.tables_google_functions import GoogleBuild, GoogleFunction
from app.config import Settings
from tests.cloud.test_compute_google_calls import as_key, function_body, on, send, upload


def build_body(token: str) -> bytes:
    body = {
        "source": {"storageSource": {"object": token}},
        "steps": [{"name": "alpine:3.20", "args": ["echo"]}],
    }
    return json.dumps(body).encode()


async def make_build(cloud: FastAPI, settings: Settings) -> str:
    """Makes one build with a fresh upload and returns its ID."""
    token = await upload(cloud, settings, settings.cloud_region)
    op = await send(
        cloud,
        settings,
        "POST",
        f"/v1/projects/p/locations/{settings.cloud_region}/builds",
        body=build_body(token),
    )
    return str(op["metadata"]["build"]["id"])


def base_of(settings: Settings) -> str:
    return f"/v1/projects/p/locations/{settings.cloud_region}"


async def test_a_build_is_refused_while_the_functions_switch_is_off(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    as_key(monkeypatch, "fn-")
    monkeypatch.delenv("GOOGLE_FUNCTIONS_ENABLED", raising=False)
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{base_of(cloud_settings)}/builds", body=b"{}")
    assert refused.value.code == "FAILED_PRECONDITION"
    assert "Builds are off on this server" in refused.value.message


async def test_a_key_without_a_function_prefix_cannot_make_a_build(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, None)
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{base_of(cloud_settings)}/builds", body=b"{}")
    assert refused.value.status == 403
    assert refused.value.code == "PERMISSION_DENIED"


async def test_a_build_past_the_running_limit_is_refused_as_exhausted(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    monkeypatch.setenv("GOOGLE_FUNCTIONS_MAX_RUNNING_BUILDS", "1")
    await make_build(cloud, cloud_settings)
    token = await upload(cloud, cloud_settings, cloud_settings.cloud_region)
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{base_of(cloud_settings)}/builds",
            body=build_body(token),
        )
    assert refused.value.status == 429
    assert refused.value.code == "RESOURCE_EXHAUSTED"


async def test_a_build_is_read_by_its_id_and_a_missing_one_is_not_found(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    build_id = await make_build(cloud, cloud_settings)
    got = await send(cloud, cloud_settings, "GET", f"{base_of(cloud_settings)}/builds/{build_id}")
    assert got["id"] == build_id
    assert got["status"] == "QUEUED"
    with pytest.raises(Refused) as missing:
        await send(
            cloud,
            cloud_settings,
            "GET",
            f"{base_of(cloud_settings)}/builds/{uuid.uuid4()}",
        )
    assert missing.value.status == 404
    assert "Build not found" in missing.value.message


async def test_the_build_list_pages_by_a_token_of_create_time(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    first = await make_build(cloud, cloud_settings)
    second = await make_build(cloud, cloud_settings)
    page_one = await send(
        cloud, cloud_settings, "GET", f"{base_of(cloud_settings)}/builds", "pageSize=1"
    )
    assert len(page_one["builds"]) == 1
    token = page_one["nextPageToken"]
    page_two = await send(
        cloud,
        cloud_settings,
        "GET",
        f"{base_of(cloud_settings)}/builds",
        f"pageSize=1&pageToken={token}",
    )
    assert "nextPageToken" not in page_two
    seen = {b["id"] for b in page_one["builds"] + page_two["builds"]}
    assert seen == {first, second}


async def test_the_build_list_refuses_a_filter_and_a_token_that_is_not_one(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    with pytest.raises(Refused) as filtered:
        await send(cloud, cloud_settings, "GET", f"{base_of(cloud_settings)}/builds", "filter=x")
    assert filtered.value.status == 501
    with pytest.raises(Refused) as bad:
        await send(
            cloud,
            cloud_settings,
            "GET",
            f"{base_of(cloud_settings)}/builds",
            "pageToken=not-a-token",
        )
    assert bad.value.status == 400
    assert "pageToken must be a time" in bad.value.message


async def test_a_cancel_of_a_running_build_marks_it_and_keeps_its_status(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    build_id = await make_build(cloud, cloud_settings)
    async with cloud.state.sessions.begin() as session:
        row = await session.scalar(select(GoogleBuild).where(GoogleBuild.build_id == build_id))
        assert row is not None
        row.status = "WORKING"
    cancelled = await send(
        cloud, cloud_settings, "POST", f"{base_of(cloud_settings)}/builds/{build_id}:cancel"
    )
    assert cancelled["status"] == "WORKING"
    async with cloud.state.sessions.begin() as session:
        after = await session.scalar(select(GoogleBuild).where(GoogleBuild.build_id == build_id))
        assert after is not None
        assert after.cancel_requested is True


async def test_a_cancel_of_a_build_that_has_ended_changes_nothing(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    build_id = await make_build(cloud, cloud_settings)
    base = f"{base_of(cloud_settings)}/builds/{build_id}"
    first = await send(cloud, cloud_settings, "POST", f"{base}:cancel")
    again = await send(cloud, cloud_settings, "POST", f"{base}:cancel")
    assert first["status"] == "CANCELLED"
    assert again["status"] == "CANCELLED"


async def test_a_retry_of_a_build_that_has_not_ended_is_refused(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    build_id = await make_build(cloud, cloud_settings)
    with pytest.raises(Refused) as refused:
        await send(
            cloud, cloud_settings, "POST", f"{base_of(cloud_settings)}/builds/{build_id}:retry"
        )
    assert refused.value.code == "FAILED_PRECONDITION"
    assert "Only a build that has ended can be retried" in refused.value.message


async def test_a_retry_of_an_ended_build_makes_a_new_build(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    build_id = await make_build(cloud, cloud_settings)
    base = f"{base_of(cloud_settings)}/builds/{build_id}"
    await send(cloud, cloud_settings, "POST", f"{base}:cancel")
    retried = await send(cloud, cloud_settings, "POST", f"{base}:retry")
    new_id = retried["metadata"]["build"]["id"]
    assert new_id != build_id
    assert retried["done"] is False


async def test_a_retry_of_a_function_build_is_not_built(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    token = await upload(cloud, cloud_settings, region)
    await send(
        cloud,
        cloud_settings,
        "POST",
        f"/v2/projects/p/locations/{region}/functions",
        "functionId=fn-one",
        function_body(token),
    )
    async with cloud.state.sessions.begin() as session:
        build_id = await session.scalar(
            select(GoogleBuild.build_id).where(GoogleBuild.function_id == "fn-one")
        )
    assert build_id is not None
    base = f"{base_of(cloud_settings)}/builds/{build_id}"
    await send(cloud, cloud_settings, "POST", f"{base}:cancel")
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{base}:retry")
    assert refused.value.status == 501
    assert "deploy the function again" in refused.value.message


async def test_an_approval_of_a_build_is_not_built(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    build_id = await make_build(cloud, cloud_settings)
    with pytest.raises(Refused) as refused:
        await send(
            cloud, cloud_settings, "POST", f"{base_of(cloud_settings)}/builds/{build_id}:approve"
        )
    assert refused.value.status == 501
    assert "Build approvals are not built" in refused.value.message


async def test_a_build_is_finished_only_with_a_final_status() -> None:
    """The runner ends a build with a final status; a status that is not final is refused before the
    build is read."""
    with pytest.raises(ValueError, match="final status only"):
        await builds.finish(
            cast(Any, None), cast(Any, None), "WORKING", datetime(2027, 1, 1, tzinfo=UTC)
        )


async def test_an_older_build_of_a_function_ends_without_changing_the_function(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    """A function's state follows only its latest build, so an old build that ends later leaves the
    function as the newer deploy has it."""
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    base = f"/v2/projects/p/locations/{region}/functions/fn-one"
    token = await upload(cloud, cloud_settings, region)
    await send(
        cloud,
        cloud_settings,
        "POST",
        f"/v2/projects/p/locations/{region}/functions",
        "functionId=fn-one",
        function_body(token),
    )
    async with cloud.state.sessions.begin() as session:
        function = await session.scalar(
            select(GoogleFunction).where(GoogleFunction.function_id == "fn-one")
        )
        assert function is not None
        function.state = "ACTIVE"
    await send(
        cloud,
        cloud_settings,
        "PATCH",
        base,
        "updateMask=description",
        b'{"description": "newer"}',
    )
    async with cloud.state.sessions.begin() as session:
        ids = list(
            await session.scalars(
                select(GoogleBuild.build_id).where(GoogleBuild.function_id == "fn-one")
            )
        )
        function = await session.scalar(
            select(GoogleFunction).where(GoogleFunction.function_id == "fn-one")
        )
        assert function is not None
    older = next(build_id for build_id in ids if build_id != function.build_id)
    cancelled = await send(
        cloud, cloud_settings, "POST", f"{base_of(cloud_settings)}/builds/{older}:cancel"
    )
    assert cancelled["status"] == "CANCELLED"
    got = await send(cloud, cloud_settings, "GET", base)
    assert got["state"] == "DEPLOYING"


# The fixtures above are used by pytest through their names, which the tests take as arguments.
__all__ = ["on"]
