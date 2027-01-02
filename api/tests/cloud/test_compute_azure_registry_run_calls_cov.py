"""Azure Container Registry run calls, through `azure_registry.answer` with the database: an encoded
run whose content is not text, a cancel of a run that is already going, and the methods a run list
and a run do not take. Only the ARM sign-in and the build runner's queue are stubbed."""

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.compute.tables_azure_registry_runs import CloudAcrRun
from app.config import Settings
from tests.cloud.test_compute_azure_registry_runs import (  # noqa: F401 (the fixture is used by name)
    API,
    REG,
    TASK_API,
    Queue,
    encode,
    json_of,
    queue,
    send,
)

TEXT = "steps:\n  - cmd: echo hi\n"


async def _registry(cloud: FastAPI, settings: Settings) -> None:
    await send(cloud, settings, "PUT", REG, {"location": "eastus"}, query=API)


async def test_an_encoded_run_whose_content_is_not_text_is_refused_before_it_is_queued(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await _registry(cloud, cloud_settings)
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "EncodedTaskRunRequest", "encodedTaskContent": 7},
            query=TASK_API,
        )
    assert refused.value.code == "InvalidRequestContent"
    assert refused.value.message == "The encoded task content is text."


async def test_a_cancel_of_a_run_that_is_going_asks_it_to_stop_and_keeps_its_status(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await _registry(cloud, cloud_settings)
    run = json_of(
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{REG}/scheduleRun",
            {"type": "EncodedTaskRunRequest", "encodedTaskContent": encode(TEXT)},
            query=TASK_API,
        )
    )
    async with cloud.state.sessions.begin() as session:
        row = await session.scalar(select(CloudAcrRun).where(CloudAcrRun.run_id == run["runId"]))
        assert row is not None
        row.status = "Started"
    response = await send(
        cloud, cloud_settings, "POST", f"{REG}/runs/{run['runId']}/cancel", query=TASK_API
    )
    assert response.status_code == 200
    async with cloud.state.sessions.begin() as session:
        row = await session.scalar(select(CloudAcrRun).where(CloudAcrRun.run_id == run["runId"]))
        assert row is not None
        assert row.cancel_requested is True
        assert row.status == "Started"


async def test_a_run_list_takes_only_a_get(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await _registry(cloud, cloud_settings)
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{REG}/runs", query=TASK_API)
    assert refused.value.code == "InvalidResourceType"


async def test_a_run_takes_only_a_get_or_a_patch(
    cloud: FastAPI, cloud_settings: Settings, queue: Queue
) -> None:
    await _registry(cloud, cloud_settings)
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "DELETE", f"{REG}/runs/cr1234abcd", query=TASK_API)
    assert refused.value.code == "InvalidResourceType"
    assert refused.value.status == 400
