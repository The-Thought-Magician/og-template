"""OCI DevOps, through `oracle_devops.answer` with the database: a name prefix with % or _ in it is
plain text, the
lists keep to the prefix, and the refusals of a create and a run. Only the signed caller is
stubbed."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request
from app.cloud.compute import oracle_devops
from app.cloud.compute.tables_oracle_devops import OciBuildPipeline, OciDevopsProject
from app.config import Settings

from .secrets_support import rsa_pair, store_key
from .topics_oracle_support import oracle_app  # noqa: F401

KEY = "tenancy-1/user-1/fp"
COMPARTMENT = "ocid1.compartment.oc1..comp"


@pytest.fixture
async def devops(
    oracle_app: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[FastAPI]:  # noqa: F811
    """The service on, a key whose DevOps prefix is `team_`, and a caller stub with that key."""
    _, public = rsa_pair()
    await store_key(
        oracle_app,
        id=KEY,
        cloud="oracle",
        public_key=public,
        queue_prefix="",
        group_prefix="",
        container_prefix="",
        function_prefix="team_",
    )
    monkeypatch.setenv("ORACLE_DEVOPS_ENABLED", "true")

    async def caller(call: Call) -> SimpleNamespace:
        return SimpleNamespace(key_id=KEY)

    monkeypatch.setattr(oracle_devops.auth, "oracle_caller", caller)
    yield oracle_app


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
        return await oracle_devops.answer(call)


def items_of(response: Any) -> Any:
    """The items of a collection, as Oracle's SDK reads them."""
    return json_of(response)["items"]


def json_of(response: Response) -> Any:
    return json.loads(bytes(response.body))


async def test_a_prefix_with_a_percent_or_underscore_is_plain_text_in_a_list(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    await send(
        devops,
        cloud_settings,
        "POST",
        "/20210630/projects",
        {"name": "team_a", "compartmentId": COMPARTMENT},
    )
    now = datetime.now(UTC)
    async with devops.state.sessions.begin() as session:
        # A name the key may not use, made straight in the table: a LIKE wildcard would reach it, a
        # prefix would not.
        session.add(
            OciDevopsProject(
                ocid="ocid1.devopsproject.oc1..other",
                compartment_id=COMPARTMENT,
                name="teamXa",
                description="",
                namespace="n" * 16,
                tags={},
                defined_tags={},
                created_at=now,
                updated_at=now,
            )
        )
    listed = items_of(
        await send(
            devops,
            cloud_settings,
            "GET",
            "/20210630/projects",
            query=f"compartmentId={COMPARTMENT}",
        )
    )
    assert [item["name"] for item in listed] == ["team_a"]


async def test_a_pipeline_list_keeps_to_the_prefix_too(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    created = json_of(
        await send(
            devops,
            cloud_settings,
            "POST",
            "/20210630/projects",
            {"name": "team_p", "compartmentId": COMPARTMENT},
        )
    )
    project = created["id"]
    now = datetime.now(UTC)
    async with devops.state.sessions.begin() as session:
        session.add(
            OciBuildPipeline(
                ocid="ocid1.devopsbuildpipeline.oc1..other",
                project_ocid=project,
                display_name="teamXp",
                description="",
                parameters=[],
                tags={},
                defined_tags={},
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            OciBuildPipeline(
                ocid="ocid1.devopsbuildpipeline.oc1..mine",
                project_ocid=project,
                display_name="team_p1",
                description="",
                parameters=[],
                tags={},
                defined_tags={},
                created_at=now,
                updated_at=now,
            )
        )
    listed = items_of(
        await send(
            devops, cloud_settings, "GET", "/20210630/buildPipelines", query=f"projectId={project}"
        )
    )
    assert [item["displayName"] for item in listed] == ["team_p1"]


async def test_a_name_outside_the_prefix_is_denied_on_create(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            devops,
            cloud_settings,
            "POST",
            "/20210630/projects",
            {"name": "other", "compartmentId": COMPARTMENT},
        )
    assert refused.value.status == 403


async def test_a_project_name_taken_in_a_compartment_is_a_conflict(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    body = {"name": "team_dup", "compartmentId": COMPARTMENT}
    await send(devops, cloud_settings, "POST", "/20210630/projects", body)
    with pytest.raises(Refused) as refused:
        await send(devops, cloud_settings, "POST", "/20210630/projects", body)
    assert refused.value.status == 409


async def test_a_build_run_is_refused_with_its_sentence(
    devops: FastAPI, cloud_settings: Settings
) -> None:
    with pytest.raises(Refused) as refused:
        await send(devops, cloud_settings, "POST", "/20210630/buildRuns", {})
    assert refused.value.code == "NotSupported"
    assert refused.value.message == oracle_devops.RUN_REFUSED
