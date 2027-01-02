"""Azure Container Registry tasks: a stored set of steps for a registry (create, read, list, change,
delete, details).

A task is checked when it is made or changed, so a task that this machine could never run is refused
at once.
Its runs are made by scheduleRun in azure_registry_run_calls.py, and run on the build runner in
azure_registry_runs.py.
"""

import re
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute.azure_containers_arm import (
    drop_read_only,
    json_body,
    only_keys,
    over_limit,
    resource_id,
    tags_of,
)
from app.cloud.compute.azure_registry_calls import find_registry, settings
from app.cloud.compute.azure_registry_file import (
    check_cpus,
    check_identity,
    check_platform,
    check_sources,
    check_step,
    check_timeout,
    check_triggers,
)
from app.cloud.compute.azure_registry_spec import KIND, PROVIDER
from app.cloud.compute.tables_azure_registry import CloudAcrRegistry
from app.cloud.compute.tables_azure_registry_runs import CloudAcrTask

# A task name is letters and digits. The limits are not confirmed from the cloud's spec; the docs
# say so.
TASK_NAME = re.compile(r"[A-Za-z0-9]{1,50}")
STATUSES = ("Disabled", "Enabled")
TASK_KEYS = frozenset(
    {
        "location",
        "tags",
        "identity",
        "status",
        "platform",
        "agentConfiguration",
        "timeout",
        "step",
        "trigger",
        "credentials",
    }
)
READ_ONLY = frozenset({"provisioningState", "creationDate"})
NO_BODY = "A task details call takes no body on this machine."


def check_task_name(name: str) -> str:
    if not TASK_NAME.fullmatch(name):
        raise Refused("InvalidRequestContent", "A task name is 1 to 50 letters and digits.", 400)
    return name


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def clean_task(body: dict[str, Any], location: str, limit_minutes: int) -> dict[str, Any]:
    """The task as this machine keeps it. Every property is checked, and a property that cannot run
    here is refused."""
    body = drop_read_only(body, READ_ONLY)
    only_keys(body, TASK_KEYS, "A task")
    if body.get("location") not in (None, location):
        raise Refused("InvalidRequestContent", "A task is in the location of its registry.", 400)
    status = body.get("status", "Enabled")
    if status not in STATUSES:
        raise Refused("InvalidRequestContent", "The status of a task is Disabled or Enabled.", 400)
    check_identity(body.get("identity"))
    check_sources(body)
    check_triggers(body.get("trigger"))
    return {
        "tags": tags_of(body.get("tags")),
        "status": status,
        "platform": check_platform(body.get("platform")),
        "agentConfiguration": check_cpus(body.get("agentConfiguration")),
        "timeout": check_timeout(body.get("timeout"), limit_minutes),
        "step": {"type": "EncodedTask", "encodedTaskContent": check_step(body.get("step"))},
    }


def task_json(row: CloudAcrTask, subscription: str, group: str, registry: str) -> dict[str, Any]:
    body = row.body
    return {
        "id": resource_id(subscription, group, PROVIDER, f"{KIND}/{registry}/tasks", row.name),
        "name": row.name,
        "type": f"{PROVIDER}/{KIND}/tasks",
        "location": row.location,
        "tags": body.get("tags", {}),
        "provisioningState": "Succeeded",
        "creationDate": iso(row.created_at),
        "status": row.status,
        "platform": body.get("platform"),
        "agentConfiguration": body.get("agentConfiguration"),
        "timeout": body.get("timeout"),
        "step": {
            "type": "EncodedTask",
            "encodedTaskContent": body.get("step", {}).get("encodedTaskContent", ""),
        },
    }


async def _task(
    session: AsyncSession, caller: Caller, group: str, registry_name: str, name: str
) -> tuple[CloudAcrRegistry, CloudAcrTask]:
    registry = await find_registry(session, caller, group, registry_name)
    row = await session.scalar(
        select(CloudAcrTask).where(
            CloudAcrTask.registry_id == registry.id, CloudAcrTask.name_key == name.lower()
        )
    )
    if row is None:
        raise Refused(
            "ResourceNotFound",
            f"The Resource '{PROVIDER}/{KIND}/{registry.name}/tasks/{name}' under resource group "
            f"'{group}' was not found.",
            404,
        )
    return registry, row


async def list_(
    call: Call, caller: Caller, subscription: str, group: str, registry_name: str
) -> dict[str, Any]:
    registry = await find_registry(call.session, caller, group, registry_name)
    rows = await call.session.scalars(
        select(CloudAcrTask)
        .where(CloudAcrTask.registry_id == registry.id)
        .order_by(CloudAcrTask.name_key)
    )
    return {"value": [task_json(row, subscription, group, registry.name) for row in rows]}


