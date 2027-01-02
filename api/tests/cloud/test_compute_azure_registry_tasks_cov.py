"""Azure Container Registry tasks: the methods a single task takes, and an identity that is not an
object, which is refused rather than failing the call. Through `azure_registry.answer` with the
database; only the ARM sign-in is stubbed."""

import pytest
from fastapi import FastAPI

from app.cloud.call import Refused
from app.config import Settings
from tests.cloud.test_compute_azure_registry_tasks import (  # noqa: F401 (the fixture is used by name)
    API,
    REG,
    TASK_API,
    on,
    send,
    task_body,
)


async def test_a_task_takes_only_get_put_patch_and_delete(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"}, query=API)
    made = await send(
        cloud, cloud_settings, "PUT", f"{REG}/tasks/build1", task_body(), query=TASK_API
    )
    assert made.status_code == 201
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{REG}/tasks/build1", query=TASK_API)
    assert refused.value.code == "InvalidResourceType"
    assert refused.value.status == 400


async def test_a_task_identity_that_is_not_an_object_is_refused_not_crashed_on(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"}, query=API)
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "PUT",
            f"{REG}/tasks/build2",
            task_body(identity="system"),
            query=TASK_API,
        )
    assert refused.value.code == "InvalidRequestContent"
    assert refused.value.status == 400
