"""ECS task definitions: register, describe, deregister, list and delete.

A definition is a family with numbered revisions. Each revision is kept as the checked body
(see amazon_containers_spec.py), so the definition comes back as it was sent.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.compute.amazon_containers_clusters import tags_of
from app.cloud.compute.amazon_containers_common import (
    ECS_NAME,
    MAX_LISTED,
    Ask,
    Body,
    ecs_arn,
    epoch,
    may,
    next_token,
    only_tags,
    page_of,
    split_arn,
    text_of,
)
from app.cloud.compute.amazon_containers_spec import check_definition
from app.cloud.compute.tables_amazon_containers import EcsTaskDefinition

STATUSES = ("ACTIVE", "INACTIVE")
MISSING = "The specified task definition does not exist."


def parse_ref(ask: Ask, ref: Any) -> tuple[str, int | None]:
    """A family, a family with a revision, or a task definition's ARN of this machine."""
    if not isinstance(ref, str) or not ref:
        raise Refused(
            "InvalidParameterException",
            "A task definition is a family, a family:revision or its ARN.",
        )
    kind, path = split_arn(ask.settings, ref)
    if kind not in (None, "task-definition"):
        raise Refused("ClientException", MISSING)
    family, _, rev = path.partition(":")
    if not ECS_NAME.fullmatch(family) or (rev and not rev.isdigit()):
        raise Refused("ClientException", MISSING)
    return family, int(rev) if rev else None


async def definition(ask: Ask, ref: Any, *, active_only: bool = False) -> EcsTaskDefinition:
    """The revision a call names. Without a revision it is the newest ACTIVE one."""
    family, rev = parse_ref(ask, ref)
    if not may(ask.caller, family):
        raise Refused("ClientException", MISSING)
    query = select(EcsTaskDefinition).where(EcsTaskDefinition.family == family)
    if rev is not None:
        query = query.where(EcsTaskDefinition.revision == rev)
    else:
        query = query.where(EcsTaskDefinition.status == "ACTIVE")
    rows = list(
        (await ask.session.execute(query.order_by(EcsTaskDefinition.revision.desc()))).scalars()
    )
    if not rows or (active_only and rows[0].status != "ACTIVE"):
        raise Refused("ClientException", MISSING)
    return rows[0]


def definition_arn(ask: Ask, row: EcsTaskDefinition) -> str:
    return ecs_arn(ask.settings, "task-definition", f"{row.family}:{row.revision}")


def definition_body(ask: Ask, row: EcsTaskDefinition) -> Body:
    """The definition as Amazon describes it: the checked body plus its revision, status and
    times."""
    body = dict(row.body)
    body.update(
        {
            "taskDefinitionArn": definition_arn(ask, row),
            "revision": row.revision,
            "status": row.status,
            "volumes": [],
            "placementConstraints": [],
            "requiresAttributes": [],
            "compatibilities": ["EC2"],
            "registeredAt": epoch(row.registered_at),
        }
    )
    if row.deregistered_at is not None:
        body["deregisteredAt"] = epoch(row.deregistered_at)
    return body


async def _next_revision(ask: Ask, family: str) -> int:
    top = await ask.session.scalar(
        select(EcsTaskDefinition.revision)
        .where(EcsTaskDefinition.family == family)
        .order_by(EcsTaskDefinition.revision.desc())
        .limit(1)
    )
    return int(top or 0) + 1


async def register_task_definition(ask: Ask) -> Body:
    body = check_definition(ask.params)
    family = str(body["family"])
    if not may(ask.caller, family):
        raise Refused("AccessDeniedException", "This key may not use that family name.")
    tags = tags_of(ask.params.get("tags"))
    row = EcsTaskDefinition(
        family=family,
        revision=await _next_revision(ask, family),
        status="ACTIVE",
        body=body,
        tags=tags,
        key_id=ask.caller.key_id,
        registered_at=ask.now,
    )
    ask.session.add(row)
    await ask.session.flush()
    return {"taskDefinition": definition_body(ask, row), "tags": tags}


async def describe_task_definition(ask: Ask) -> Body:
    only_tags(ask.params)
    row = await definition(ask, text_of(ask.params, "taskDefinition", required=True))
    tags = list(row.tags) if "TAGS" in (ask.params.get("include") or []) else []
    return {"taskDefinition": definition_body(ask, row), "tags": tags}


async def deregister_task_definition(ask: Ask) -> Body:
    row = await definition(
        ask, text_of(ask.params, "taskDefinition", required=True), active_only=True
    )
    row.status = "INACTIVE"
    row.deregistered_at = ask.now
    await ask.session.flush()
    return {"taskDefinition": definition_body(ask, row)}


async def _rows(ask: Ask, status: str, prefix: str | None) -> list[EcsTaskDefinition]:
    query = select(EcsTaskDefinition).where(EcsTaskDefinition.status == status)
    rows = (
        await ask.session.execute(
            query.order_by(EcsTaskDefinition.family, EcsTaskDefinition.revision)
        )
    ).scalars()
    return [
        row
        for row in rows
        if may(ask.caller, row.family) and (prefix is None or row.family.startswith(prefix))
    ]


def _status(raw: Any) -> str:
    status = raw or "ACTIVE"
    if status not in STATUSES:
        raise Refused("InvalidParameterException", "status must be ACTIVE or INACTIVE.")
    return str(status)


async def list_task_definitions(ask: Ask) -> Body:
    size, offset = page_of(ask.params)
    prefix = text_of(ask.params, "familyPrefix", 1, 255)
    rows = await _rows(ask, _status(ask.params.get("status")), prefix)
    if ask.params.get("sort") == "DESC":
        rows.reverse()
    arns = [definition_arn(ask, row) for row in rows[offset : offset + size]]
    return {"taskDefinitionArns": arns, "nextToken": next_token(offset, size, len(rows))}


async def list_task_definition_families(ask: Ask) -> Body:
    size, offset = page_of(ask.params)
    prefix = text_of(ask.params, "familyPrefix", 1, 255)
    rows = await _rows(ask, _status(ask.params.get("status")), prefix)
    families = sorted({row.family for row in rows})
    return {
        "families": families[offset : offset + size],
        "nextToken": next_token(offset, size, len(families)),
    }


async def delete_task_definitions(ask: Ask) -> Body:
    refs = ask.params.get("taskDefinitions")
    if not isinstance(refs, list) or not 1 <= len(refs) <= MAX_LISTED:
        raise Refused(
            "InvalidParameterException", f"Delete up to {MAX_LISTED} task definitions at a time."
        )
    gone: list[Body] = []
    failures: list[Body] = []
    for ref in refs:
        try:
            row = await definition(ask, ref)
        except Refused:
            failures.append({"arn": str(ref), "reason": "MISSING"})
            continue
        if row.status == "ACTIVE":
            failures.append(
                {
                    "arn": definition_arn(ask, row),
                    "reason": "The task definition is ACTIVE: deregister it first.",
                }
            )
            continue
        body = definition_body(ask, row)
        body["status"] = "DELETE_IN_PROGRESS"
        body["deleteRequestedAt"] = epoch(ask.now)
        gone.append(body)
        await ask.session.delete(row)
    await ask.session.flush()
    return {"taskDefinitions": gone, "failures": failures}