async def get(
    call: Call, caller: Caller, subscription: str, group: str, registry_name: str, name: str
) -> dict[str, Any]:
    registry, row = await _task(call.session, caller, group, registry_name, name)
    return task_json(row, subscription, group, registry.name)


async def put(
    call: Call,
    caller: Caller,
    subscription: str,
    group: str,
    registry_name: str,
    name: str,
    body: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """Creates a task (201) or changes one (200). A task that this machine cannot run is refused
    before it is kept."""
    check_task_name(name)
    registry = await find_registry(call.session, caller, group, registry_name)
    cfg = settings()
    clean = clean_task(body, registry.location, cfg.cloud_azure_registry_run_minutes)
    row = await call.session.scalar(
        select(CloudAcrTask).where(
            CloudAcrTask.registry_id == registry.id, CloudAcrTask.name_key == name.lower()
        )
    )
    if row is not None:
        row.body, row.status = clean, clean["status"]
        await call.session.flush()
        return 200, task_json(row, subscription, group, registry.name)
    held = int(
        await call.session.scalar(
            select(func.count())
            .select_from(CloudAcrTask)
            .where(CloudAcrTask.registry_id == registry.id)
        )
        or 0
    )
    over_limit(held, cfg.cloud_azure_registry_tasks_max, "tasks")
    row = CloudAcrTask(
        registry_id=registry.id,
        name=name,
        name_key=name.lower(),
        location=registry.location,
        body=clean,
        status=clean["status"],
    )
    call.session.add(row)
    await call.session.flush()
    await call.session.refresh(row)
    return 201, task_json(row, subscription, group, registry.name)


async def patch(
    call: Call,
    caller: Caller,
    subscription: str,
    group: str,
    registry_name: str,
    name: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    """Changes the properties a task takes after it is made. The whole task is checked again with
    the change."""
    registry, row = await _task(call.session, caller, group, registry_name, name)
    clean = clean_task(
        {**row.body, **body}, registry.location, settings().cloud_azure_registry_run_minutes
    )
    row.body, row.status = clean, clean["status"]
    await call.session.flush()
    return task_json(row, subscription, group, registry.name)


async def delete(
    call: Call, caller: Caller, subscription: str, group: str, registry_name: str, name: str
) -> None:
    _, row = await _task(call.session, caller, group, registry_name, name)
    await call.session.delete(row)
    await call.session.flush()


async def details(
    call: Call, caller: Caller, subscription: str, group: str, registry_name: str, name: str
) -> dict[str, Any]:
    """The task as a details call shows it. The call takes no body here, and a body is refused
    rather than ignored."""
    if call.request.body.strip() not in (b"", b"{}"):
        raise Refused("InvalidRequestContent", NO_BODY, 400)
    return await get(call, caller, subscription, group, registry_name, name)


async def dispatch(
    call: Call,
    caller: Caller,
    subscription: str,
    group: str,
    registry_name: str,
    method: str,
    tail: list[str],
) -> tuple[int, Any]:
    """The task calls. `tail` is what follows `tasks` in the path: none for the list, then the task
    name, then `listDetails`."""
    if not tail:
        if method == "GET":
            return 200, await list_(call, caller, subscription, group, registry_name)
        raise Refused("InvalidResourceType", f"The {method} call of tasks is not served here.", 400)
    name = tail[0]
    if len(tail) == 1:
        return await _one(call, caller, subscription, group, registry_name, name, method)
    if len(tail) == 2 and tail[1] == "listDetails" and method == "POST":
        return 200, await details(call, caller, subscription, group, registry_name, name)
    raise Refused("NotSupported", "This task call is not built on this machine.", 400)


async def _one(
    call: Call,
    caller: Caller,
    subscription: str,
    group: str,
    registry_name: str,
    name: str,
    method: str,
) -> tuple[int, Any]:
    if method == "GET":
        return 200, await get(call, caller, subscription, group, registry_name, name)
    if method == "PUT":
        return await put(call, caller, subscription, group, registry_name, name, json_body(call))
    if method == "PATCH":
        return 200, await patch(
            call, caller, subscription, group, registry_name, name, json_body(call)
        )
    if method == "DELETE":
        await delete(call, caller, subscription, group, registry_name, name)
        return 200, None
    raise Refused("InvalidResourceType", f"The {method} call of a task is not served here.", 400)
