"""ECS services: a service keeps a count of tasks of one definition running.

There is no scheduler loop on this machine. A service is brought to its count when it is created,
changed or read, and a task that stopped is replaced then. A change of definition or a forced
deployment stops the old tasks before the new ones start, so the rolling settings are not served.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.compute.amazon_containers_clusters import active_cluster, tags_of
from app.cloud.compute.amazon_containers_common import (
    ECS_NAME,
    Ask,
    Body,
    bool_of,
    ecs_arn,
    epoch,
    int_of,
    may,
    next_token,
    only_tags,
    page_of,
    refuse_fields,
    require_containers,
    split_arn,
    text_of,
)
from app.cloud.compute.amazon_containers_defs import definition, definition_arn
from app.cloud.compute.amazon_containers_tasks import (
    cluster_for_run,
    refresh,
    start_task,
    stop_row,
    used_ports,
)
from app.cloud.compute.tables_amazon_containers import EcsCluster, EcsService, EcsTask

CREATE_KEYS = frozenset(
    {
        "cluster",
        "serviceName",
        "taskDefinition",
        "desiredCount",
        "schedulingStrategy",
        "deploymentController",
        "launchType",
        "tags",
        "enableECSManagedTags",
        "propagateTags",
        "enableExecuteCommand",
        "availabilityZoneRebalancing",
    }
)
UPDATE_KEYS = frozenset(
    {
        "cluster",
        "service",
        "desiredCount",
        "taskDefinition",
        "forceNewDeployment",
        "enableECSManagedTags",
        "enableExecuteCommand",
        "propagateTags",
    }
)
DELETE_KEYS = frozenset({"cluster", "service", "force"})
NOT_FOUND = "The service was not found."
MAX_DESCRIBED = 10
MAX_COUNT = 100


def _only_plain_choices(p: Any) -> None:
    """Choices that this machine serves only in their plain form. Anything else would be accepted
    and not kept."""
    if p.get("propagateTags") not in (None, "NONE"):
        raise Refused(
            "UnsupportedFeatureException", "Only propagateTags NONE is served on this machine."
        )
    if p.get("availabilityZoneRebalancing") not in (None, "DISABLED"):
        raise Refused(
            "UnsupportedFeatureException",
            "Only availability zone rebalancing DISABLED is served on this machine.",
        )
    if bool_of(p, "enableExecuteCommand") or bool_of(p, "enableECSManagedTags"):
        raise Refused(
            "UnsupportedFeatureException",
            "Execute command and ECS managed tags are not served on this machine.",
        )
    if p.get("launchType") not in (None, "EC2"):
        raise Refused(
            "UnsupportedFeatureException", "Only the EC2 launch type is served on this machine."
        )


def service_arn(ask: Ask, cluster: str, name: str) -> str:
    return ecs_arn(ask.settings, "service", f"{cluster}/{name}")


async def running_of(ask: Ask, cluster: str, name: str) -> list[EcsTask]:
    """The running tasks that a service started, oldest first."""
    rows = await ask.session.execute(
        select(EcsTask)
        .where(
            EcsTask.cluster_name == cluster,
            EcsTask.group_name == f"service:{name}",
            EcsTask.last == "RUNNING",
        )
        .order_by(EcsTask.created_at, EcsTask.id)
    )
    return list(rows.scalars())


async def service_row(ask: Ask, cluster: EcsCluster, name: str) -> EcsService | None:
    row = await ask.session.scalar(
        select(EcsService).where(EcsService.cluster_name == cluster.name, EcsService.name == name)
    )
    if row is None or not may(ask.caller, name):
        return None
    return row


def service_body(ask: Ask, row: EcsService, running: int) -> Body:
    arn = service_arn(ask, row.cluster_name, row.name)
    deployment = {
        "id": f"ecs-svc/{row.name}",
        "status": "PRIMARY",
        "taskDefinition": row.task_def_arn,
        "desiredCount": row.desired,
        "pendingCount": 0,
        "runningCount": running,
        "failedTasks": 0,
        "rolloutState": "COMPLETED",
        "launchType": "EC2",
    }
    return {
        "serviceArn": arn,
        "serviceName": row.name,
        "clusterArn": ecs_arn(ask.settings, "cluster", row.cluster_name),
        "status": row.status,
        "desiredCount": row.desired,
        "runningCount": running,
        "pendingCount": 0,
        "launchType": "EC2",
        "taskDefinition": row.task_def_arn,
        "deployments": [deployment],
        "deploymentConfiguration": {"maximumPercent": 100, "minimumHealthyPercent": 0},
        "deploymentController": {"type": "ECS"},
        "schedulingStrategy": "REPLICA",
        "events": [],
        "placementConstraints": [],
        "placementStrategy": [],
        "createdAt": epoch(row.created_at),
        "tags": list(row.tags),
        "enableECSManagedTags": False,
        "enableExecuteCommand": False,
        "propagateTags": "NONE",
        "availabilityZoneRebalancing": "DISABLED",
    }


async def reconcile(ask: Ask, cluster: EcsCluster, row: EcsService) -> int:
    """Brings the running tasks of a service to its count and its definition. Returns the running
    count.

    Without containers on, nothing is started or stopped, and the count is what the rows say.
    """
    running = await running_of(ask, cluster.name, row.name)
    if not ask.containers_on or row.status != "ACTIVE":
        return len(running)
    for task in running:
        await refresh(ask, task)
    live = await running_of(ask, cluster.name, row.name)
    kept: list[EcsTask] = []
    for task in live:
        if task.task_def_arn != row.task_def_arn:
            await stop_row(ask, task, "The service moved to a new task definition.")
        else:
            kept.append(task)
    for task in kept[row.desired :]:
        await stop_row(ask, task, "The service scaled in.")
    kept = kept[: row.desired]
    if len(kept) < row.desired:
        # The service keeps its own revision even after it is deregistered, as ECS does.
        taskdef = await definition(ask, row.task_def_arn)
        used = await used_ports(ask)
        for _ in range(row.desired - len(kept)):
            started = await start_task(
                ask,
                cluster,
                taskdef,
                {},
                started_by=f"ecs-svc/{row.name}",
                group=f"service:{row.name}",
                tags=[],
                token=None,
                used=used,
            )
            kept.append(started)
    await ask.session.flush()
    return len(kept)


async def _stop_all(ask: Ask, cluster: str, name: str, reason: str) -> None:
    for task in await running_of(ask, cluster, name):
        await stop_row(ask, task, reason)


def _name_of(ask: Ask, cluster: EcsCluster, ref: Any) -> str:
    """A service's name, or its ARN of this cluster. An ARN of another cluster is not found."""
    if not isinstance(ref, str) or not ref:
        raise Refused("InvalidParameterException", "A service is a name or its ARN.")
    kind, path = split_arn(ask.settings, ref)
    if kind is None:
        name = path
    elif kind == "service":
        cluster_part, _, name = path.partition("/")
        if cluster_part != cluster.name:
            raise Refused("ServiceNotFoundException", NOT_FOUND)
    else:
        raise Refused("ServiceNotFoundException", NOT_FOUND)
    if not ECS_NAME.fullmatch(name):
        raise Refused(
            "InvalidParameterException",
            "A service name is letters, digits, dashes and underscores.",
        )
    return name


