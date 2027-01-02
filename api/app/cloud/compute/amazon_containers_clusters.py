"""ECS clusters: create, describe, list and delete. A cluster is a name for our tasks and services.

A cluster is named, and a key may use only the names under its prefix. Creating a name that is
already active returns that cluster, as ECS does. Deleting leaves an INACTIVE row, so the name
can be made again later.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select

from app.cloud.call import Refused
from app.cloud.compute.amazon_containers_common import (
    DEFAULT_CLUSTER,
    ECS_NAME,
    MAX_LISTED,
    Ask,
    Body,
    ecs_arn,
    may,
    next_token,
    only_tags,
    page_of,
    refuse_fields,
    refuse_set,
    split_arn,
    text_of,
)
from app.cloud.compute.tables_amazon_containers import EcsCluster, EcsService, EcsTask

MAX_TAGS = 50
CLUSTER_KEYS = frozenset(
    {
        "clusterName",
        "tags",
        "settings",
        "configuration",
        "capacityProviders",
        "defaultCapacityProviderStrategy",
        "serviceConnectDefaults",
    }
)
CLUSTER_WHY = (
    "cluster settings, capacity providers and Service Connect defaults need services "
    "this machine does not have."
)


def cluster_name(ask: Ask, value: Any) -> str:
    """A cluster name, or a cluster's ARN of this machine. Anything else is refused before the
    database."""
    kind, path = split_arn(
        ask.settings, value if isinstance(value, str) and value else DEFAULT_CLUSTER
    )
    if kind not in (None, "cluster") or not ECS_NAME.fullmatch(path):
        raise Refused(
            "InvalidParameterException",
            "A cluster name is letters, digits, dashes and underscores.",
        )
    return path


async def find_cluster(ask: Ask, name: str) -> EcsCluster | None:
    found = await ask.session.execute(select(EcsCluster).where(EcsCluster.name == name))
    return found.scalar_one_or_none()


async def active_cluster(ask: Ask, value: Any) -> EcsCluster:
    """The cluster a call names, if it is active and the key may use its name. Otherwise it is not
    found."""
    name = cluster_name(ask, value)
    row = await find_cluster(ask, name)
    if row is None or row.status != "ACTIVE" or not may(ask.caller, name):
        raise Refused("ClusterNotFoundException", "The cluster was not found.")
    return row


def tags_of(raw: Any, limit: int = MAX_TAGS) -> list[dict[str, str]]:
    """Tags as {key, value}. A key is 1 to 128 characters, a value 0 to 256."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > limit:
        raise Refused("InvalidParameterException", f"A list of tags holds {limit} tags at most.")
    out: list[dict[str, str]] = []
    for tag in raw:
        if (
            not isinstance(tag, dict)
            or not isinstance(tag.get("key"), str)
            or not 1 <= len(tag["key"]) <= 128
        ):
            raise Refused("InvalidParameterException", "A tag needs a key of 1 to 128 characters.")
        value = tag.get("value", "")
        if not isinstance(value, str) or len(value) > 256:
            raise Refused(
                "InvalidParameterException", "A tag value is text of 256 characters at most."
            )
        out.append({"key": tag["key"], "value": value})
    return out


async def counts(ask: Ask, name: str) -> tuple[int, int]:
    """Running tasks, and ACTIVE services, of one cluster."""
    tasks = await ask.session.scalar(
        select(func.count())
        .select_from(EcsTask)
        .where(EcsTask.cluster_name == name, EcsTask.last == "RUNNING")
    )
    services = await ask.session.scalar(
        select(func.count())
        .select_from(EcsService)
        .where(EcsService.cluster_name == name, EcsService.status == "ACTIVE")
    )
    return int(tasks or 0), int(services or 0)


async def cluster_body(ask: Ask, row: EcsCluster) -> Body:
    running, services = await counts(ask, row.name)
    return {
        "clusterArn": ecs_arn(ask.settings, "cluster", row.name),
        "clusterName": row.name,
        "status": row.status,
        "registeredContainerInstancesCount": 0,
        "runningTasksCount": running,
        "pendingTasksCount": 0,
        "activeServicesCount": services,
        "statistics": [],
        "tags": list(row.tags),
        "settings": [],
        "capacityProviders": [],
        "attachments": [],
    }


async def create_cluster(ask: Ask) -> Body:
    p = ask.params
    refuse_fields(p, CLUSTER_KEYS)
    refuse_set(
        p,
        (
            "settings",
            "configuration",
            "capacityProviders",
            "defaultCapacityProviderStrategy",
            "serviceConnectDefaults",
        ),
        CLUSTER_WHY,
    )
    name = cluster_name(ask, text_of(p, "clusterName", 1, 255) or DEFAULT_CLUSTER)
    if not may(ask.caller, name):
        raise Refused("AccessDeniedException", "This key may not use that cluster name.")
    row = await find_cluster(ask, name)
    if row is None:
        row = EcsCluster(
            name=name, key_id=ask.caller.key_id, status="ACTIVE", tags=tags_of(p.get("tags"))
        )
        ask.session.add(row)
    elif row.status != "ACTIVE":
        row.status = "ACTIVE"
        row.tags = tags_of(p.get("tags"))
    await ask.session.flush()
    return {"cluster": await cluster_body(ask, row)}


async def describe_clusters(ask: Ask) -> Body:
    only_tags(ask.params)
    refs = ask.params.get("clusters") or []
    if not isinstance(refs, list) or not 1 <= len(refs) <= MAX_LISTED:
        raise Refused(
            "InvalidParameterException", f"Describe up to {MAX_LISTED} clusters at a time."
        )
    found: list[Body] = []
    failures: list[Body] = []
    for ref in refs:
        try:
            row = await active_cluster(ask, ref)
        except Refused:
            failures.append(
                {"arn": ecs_arn(ask.settings, "cluster", str(ref)), "reason": "MISSING"}
            )
            continue
        found.append(await cluster_body(ask, row))
    return {"clusters": found, "failures": failures}


async def list_clusters(ask: Ask) -> Body:
    size, offset = page_of(ask.params)
    rows = await ask.session.execute(
        select(EcsCluster).where(EcsCluster.status == "ACTIVE").order_by(EcsCluster.name)
    )
    mine = [row for row in rows.scalars() if may(ask.caller, row.name)]
    arns = [ecs_arn(ask.settings, "cluster", row.name) for row in mine[offset : offset + size]]
    return {"clusterArns": arns, "nextToken": next_token(offset, size, len(mine))}


async def delete_cluster(ask: Ask) -> Body:
    ref = text_of(ask.params, "cluster", required=True)
    row = await active_cluster(ask, ref)
    running, services = await counts(ask, row.name)
    if services:
        raise Refused(
            "ClusterContainsServicesException", "The cluster still has services: delete them first."
        )
    if running:
        raise Refused(
            "ClusterContainsTasksException", "The cluster still has running tasks: stop them first."
        )
    row.status = "INACTIVE"
    await ask.session.flush()
    return {"cluster": await cluster_body(ask, row)}
