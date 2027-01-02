"""Azure Container Registry, through `azure_registry.answer` with the database: the path split, the
repositories of a
registry with capitals in its name, the delete of every repository, and the switch. Only the ARM
sign-in is stubbed."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request
from app.cloud.compute import azure_registry, azure_registry_calls
from app.cloud.compute import registry_store as store
from app.cloud.compute.settings_azure_registry import AzureRegistrySettings
from app.cloud.compute.tables_azure_registry import CloudAcrRegistry
from app.cloud.compute.tables_registry import RegistryRepository
from app.config import Settings

SUB = "00000000-0000-4000-8000-000000000001"
BASE = f"/subscriptions/{SUB}/resourceGroups/rg1/providers/Microsoft.ContainerRegistry"
API = "api-version=2026-11-01"


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The service on, and a caller whose key may use the names that start with `myreg`."""
    azure_registry_calls.use_settings(AzureRegistrySettings(cloud_azure_registry=True))

    async def caller(call: Call) -> SimpleNamespace:
        return SimpleNamespace(key_id="test-key", registry_prefix="myreg")

    monkeypatch.setattr(azure_registry, "arm_caller", caller)
    yield
    azure_registry_calls.use_settings(None)


async def send(
    cloud: FastAPI, settings: Settings, method: str, path: str, body: dict | None = None
) -> Response:
    """One call through the module's own door, in one transaction. A refusal is raised as
    `Refused`."""
    raw = b"" if body is None else json.dumps(body).encode()
    request = Request(
        method=method, raw_path=path, query=API, headers={}, body=raw, request_id="req-1"
    )
    async with cloud.state.sessions.begin() as session:
        call = Call(request, session, settings, datetime.now(UTC), cloud.state.sessions, None)
        return await azure_registry.answer(call)


def json_of(response: Response) -> dict:
    return json.loads(bytes(response.body))


async def test_the_path_is_split_before_each_name_is_decoded() -> None:
    route = azure_registry.parse(f"{BASE}/registries/a%2Fb")
    assert route is not None
    assert route.rest == ("registries", "a/b")
    route = azure_registry.parse(f"{BASE}/registries/a%2FlistCredentials")
    assert route is not None and route.rest == ("registries", "a/listCredentials")


async def test_an_encoded_slash_is_one_name_that_is_not_found(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", f"{BASE}/registries/myreg%2Fx")
    assert refused.value.status == 404


async def test_a_registry_with_capitals_in_its_name_is_deleted_with_its_repositories(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    created = await send(
        cloud,
        cloud_settings,
        "PUT",
        f"{BASE}/registries/MyReg1",
        {"location": "eastus", "sku": {"name": "Basic"}},
    )
    assert created.status_code == 201
    async with cloud.state.sessions.begin() as session:
        await store.create_repo(session, "myreg1/app", "azure", "test-key", {}, 50)
    deleted = await send(cloud, cloud_settings, "DELETE", f"{BASE}/registries/MyReg1")
    assert deleted.status_code == 200
    async with cloud.state.sessions.begin() as session:
        assert await store.repo_named(session, "myreg1/app") is None
        assert (
            await session.scalar(
                select(CloudAcrRegistry.id).where(CloudAcrRegistry.name_key == "myreg1")
            )
            is None
        )


async def test_a_delete_removes_every_repository_however_many_there_are(
    cloud: FastAPI, cloud_settings: Settings, on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(azure_registry_calls, "DELETE_BATCH", 1)
    await send(cloud, cloud_settings, "PUT", f"{BASE}/registries/myreg2", {"location": "eastus"})
    async with cloud.state.sessions.begin() as session:
        for repo in ("myreg2/a", "myreg2/b", "myreg2/c"):
            await store.create_repo(session, repo, "azure", "test-key", {}, 50)
    await send(cloud, cloud_settings, "DELETE", f"{BASE}/registries/myreg2")
    async with cloud.state.sessions.begin() as session:
        left = await session.scalar(
            select(RegistryRepository.id).where(RegistryRepository.name.startswith("myreg2/"))
        )
    assert left is None


async def test_a_name_outside_the_key_prefix_is_refused_on_create(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            cloud, cloud_settings, "PUT", f"{BASE}/registries/other1", {"location": "eastus"}
        )
    assert refused.value.status == 403


async def test_a_name_that_is_too_short_is_refused(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{BASE}/registries/myr", {"location": "eastus"})
    assert refused.value.status == 400


async def test_with_the_service_off_every_call_is_refused(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    azure_registry_calls.use_settings(AzureRegistrySettings(cloud_azure_registry=False))
    try:
        with pytest.raises(Refused) as refused:
            await send(cloud, cloud_settings, "GET", f"{BASE}/registries/myreg1")
        assert refused.value.code == "ServiceUnavailable"
    finally:
        azure_registry_calls.use_settings(None)