async def _existing(ask: Ask, cluster: EcsCluster, ref: Any) -> EcsService:
    row = await service_row(ask, cluster, _name_of(ask, cluster, ref))
    if row is None or row.status != "ACTIVE":
        raise Refused("ServiceNotFoundException", NOT_FOUND)
    return row


async def create_service(ask: Ask) -> Body:
    require_containers(ask)
    p = ask.params
    refuse_fields(p, CREATE_KEYS)
    if p.get("schedulingStrategy", "REPLICA") != "REPLICA":
        raise Refused(
            "UnsupportedFeatureException",
            "Only the REPLICA scheduling strategy is served on this machine.",
        )
    _only_plain_choices(p)
    controller = p.get("deploymentController") or {"type": "ECS"}
    if not isinstance(controller, dict) or controller.get("type", "ECS") != "ECS":
        raise Refused(
            "UnsupportedFeatureException",
            "Only the ECS deployment controller is served on this machine.",
        )
    cluster = await cluster_for_run(ask, p.get("cluster"))
    name = text_of(p, "serviceName", 1, 255, required=True) or ""
    if not ECS_NAME.fullmatch(name):
        raise Refused(
            "InvalidParameterException",
            "A service name is letters, digits, dashes and underscores.",
        )
    if not may(ask.caller, name):
        raise Refused("AccessDeniedException", "This key may not use that service name.")
    taskdef = await definition(ask, text_of(p, "taskDefinition", required=True), active_only=True)
    desired = int_of(p, "desiredCount", 0, MAX_COUNT) or 0
    row = await ask.session.scalar(
        select(EcsService).where(EcsService.cluster_name == cluster.name, EcsService.name == name)
    )
    if row is not None and row.status == "ACTIVE":
        raise Refused(
            "InvalidParameterException",
            "A service with that name is already active in this cluster.",
        )
    if row is None:
        row = EcsService(
            cluster_name=cluster.name,
            name=name,
            key_id=ask.caller.key_id,
            created_at=ask.now,
            updated_at=ask.now,
        )
        ask.session.add(row)
    row.status = "ACTIVE"
    row.desired = desired
    row.task_def_arn = definition_arn(ask, taskdef)
    row.tags = tags_of(p.get("tags"))
    row.updated_at = ask.now
    await ask.session.flush()
    running = await reconcile(ask, cluster, row)
    return {"service": service_body(ask, row, running)}


