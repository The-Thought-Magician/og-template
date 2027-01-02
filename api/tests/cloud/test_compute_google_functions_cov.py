"""The Cloud Functions and Cloud Build door: the calls it does not have are refused as not known,
and the build list answers. Each refusal is a path or a method that the router does not take.

The sign-in is the key of the other tests, and the calls go through the same `send` helper.
"""

import pytest
from fastapi import FastAPI

from app.cloud.call import Refused
from app.config import Settings
from tests.cloud.test_compute_google_calls import as_key, on, send

UPLOAD_TOKEN = "0123456789abcdef0123456789abcdef"


async def test_a_put_to_the_functions_collection_is_not_known(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    raw = f"/v2/projects/p/locations/{cloud_settings.cloud_region}/functions"
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", raw)
    assert refused.value.status == 404


async def test_a_function_path_with_an_extra_part_is_not_known(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    raw = f"/v2/projects/p/locations/{cloud_settings.cloud_region}/functions/fn-a/extra"
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", raw)
    assert refused.value.status == 404


async def test_a_put_to_a_function_is_not_known(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    raw = f"/v2/projects/p/locations/{cloud_settings.cloud_region}/functions/fn-a"
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", raw)
    assert refused.value.status == 404


async def test_a_delete_of_a_build_operation_is_not_known(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    raw = f"/v1/projects/p/locations/{cloud_settings.cloud_region}/operations/build-op-1"
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "DELETE", raw)
    assert refused.value.status == 404


async def test_the_build_list_answers_with_the_builds_of_the_key(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    raw = f"/v1/projects/p/locations/{cloud_settings.cloud_region}/builds"
    listed = await send(cloud, cloud_settings, "GET", raw)
    assert listed["builds"] == []


async def test_a_put_to_the_build_collection_is_not_known(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    raw = f"/v1/projects/p/locations/{cloud_settings.cloud_region}/builds"
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", raw)
    assert refused.value.status == 404


async def test_a_build_path_with_an_extra_part_is_not_known(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    raw = f"/v1/projects/p/locations/{cloud_settings.cloud_region}/builds/b1/extra"
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", raw)
    assert refused.value.status == 404


async def test_a_get_of_a_build_action_is_not_known(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    raw = f"/v1/projects/p/locations/{cloud_settings.cloud_region}/builds/b1:cancel"
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", raw)
    assert refused.value.status == 404


async def test_a_post_to_an_upload_address_is_not_known(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"/google/functions/uploads/{UPLOAD_TOKEN}")
    assert refused.value.status == 404


async def test_a_get_of_a_first_generation_call_is_not_known(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    raw = f"/v1/projects/p/locations/{cloud_settings.cloud_region}/functions/fn-a:call"
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", raw)
    assert refused.value.status == 404


async def test_a_first_generation_call_with_an_extra_part_is_not_known(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    on: None,
) -> None:
    as_key(monkeypatch, "fn-")
    raw = f"/v1/projects/p/locations/{cloud_settings.cloud_region}/functions/fn-a/extra:call"
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", raw)
    assert refused.value.status == 404


# The fixtures above are used by pytest through their names, which the tests take as arguments.
__all__ = ["on"]
