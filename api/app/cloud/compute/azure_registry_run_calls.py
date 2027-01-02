"""Azure Container Registry runs: scheduleRun (a run of a stored task, or of a task file sent with
the run), the run list and
read, the change of a run, its cancel, and the link to its log.

The steps run in azure_registry_runs.py on the build runner. The log link is signed with a key made
when the server starts,
so a link works until its time runs out or the server restarts; it needs no sign-in, as a storage
link needs none.
"""

import hashlib
import hmac
import secrets
from typing import Any
from urllib.parse import parse_qs

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import PlainTextResponse, Response

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute.azure_containers_arm import json_body, only_keys, resource_id
from app.cloud.compute.azure_registry_calls import find_registry, settings
from app.cloud.compute.azure_registry_file import (
    DEFAULT_PLATFORM,
    DOCKER,
    FILE_TASK,
    check_cpus,
    check_platform,
    check_sources,
    check_timeout,
    check_values,
    encoded_steps,
)
from app.cloud.compute.azure_registry_runs import OFF, current_runner
from app.cloud.compute.azure_registry_spec import KIND, PROVIDER
from app.cloud.compute.azure_registry_tasks import iso
from app.cloud.compute.tables_azure_registry import CloudAcrRegistry
from app.cloud.compute.tables_azure_registry_runs import CloudAcrRun, CloudAcrRunLog, CloudAcrTask

RUNS_OFF = "Task runs are off on this machine: set CLOUD_AZURE_REGISTRY_RUNS=true to use them."
LINK_OFF = "The log link is not valid, or it has run out. Ask for a new link."
# The run type the cloud shows for a run of a task. Not confirmed from the cloud's spec; the docs
# say so.
RUN_TYPE = "QuickRun"
BUSY = ("Queued", "Started", "Running")
LINK_SECONDS = 3600
TASK_RUN_KEYS = frozenset({"type", "isArchiveEnabled", "taskName", "values"})
ENCODED_RUN_KEYS = frozenset(
    {
        "type",
        "isArchiveEnabled",
        "encodedTaskContent",
        "encodedValuesContent",
        "values",
        "timeout",
        "platform",
        "agentConfiguration",
    }
)
# Made when the server starts and kept only in memory: a link from before a restart does not work.
_LINK_KEY = secrets.token_bytes(32)


def run_id() -> str:
    return "cr" + secrets.token_hex(5)


def _sign(path: str, expires: int) -> str:
    return hmac.new(_LINK_KEY, f"{path}\n{expires}".encode(), hashlib.sha256).hexdigest()


def _log_path(subscription: str, group: str, registry: str, run: str) -> str:
    return (
        f"/subscriptions/{subscription}/resourceGroups/{group}/providers/{PROVIDER}/{KIND}"
        f"/{registry}/runs/{run}/logs"
    )


def run_json(row: CloudAcrRun, subscription: str, group: str, registry: str) -> dict[str, Any]:
    body = row.body
    return {
        "id": resource_id(subscription, group, PROVIDER, f"{KIND}/{registry}/runs", row.run_id),
        "name": row.run_id,
        "type": f"{PROVIDER}/{KIND}/runs",
        "runId": row.run_id,
        "status": row.status,
        "runType": row.run_type,
        "createTime": iso(row.created_at),
        "startTime": iso(row.started_at),
        "finishTime": iso(row.finished_at),
        "lastUpdatedTime": iso(row.finished_at or row.started_at or row.created_at),
        "task": row.task_name,
        "platform": body.get("platform", dict(DEFAULT_PLATFORM)),
        "agentConfiguration": body.get("agentConfiguration", {"cpu": 1}),
        "isArchiveEnabled": row.is_archive_enabled,
        "outputImages": [],
        "provisioningState": "Succeeded",
        "runErrorMessage": row.error_message,
    }


async def _task_run_source(
    session: AsyncSession, registry: CloudAcrRegistry, name: Any, limit_minutes: int
) -> dict[str, Any]:
    """The steps and the settings of a stored task, for a run of it. A disabled task does not
    run."""
    if not isinstance(name, str) or not name:
        raise Refused("InvalidRequestContent", "A task run names its task.", 400)
    row = await session.scalar(
        select(CloudAcrTask).where(
            CloudAcrTask.registry_id == registry.id, CloudAcrTask.name_key == name.lower()
        )
    )
    if row is None:
        raise Refused("ResourceNotFound", f"The task {name} was not found in this registry.", 404)
    if row.status != "Enabled":
        raise Refused("InvalidRequestContent", "The task is disabled, so it does not run.", 400)
    content = row.body.get("step", {}).get("encodedTaskContent", "")
    return {
        "steps": encoded_steps(content),
        "platform": check_platform(row.body.get("platform")),
        "agentConfiguration": check_cpus(row.body.get("agentConfiguration")),
        "timeout": check_timeout(row.body.get("timeout"), limit_minutes),
        "task": row.name,
    }