async def describe_services(ask: Ask) -> Body:
    only_tags(ask.params)
    cluster = await active_cluster(ask, ask.params.get("cluster"))
    refs = ask.params.get("services")
    if not isinstance(refs, list) or not 1 <= len(refs) <= MAX_DESCRIBED:
        raise Refused(
            "InvalidParameterException", f"Describe up to {MAX_DESCRIBED} services at a time."
        )
    found: list[Body] = []
    failures: list[Body] = []
    for ref in refs:
        try:
            name = _name_of(ask, cluster, ref)
        except Refused:
            failures.append({"arn": str(ref), "reason": "MISSING"})
            continue
        row = await service_row(ask, cluster, name)
        if row is None:
            failures.append({"arn": service_arn(ask, cluster.name, name), "reason": "MISSING"})
            continue
        running = await reconcile(ask, cluster, row)
        found.append(service_body(ask, row, running))
    return {"services": found, "failures": failures}


async def update_service(ask: Ask) -> Body:
    require_containers(ask)
    p = ask.params
    refuse_fields(p, UPDATE_KEYS)
    _only_plain_choices(p)
    cluster = await active_cluster(ask, p.get("cluster"))
    row = await _existing(ask, cluster, text_of(p, "service", required=True))
    desired = int_of(p, "desiredCount", 0, MAX_COUNT)
    moved = False
    if p.get("taskDefinition") is not None:
        taskdef = await definition(ask, p["taskDefinition"], active_only=True)
        arn = definition_arn(ask, taskdef)
        moved = arn != row.task_def_arn
        row.task_def_arn = arn
    if desired is not None:
        row.desired = desired
    if bool_of(p, "forceNewDeployment") or moved:
        await _stop_all(ask, cluster.name, row.name, "The service is deploying a new task.")
    row.updated_at = ask.now
    await ask.session.flush()
    running = await reconcile(ask, cluster, row)
    return {"service": service_body(ask, row, running)}


async def delete_service(ask: Ask) -> Body:
    p = ask.params
    refuse_fields(p, DELETE_KEYS)
    cluster = await active_cluster(ask, p.get("cluster"))
    row = await _existing(ask, cluster, text_of(p, "service", required=True))
    running = await running_of(ask, cluster.name, row.name)
    if (row.desired or running) and not bool_of(p, "force"):
        raise Refused(
            "InvalidParameterException",
            "The service has tasks: set its desired count to 0, or delete it with force.",
        )
    if running:
        require_containers(ask)
        await _stop_all(ask, cluster.name, row.name, "The service was deleted.")
    row.status = "INACTIVE"
    row.desired = 0
    row.updated_at = ask.now
    await ask.session.flush()
    return {"service": service_body(ask, row, 0)}


async def list_services(ask: Ask) -> Body:
    cluster = await active_cluster(ask, ask.params.get("cluster"))
    if ask.params.get("launchType") not in (None, "EC2"):
        raise Refused(
            "UnsupportedFeatureException", "Only the EC2 launch type is served on this machine."
        )
    if ask.params.get("schedulingStrategy") not in (None, "REPLICA") or ask.params.get(
        "resourceManagementType"
    ) not in (None, "CUSTOMER"):
        raise Refused(
            "UnsupportedFeatureException",
            "Only the REPLICA strategy of customer-managed services is served on this machine.",
        )
    size, offset = page_of(ask.params)
    rows = await ask.session.execute(
        select(EcsService)
        .where(EcsService.cluster_name == cluster.name, EcsService.status == "ACTIVE")
        .order_by(EcsService.name)
    )
    mine = [row for row in rows.scalars() if may(ask.caller, row.name)]
    arns = [service_arn(ask, cluster.name, row.name) for row in mine[offset : offset + size]]
    return {"serviceArns": arns, "nextToken": next_token(offset, size, len(mine))}
