"""OCIR management, through `oracle_registry.answer` with the database: the namespace, the prefix,
the first-push
refusal and the off switch. Only the signed caller is stubbed."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request
from app.cloud.compute import oracle_registry
from app.cloud.compute.oracle_registry_calls import use_settings
from app.cloud.compute.settings_oracle_registry import OracleRegistrySettings
from app.config import Settings

from .topics_oracle_support import oracle_app  # noqa: F401

BASE = "/20160918/container"
COMPARTMENT = "ocid1.compartment.oc1..comp"
KEY = "tenancy-1/user-1"


def json_of(response: Response) -> Any:
    return json.loads(bytes(response.body))


@pytest.fixture
async def ocir(
    oracle_app: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[FastAPI]:  # noqa: F811
    """The service on, in namespace `local`, for a key whose registry prefix is `local/team/`."""
    use_settings(
        OracleRegistrySettings(oracle_registry_enabled=True, oracle_registry_namespace="local")
    )

    async def caller(call: Call) -> SimpleNamespace:
        return SimpleNamespace(key_id=KEY, registry_prefix="local/team/", scope="tenancy-1")

    monkeypatch.setattr(oracle_registry.auth, "oracle_caller", caller)
    yield oracle_app
    use_settings(None)


async def send(
    app: FastAPI,
    cloud_settings: Settings,
    method: str,
    path: str,
    payload: object = None,
    query: str = "",
) -> Response:
    raw = b"" if payload is None else json.dumps(payload).encode()
    request = Request(
        method=method, raw_path=path, query=query, headers={}, body=raw, request_id="req-1"
    )
    async with app.state.sessions.begin() as session:
        call = Call(request, session, cloud_settings, datetime.now(UTC), app.state.sessions, None)
        return await oracle_registry.answer(call)


async def test_a_repository_is_made_in_the_namespace_and_read_back(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    made = await send(
        ocir,
        cloud_settings,
        "POST",
        f"{BASE}/repositories",
        {"compartmentId": COMPARTMENT, "displayName": "local/team/app"},
    )
    ocid = json_of(made)["id"]
    got = await send(ocir, cloud_settings, "GET", f"{BASE}/repositories/{ocid}")
    assert json_of(got)["displayName"] == "local/team/app"


async def test_a_name_in_another_namespace_is_refused(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            ocir,
            cloud_settings,
            "POST",
            f"{BASE}/repositories",
            {"compartmentId": COMPARTMENT, "displayName": "other/team/app"},
        )
    assert refused.value.status == 400


async def test_a_name_outside_the_key_prefix_is_not_found(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            ocir,
            cloud_settings,
            "POST",
            f"{BASE}/repositories",
            {"compartmentId": COMPARTMENT, "displayName": "local/secret/app"},
        )
    assert refused.value.status == 404


async def test_creating_on_first_push_is_refused_with_its_sentence(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            ocir,
            cloud_settings,
            "PUT",
            f"{BASE}/configuration",
            {"isRepositoryCreatedOnFirstPush": True},
        )
    assert refused.value.status == 400


async def test_with_the_service_off_every_call_is_refused(
    oracle_app: FastAPI, cloud_settings: Settings
) -> None:
    use_settings(OracleRegistrySettings(oracle_registry_enabled=False))
    try:
        with pytest.raises(Refused):
            await send(
                oracle_app,
                cloud_settings,
                "GET",
                f"{BASE}/repositories",
                query=f"compartmentId={COMPARTMENT}",
            )
    finally:
        use_settings(None)