async def schedule(
    call: Call,
    caller: Caller,
    subscription: str,
    group: str,
    registry_name: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    """Queues a run and hands it to the build runner. The run is refused before it is kept when this
    machine cannot run it."""
    cfg = settings()
    if not cfg.cloud_azure_registry_runs:
        raise Refused("ServiceUnavailable", RUNS_OFF, 503)
    runner = current_runner()
    if runner is None:
        raise Refused("ServiceUnavailable", OFF, 503)
    registry = await find_registry(call.session, caller, group, registry_name)
    kind = body.get("type")
    if kind == "DockerBuildRequest":
        raise Refused("InvalidRequestContent", DOCKER, 400)
    if kind == "FileTaskRunRequest":
        raise Refused("InvalidRequestContent", FILE_TASK, 400)
    if kind not in ("TaskRunRequest", "EncodedTaskRunRequest"):
        raise Refused("InvalidRequestContent", "The run type is not one this machine runs.", 400)
    check_sources(body)
    values = check_values(body.get("values"))
    if kind == "TaskRunRequest":
        only_keys(body, TASK_RUN_KEYS, "A run")
        source = await _task_run_source(
            call.session, registry, body.get("taskName"), cfg.cloud_azure_registry_run_minutes
        )
    else:
        only_keys(body, ENCODED_RUN_KEYS, "A run")
        if body.get("encodedValuesContent"):
            raise Refused(
                "InvalidRequestContent",
                "Values in a file of their own are not built on this machine: send them as values.",
                400,
            )
        content = body.get("encodedTaskContent")
        if not isinstance(content, str):
            raise Refused("InvalidRequestContent", "The encoded task content is text.", 400)
        source = {
            "steps": encoded_steps(content),
            "platform": check_platform(body.get("platform")),
            "agentConfiguration": check_cpus(body.get("agentConfiguration")),
            "timeout": check_timeout(body.get("timeout"), cfg.cloud_azure_registry_run_minutes),
            "task": None,
        }
    busy = int(
        await call.session.scalar(
            select(func.count()).select_from(CloudAcrRun).where(CloudAcrRun.status.in_(BUSY))
        )
        or 0
    )
    if busy >= cfg.cloud_azure_registry_runs_max:
        raise Refused(
            "QuotaExceeded",
            f"This machine already has {cfg.cloud_azure_registry_runs_max} runs queued or running, "
            f"the most allowed.",
            409,
        )
    row = CloudAcrRun(
        registry_id=registry.id,
        run_id=run_id(),
        run_type=RUN_TYPE,
        status="Queued",
        task_name=source["task"],
        body={
            "steps": source["steps"],
            "values": values,
            "platform": source["platform"],
            "agentConfiguration": source["agentConfiguration"],
        },
        is_archive_enabled=False,
        timeout_s=source["timeout"],
    )
    call.session.add(row)
    await call.session.flush()
    await call.session.refresh(row)
    runner.start(row.id)
    return run_json(row, subscription, group, registry.name)


async def _run_row(
    session: AsyncSession, caller: Caller, group: str, registry_name: str, run: str
) -> tuple[CloudAcrRegistry, CloudAcrRun]:
    registry = await find_registry(session, caller, group, registry_name)
    row = await session.scalar(
        select(CloudAcrRun).where(CloudAcrRun.registry_id == registry.id, CloudAcrRun.run_id == run)
    )
    if row is None:
        raise Refused(
            "ResourceNotFound",
            f"The Resource '{PROVIDER}/{KIND}/{registry.name}/runs/{run}' under resource group "
            f"'{group}' was not found.",
            404,
        )
    return registry, row


async def list_runs(
    call: Call, caller: Caller, subscription: str, group: str, registry_name: str
) -> dict[str, Any]:
    """Every run of the registry. A filter or a page size is refused, as no page is ever cut short
    here."""
    query = parse_qs(call.request.query)
    if {"$filter", "$top", "$skipToken"} & set(query):
        raise Refused(
            "InvalidRequestContent",
            "Filters and page sizes of the run list are not built on this machine.",
            400,
        )
    registry = await find_registry(call.session, caller, group, registry_name)
    rows = await call.session.scalars(
        select(CloudAcrRun).where(CloudAcrRun.registry_id == registry.id).order_by(CloudAcrRun.id)
    )
    return {"value": [run_json(row, subscription, group, registry.name) for row in rows]}


async def get_run(
    call: Call, caller: Caller, subscription: str, group: str, registry_name: str, run: str
) -> dict[str, Any]:
    registry, row = await _run_row(call.session, caller, group, registry_name, run)
    return run_json(row, subscription, group, registry.name)


async def patch_run(
    call: Call,
    caller: Caller,
    subscription: str,
    group: str,
    registry_name: str,
    run: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    only_keys(body, frozenset({"isArchiveEnabled"}), "A run change")
    if body.get("isArchiveEnabled", False) is not False:
        raise Refused(
            "InvalidRequestContent",
            "Archiving the source of a run is not built on this machine.",
            400,
        )
    registry, row = await _run_row(call.session, caller, group, registry_name, run)
    return run_json(row, subscription, group, registry.name)


async def cancel(call: Call, caller: Caller, group: str, registry_name: str, run: str) -> None:
    """A queued run is canceled now. A running one is stopped at its next step. A run that has
    finished cannot be canceled."""
    _, row = await _run_row(call.session, caller, group, registry_name, run)
    if row.status == "Queued":
        row.status, row.finished_at = "Canceled", call.now
    elif row.status in ("Started", "Running"):
        row.cancel_requested = True
    else:
        raise Refused("RunNotCancelable", f"The run is {row.status} and cannot be canceled.", 400)
    await call.session.flush()


async def list_log_url(
    call: Call, caller: Caller, subscription: str, group: str, registry_name: str, run: str
) -> dict[str, Any]:
    registry, row = await _run_row(call.session, caller, group, registry_name, run)
    path = _log_path(subscription, group, registry.name, row.run_id)
    expires = int(call.now.timestamp()) + LINK_SECONDS
    return {
        "logLink": (
            f"http://{settings().cloud_azure_registry_host}{path}"
            f"?se={expires}&sig={_sign(path, expires)}"
        )
    }


def is_log_link(rest: tuple[str, ...], method: str) -> bool:
    """The log path of a run. It is answered before the sign-in, because its link carries its own
    signature."""
    return (
        method == "GET"
        and len(rest) == 5
        and rest[0] == "registries"
        and rest[2] == "runs"
        and rest[4] == "logs"
    )


async def serve_log(
    call: Call, subscription: str, group: str, registry_name: str, run: str
) -> Response:
    """The log as text, when the link's signature is right and its time has not run out."""
    query = parse_qs(call.request.query)
    se = (query.get("se") or [""])[0]
    sig = (query.get("sig") or [""])[0]
    if not se.isdigit() or int(se) < int(call.now.timestamp()) or not sig.isascii():
        raise Refused("AuthorizationFailed", LINK_OFF, 403)
    if not hmac.compare_digest(sig, _sign(call.request.raw_path, int(se))):
        raise Refused("AuthorizationFailed", LINK_OFF, 403)
    session = call.session
    registry = await session.scalar(
        select(CloudAcrRegistry).where(
            CloudAcrRegistry.name_key == registry_name.lower(),
            CloudAcrRegistry.resource_group_key == group.lower(),
        )
    )
    row = (
        None
        if registry is None
        else await session.scalar(
            select(CloudAcrRun).where(
                CloudAcrRun.registry_id == registry.id, CloudAcrRun.run_id == run
            )
        )
    )
    if row is None:
        raise Refused("ResourceNotFound", f"The run {run} was not found.", 404)
    text = (
        await session.scalar(select(CloudAcrRunLog.content).where(CloudAcrRunLog.run_pk == row.id))
        or ""
    )
    return PlainTextResponse(text, headers={"x-ms-request-id": call.request.request_id})


async def dispatch(
    call: Call,
    caller: Caller,
    subscription: str,
    group: str,
    registry_name: str,
    method: str,
    tail: list[str],
) -> tuple[int, Any]:
    """The run calls. `tail` is what follows `runs` in the path: none for the list, then the run id,
    then `cancel` or `listLogSasUrl`."""
    if not tail:
        if method == "GET":
            return 200, await list_runs(call, caller, subscription, group, registry_name)
        raise Refused("InvalidResourceType", f"The {method} call of runs is not served here.", 400)
    run = tail[0]
    if len(tail) == 1:
        if method == "GET":
            return 200, await get_run(call, caller, subscription, group, registry_name, run)
        if method == "PATCH":
            return 200, await patch_run(
                call, caller, subscription, group, registry_name, run, json_body(call)
            )
        raise Refused("InvalidResourceType", f"The {method} call of a run is not served here.", 400)
    if len(tail) == 2 and method == "POST" and tail[1] == "cancel":
        await cancel(call, caller, group, registry_name, run)
        return 200, None
    if len(tail) == 2 and method == "POST" and tail[1] == "listLogSasUrl":
        return 200, await list_log_url(call, caller, subscription, group, registry_name, run)
    raise Refused("NotSupported", "This run call is not built on this machine.", 400)
