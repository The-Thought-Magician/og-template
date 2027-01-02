"""Tags of ECS clusters, services, tasks and task definitions. Other resources are not found
here."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.compute.amazon_containers_clusters import MAX_TAGS, find_cluster, tags_of
from app.cloud.compute.amazon_containers_common import Ask, Body, may, split_arn
from app.cloud.compute.tables_amazon_containers import EcsService, EcsTask, EcsTaskDefinition

NOT_HERE = "That resource is not one this machine has."


async def _row(ask: Ask, arn: Any) -> Any:
    """The row an ARN of this machine names, if the key may use it. Anything else is not found."""
    if not isinstance(arn, str) or not arn:
        raise Refused("InvalidParameterException", "A resource is named by its ARN.")
    kind, path = split_arn(ask.settings, arn)
    if kind == "cluster":
        row = await find_cluster(ask, path)
        if row is not None and row.status == "ACTIVE" and may(ask.caller, path):
            return row
    elif kind == "service":
        cluster, _, name = path.partition("/")
        row = await ask.session.scalar(
            select(EcsService).where(EcsService.cluster_name == cluster, EcsService.name == name)
        )
        if row is not None and row.status == "ACTIVE" and may(ask.caller, name):
            return row
    elif kind == "task":
        cluster, _, task_id = path.partition("/")
        row = await ask.session.get(EcsTask, task_id)
        if (
            row is not None
            and row.cluster_name == cluster
            and row.last == "RUNNING"
            and may(ask.caller, cluster)
        ):
            return row
    elif kind == "task-definition":
        family, _, rev = path.partition(":")
        if rev.isdigit():
            row = await ask.session.scalar(
                select(EcsTaskDefinition).where(
                    EcsTaskDefinition.family == family, EcsTaskDefinition.revision == int(rev)
                )
            )
            if row is not None and may(ask.caller, family):
                return row
    raise Refused("ResourceNotFoundException", NOT_HERE)


def _merged(current: list[dict[str, str]], new: list[dict[str, str]]) -> list[dict[str, str]]:
    """New tags replace the values of old keys, and add the rest. The total is capped."""
    by_key = {tag["key"]: tag["value"] for tag in current}
    by_key.update({tag["key"]: tag["value"] for tag in new})
    if len(by_key) > MAX_TAGS:
        raise Refused("LimitExceededException", f"A resource holds {MAX_TAGS} tags at most.")
    return [{"key": key, "value": value} for key, value in by_key.items()]


def _store(row: Any, tags: list[dict[str, str]]) -> None:
    row.tags = tags


async def tag_resource(ask: Ask) -> Body:
    row = await _row(ask, ask.params.get("resourceArn"))
    new = tags_of(ask.params.get("tags"))
    _store(row, _merged(list(row.tags), new))
    await ask.session.flush()
    return {}


async def untag_resource(ask: Ask) -> Body:
    row = await _row(ask, ask.params.get("resourceArn"))
    keys = ask.params.get("tagKeys")
    if (
        not isinstance(keys, list)
        or not 1 <= len(keys) <= MAX_TAGS
        or not all(isinstance(k, str) for k in keys)
    ):
        raise Refused("InvalidParameterException", f"tagKeys is a list of 1 to {MAX_TAGS} keys.")
    _store(row, [tag for tag in row.tags if tag["key"] not in set(keys)])
    await ask.session.flush()
    return {}


async def list_tags_for_resource(ask: Ask) -> Body:
    row = await _row(ask, ask.params.get("resourceArn"))
    return {"tags": list(row.tags)}
