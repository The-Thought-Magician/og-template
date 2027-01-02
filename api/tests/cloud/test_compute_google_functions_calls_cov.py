"""Cloud Functions deploys and changes through the door: who may deploy, the name taken, the count
cap, an archive that a function already uses, and a change that sends a new archive or keeps the
old fields.

A deploy leaves the function DEPLOYING, as nothing runs the build here, so a test that patches first
sets the function ACTIVE in the database, as a finished build would.
"""

import json
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.call import Refused
from app.cloud.compute import google_functions_store as store
from app.config import Settings
from tests.cloud.test_compute_google_calls import as_key, function_body, on, send, upload


async def _deploy(
    cloud: FastAPI, settings: Settings, function_id: str, token: str
) -> dict[str, Any]:
    region = settings.cloud_region
    return await send(
        cloud,
        settings,
        "POST",
        f"/v2/projects/p/locations/{region}/functions",
        f"functionId={function_id}",
        function_body(token),
    )


async def _make_active(cloud: FastAPI, region: str, function_id: str) -> None:
    async with cloud.state.sessions.begin() as session:
        row = await store.function_row(session, "p", region, function_id)
        assert row is not None
        row.state = "ACTIVE"


async def test_a_function_is_not_deployed_by_a_key_without_a_prefix(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    token = await upload(cloud, cloud_settings, cloud_settings.cloud_region)
    as_key(monkeypatch, None)
    with pytest.raises(Refused) as refused:
        await _deploy(cloud, cloud_settings, "fn-one", token)
    assert refused.value.status == 403
    assert refused.value.code == "PERMISSION_DENIED"


async def test_a_second_deploy_under_the_same_name_is_a_conflict(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    first = await upload(cloud, cloud_settings, cloud_settings.cloud_region)
    second = await upload(cloud, cloud_settings, cloud_settings.cloud_region)
    await _deploy(cloud, cloud_settings, "fn-one", first)
    with pytest.raises(Refused) as refused:
        await _deploy(cloud, cloud_settings, "fn-one", second)
    assert refused.value.status == 409
    assert "already exists" in refused.value.message


async def test_the_function_count_is_capped(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    monkeypatch.setenv("GOOGLE_FUNCTIONS_MAX_FUNCTIONS", "1")
    first = await upload(cloud, cloud_settings, cloud_settings.cloud_region)
    second = await upload(cloud, cloud_settings, cloud_settings.cloud_region)
    await _deploy(cloud, cloud_settings, "fn-one", first)
    with pytest.raises(Refused) as refused:
        await _deploy(cloud, cloud_settings, "fn-two", second)
    assert refused.value.status == 429
    assert refused.value.code == "RESOURCE_EXHAUSTED"


async def test_an_archive_a_function_already_uses_cannot_deploy_another(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    token = await upload(cloud, cloud_settings, cloud_settings.cloud_region)
    await _deploy(cloud, cloud_settings, "fn-one", token)
    with pytest.raises(Refused) as refused:
        await _deploy(cloud, cloud_settings, "fn-two", token)
    assert refused.value.code == "FAILED_PRECONDITION"
    assert "already used by a function" in refused.value.message


async def test_a_change_with_a_new_archive_redeploys_and_a_used_archive_is_refused(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    base = f"/v2/projects/p/locations/{region}/functions/fn-one"
    old = await upload(cloud, cloud_settings, region)
    await _deploy(cloud, cloud_settings, "fn-one", old)
    await _make_active(cloud, region, "fn-one")
    new = await upload(cloud, cloud_settings, region)
    build_config = {
        "runtime": "python312",
        "entryPoint": "hello",
        "source": {"storageSource": {"object": new}},
    }
    changed = await send(
        cloud,
        cloud_settings,
        "PATCH",
        base,
        "updateMask=buildConfig",
        json.dumps({"buildConfig": build_config}).encode(),
    )
    assert changed["metadata"]["verb"] == "update"
    got = await send(cloud, cloud_settings, "GET", base)
    assert got["buildConfig"]["source"]["storageSource"]["object"] == new

    taken = await upload(cloud, cloud_settings, region)
    await _deploy(cloud, cloud_settings, "fn-two", taken)
    await _make_active(cloud, region, "fn-one")
    used = {
        "runtime": "python312",
        "entryPoint": "hello",
        "source": {"storageSource": {"object": taken}},
    }
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "PATCH",
            base,
            "updateMask=buildConfig",
            json.dumps({"buildConfig": used}).encode(),
        )
    assert refused.value.code == "FAILED_PRECONDITION"


async def test_a_change_that_names_no_field_in_its_body_keeps_the_field(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    base = f"/v2/projects/p/locations/{region}/functions/fn-one"
    token = await upload(cloud, cloud_settings, region)
    await _deploy(cloud, cloud_settings, "fn-one", token)
    await _make_active(cloud, region, "fn-one")
    await send(
        cloud,
        cloud_settings,
        "PATCH",
        base,
        "updateMask=description",
        b'{"description": "kept words"}',
    )
    await _make_active(cloud, region, "fn-one")
    op = await send(cloud, cloud_settings, "PATCH", base, "updateMask=description", b"{}")
    assert op["metadata"]["verb"] == "update"
    got = await send(cloud, cloud_settings, "GET", base)
    assert got["description"] == "kept words"


# The fixtures above are used by pytest through their names, which the tests take as arguments.
__all__ = ["on"]
