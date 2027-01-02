"""ECS tasks: run, stop, describe and list. One task is one container of the shared driver.

A task's state is kept in its row. Docker is asked about a running task when it is read, so a
container that stopped on its own shows as STOPPED. Stopped containers are removed at once, so
their disk is freed; their last state stays in the row.
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.compute import amazon_containers_jobs as jobs
from app.cloud.compute.amazon_containers_clusters import (
    active_cluster,
    cluster_name,
    find_cluster,
    tags_of,
)
from app.cloud.compute.amazon_containers_common import (
    DEFAULT_CLUSTER,
    Ask,
    Body,
    bool_of,
    ecs_arn,
    epoch,
    int_of,
    may,
    new_hex,
    next_token,
    only_tags,
    page_of,
    refuse_fields,
    require_containers,
    split_arn,
    text_of,
)
from app.cloud.compute.amazon_containers_defs import definition, definition_arn
from app.cloud.compute.amazon_containers_spec import check_overrides, spec_for
from app.cloud.compute.tables_amazon_containers import EcsCluster, EcsTask, EcsTaskDefinition
from app.cloud.containers import ContainerError

RUN_KEYS = frozenset(
    {
        "cluster",
        "taskDefinition",
        "count",
        "group",
        "startedBy",
        "tags",
        "clientToken",
        "launchType",
        "propagateTags",
        "overrides",
        "enableECSManagedTags",
        "enableExecuteCommand",
    }
)
LIST_KEYS = frozenset(
    {
        "cluster",
        "family",
        "startedBy",
        "serviceName",
        "desiredStatus",
        "launchType",
        "nextToken",
        "maxResults",
    }
)
MISSING = "MISSING"
TASK_LIMIT = 100


async def used_ports(ask: Ask) -> set[int]:
    """The host ports that running tasks of ours hold, so a new task is given a free one."""
    rows = await ask.session.execute(select(EcsTask.ports).where(EcsTask.last == "RUNNING"))
    return {int(item["hostPort"]) for ports in rows.scalars() for item in ports}


async def cluster_for_run(ask: Ask, value: Any) -> EcsCluster:
    """The cluster a task starts in. The default cluster is made on first use, as ECS does."""
    name = cluster_name(ask, value or DEFAULT_CLUSTER)
    if not may(ask.caller, name):
        raise Refused("ClusterNotFoundException", "The cluster was not found.")
    row = await find_cluster(ask, name)
    if row is None and name == DEFAULT_CLUSTER:
        row = EcsCluster(name=name, key_id=ask.caller.key_id, status="ACTIVE", tags=[])
        ask.session.add(row)
        await ask.session.flush()
    if row is None or row.status != "ACTIVE":
        raise Refused("ClusterNotFoundException", "The cluster was not found.")
    return row


async def start_task(
    ask: Ask,
    cluster: EcsCluster,
    taskdef: EcsTaskDefinition,
    overrides: Body,
    *,
    started_by: str,
    group: str,
    tags: list[dict[str, str]],
    token: str | None,
    used: set[int],
) -> EcsTask:
    """Starts one container and keeps its row. If the row cannot be kept, the container is removed
    again."""
    task_id = new_hex(32)
    spec, shown = spec_for(task_id, taskdef.body, overrides, used, ask.driver.settings)
    started = await ask.driver.run(spec)
    row = EcsTask(
        id=task_id,
        cluster_name=cluster.name,
        task_def_arn=definition_arn(ask, taskdef),
        container_name=str(taskdef.body["containerDefinitions"][0]["name"]),
        container_id=started.id,
        image=spec.image,
        cpu_units=round(spec.cpus * 1024),
        memory_mb=spec.memory_mb,
        ports=shown,
        overrides=overrides,
        started_by=started_by,
        group_name=group,
        key_id=ask.caller.key_id,
        client_token=token,
        tags=tags,
        desired="RUNNING",
        last="RUNNING",
        created_at=ask.now,
        started_at=ask.now,
    )
    try:
        ask.session.add(row)
        await ask.session.flush()
    except Exception:
        with suppress(ContainerError):
            await ask.driver.remove(started.id)
        raise
    # The runner waits for the container to end in the background, after this call's transaction has
    # ended.
    jobs.watch(task_id, started.id)
    return row


async def still_there(ask: Ask, row: EcsTask) -> bool:
    try:
        await ask.driver.inspect(row.container_id)
    except ContainerError:
        return False
    return True


async def refresh(ask: Ask, row: EcsTask) -> None:
    """A running task whose container has stopped or gone is marked STOPPED, with its exit code and
    log, and its container removed."""
    if row.last != "RUNNING" or not ask.containers_on:
        return
    try:
        info = await ask.driver.inspect(row.container_id)
        if info["running"]:
            return
    except ContainerError:
        mark_stopped(
            ask, row, "The container is no longer on this machine.", "EssentialContainerExited"
        )
        return
    jobs.mark_ended(
        row,
        await exit_code_of(ask, row.container_id),
        await tail_of(ask, row.container_id),
        ask.now,
    )
    with suppress(ContainerError):
        await ask.driver.remove(row.container_id)


async def exit_code_of(ask: Ask, container_id: str) -> int | None:
    """The exit code of a container that has ended. The wait returns at once for a stopped one, so
    it is never a long wait."""
    try:
        return await ask.driver.wait(container_id, timeout_s=1)
    except ContainerError:
        return None


async def tail_of(ask: Ask, container_id: str) -> str:
    """The last lines of the container's log, kept on the task row, or nothing when the log is
    gone."""
    try:
        return jobs.tail_of(await ask.driver.logs(container_id, tail=jobs.TAIL_LINES))
    except ContainerError:
        return ""


def mark_stopped(ask: Ask, row: EcsTask, reason: str, code: str) -> None:
    row.desired = "STOPPED"
    row.last = "STOPPED"
    row.stopped_at = ask.now
    row.stop_reason = reason
    row.stop_code = code


async def stop_row(ask: Ask, row: EcsTask, reason: str, code: str = "UserInitiated") -> None:
    """Stops and removes the container. If Docker refuses the stop and the container is still there,
    nothing changes."""
    if row.last == "STOPPED":
        row.desired = "STOPPED"
        return
    try:
        await ask.driver.stop(row.container_id)
    except ContainerError:
        if await still_there(ask, row):
            raise
    row.exit_code = await exit_code_of(ask, row.container_id)
    row.log_tail = await tail_of(ask, row.container_id)
    with suppress(ContainerError):
        await ask.driver.remove(row.container_id)
    mark_stopped(ask, row, reason, code)


def task_body(ask: Ask, row: EcsTask) -> Body:
    """A task as Amazon describes it: its ARN, its container with the ports on 127.0.0.1, and its
    times."""
    arn = ecs_arn(ask.settings, "task", f"{row.cluster_name}/{row.id}")
    bindings = [
        {
            "bindIP": "127.0.0.1",
            "containerPort": p["containerPort"],
            "hostPort": p["hostPort"],
            "protocol": "tcp",
        }
        for p in row.ports
    ]
    body: Body = {
        "taskArn": arn,
        "clusterArn": ecs_arn(ask.settings, "cluster", row.cluster_name),
        "taskDefinitionArn": row.task_def_arn,
        "containers": [
            {
                "name": row.container_name,
                "image": row.image,
                "taskArn": arn,
                "lastStatus": row.last,
                "cpu": str(row.cpu_units),
                "memory": str(row.memory_mb),
                "networkBindings": bindings,
                "healthStatus": "UNKNOWN",
            }
        ],
        "cpu": str(row.cpu_units),
        "memory": str(row.memory_mb),
        "desiredStatus": row.desired,
        "lastStatus": row.last,
        "launchType": "EC2",
        "group": row.group_name,
        "startedBy": row.started_by,
        "connectivity": "CONNECTED" if row.last == "RUNNING" else "DISCONNECTED",
        "healthStatus": "UNKNOWN",
        "createdAt": epoch(row.created_at),
        "version": 1,
        "tags": list(row.tags),
        "enableExecuteCommand": False,
        "overrides": dict(row.overrides),
    }
    if row.exit_code is not None:
        body["containers"][0]["exitCode"] = row.exit_code
    if row.started_at is not None:
        body["startedAt"] = epoch(row.started_at)
    if row.stopped_at is not None:
        body["stoppedAt"] = epoch(row.stopped_at)
    if row.stop_reason:
        body["stoppedReason"] = row.stop_reason
    if row.stop_code:
        body["stopCode"] = row.stop_code
    return body


async def run_task(ask: Ask) -> Body:
    require_containers(ask)
    p = ask.params
    refuse_fields(p, RUN_KEYS)
    if p.get("launchType", "EC2") != "EC2":
        raise Refused(
            "UnsupportedFeatureException", "Only the EC2 launch type is served on this machine."
        )
    if bool_of(p, "enableExecuteCommand") or bool_of(p, "enableECSManagedTags"):
        raise Refused(
            "UnsupportedFeatureException",
            "Execute command and ECS managed tags are not served on this machine.",
        )
    propagate = p.get("propagateTags", "NONE")
    if propagate not in ("NONE", "TASK_DEFINITION"):
        raise Refused(
            "UnsupportedFeatureException",
            "Only propagateTags NONE or TASK_DEFINITION is served on this machine.",
        )
    count = int_of(p, "count", 1, 10) or 1
    cluster = await cluster_for_run(ask, p.get("cluster"))
    taskdef = await definition(ask, text_of(p, "taskDefinition", required=True), active_only=True)
    overrides = check_overrides(p.get("overrides"), taskdef.body)
    token = text_of(p, "clientToken", 1, 64)
    if token is not None:
        again = await ask.session.execute(
            select(EcsTask).where(
                EcsTask.cluster_name == cluster.name, EcsTask.client_token == token
            )
        )
        existing = list(again.scalars())
        if existing:
            return {"tasks": [task_body(ask, row) for row in existing], "failures": []}
    tags = tags_of(p.get("tags"))
    if propagate == "TASK_DEFINITION":
        tags += [tag for tag in taskdef.tags if tag not in tags]
    started_by = text_of(p, "startedBy", 0, 128) or ""
    group = text_of(p, "group", 0, 255) or ""
    used = await used_ports(ask)
    rows: list[EcsTask] = []
    failures: list[Body] = []
    for _ in range(count):
        try:
            rows.append(
                await start_task(
                    ask,
                    cluster,
                    taskdef,
                    overrides,
                    started_by=started_by,
                    group=group,
                    tags=tags,
                    token=token,
                    used=used,
                )
            )
        except ContainerError as error:
            failures.append({"reason": error.message, "detail": error.message})
    return {"tasks": [task_body(ask, row) for row in rows], "failures": failures}


async def task_row(ask: Ask, cluster: EcsCluster, ref: Any) -> EcsTask | None:
    """A task of this cluster, by its id or its ARN. Anything else is not found."""
    if not isinstance(ref, str) or not ref:
        return None
    try:
        kind, path = split_arn(ask.settings, ref)
    except Refused:
        return None
    if kind not in (None, "task"):
        return None
    if kind == "task":
        cluster_part, _, task_id = path.partition("/")
        if cluster_part != cluster.name:
            return None
    else:
        task_id = path
    row = await ask.session.get(EcsTask, task_id)
    if row is None or row.cluster_name != cluster.name:
        return None
    return row


async def stop_task(ask: Ask) -> Body:
    require_containers(ask)
    cluster = await active_cluster(ask, ask.params.get("cluster"))
    row = await task_row(ask, cluster, text_of(ask.params, "task", required=True))
    if row is None:
        raise Refused("InvalidParameterException", "The task was not found.")
    reason = text_of(ask.params, "reason", 0, 255) or "Stopped by the owner."
    await stop_row(ask, row, reason)
    await ask.session.flush()
    return {"task": task_body(ask, row)}


async def describe_tasks(ask: Ask) -> Body:
    only_tags(ask.params)
    cluster = await active_cluster(ask, ask.params.get("cluster"))
    refs = ask.params.get("tasks")
    if not isinstance(refs, list) or not 1 <= len(refs) <= TASK_LIMIT:
        raise Refused("InvalidParameterException", f"Describe up to {TASK_LIMIT} tasks at a time.")
    found: list[Body] = []
    failures: list[Body] = []
    for ref in refs:
        row = await task_row(ask, cluster, ref)
        if row is None:
            failures.append({"arn": str(ref), "reason": MISSING})
            continue
        await refresh(ask, row)
        found.append(task_body(ask, row))
    await ask.session.flush()
    return {"tasks": found, "failures": failures}


def _listed(ask: Ask, row: EcsTask, params: dict[str, Any]) -> bool:
    """The filters of ListTasks, checked in Python on the rows of one cluster."""
    family = params.get("family")
    if family and not row.task_def_arn.startswith(
        ecs_arn(ask.settings, "task-definition", f"{family}:")
    ):
        return False
    if params.get("startedBy") and row.started_by != params["startedBy"]:
        return False
    if params.get("serviceName") and row.group_name != f"service:{params['serviceName']}":
        return False
    return not params.get("desiredStatus") or row.desired == params["desiredStatus"]


async def list_tasks(ask: Ask) -> Body:
    refuse_fields(ask.params, LIST_KEYS)
    cluster = await active_cluster(ask, ask.params.get("cluster"))
    status = ask.params.get("desiredStatus")
    if status not in (None, "RUNNING", "STOPPED"):
        raise Refused("InvalidParameterException", "desiredStatus must be RUNNING or STOPPED.")
    if ask.params.get("launchType") not in (None, "EC2"):
        raise Refused(
            "UnsupportedFeatureException", "Only the EC2 launch type is served on this machine."
        )
    size, offset = page_of(ask.params)
    rows = await ask.session.execute(
        select(EcsTask)
        .where(EcsTask.cluster_name == cluster.name)
        .order_by(EcsTask.created_at, EcsTask.id)
    )
    mine = [row for row in rows.scalars() if _listed(ask, row, ask.params)]
    arns = [
        ecs_arn(ask.settings, "task", f"{cluster.name}/{row.id}")
        for row in mine[offset : offset + size]
    ]
    return {"taskArns": arns, "nextToken": next_token(offset, size, len(mine))}
