"""Build definitions of Azure Pipelines: create, get, list, update and delete.

A key sees and changes only the definitions whose names begin with its function prefix. A key with
no
prefix sees none. The definition is checked when it is kept (azure_pipelines_json.check_definition).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select, func, select

from app.cloud.call import Refused
from app.cloud.compute import azure_pipelines_json as j
from app.cloud.compute.access import may_use
from app.cloud.compute.azure_pipelines_json import Ask
from app.cloud.compute.tables_azure_pipelines import AzurePipelineBuild, AzurePipelineDefinition

DEFAULT_TOP = 100
MAX_TOP = 1000
TAKEN = "A definition with that name already exists in this project."
OTHER_KEY = "This key may not use a definition with that name."
BUILDS_RUNNING = "A definition with builds still running cannot be deleted: wait for them to end."


def denied(message: str) -> Refused:
    return Refused("UnauthorizedRequestException", message, 403)


def _scoped(ask: Ask) -> Select[AzurePipelineDefinition]:
    return select(AzurePipelineDefinition).where(
        AzurePipelineDefinition.organization == ask.organization,
        AzurePipelineDefinition.project == ask.project,
    )


async def definition_row(ask: Ask, definition_id: int) -> AzurePipelineDefinition:
    """A definition of this project, by its ID. Another key's definition is reported as not
    found."""
    row = (
        await ask.session.execute(_scoped(ask).where(AzurePipelineDefinition.id == definition_id))
    ).scalar_one_or_none()
    if row is None or not may_use(ask.prefix, row.name):
        raise j.missing("The definition")
    return row


def _check_name(ask: Ask, name: str) -> None:
    if not may_use(ask.prefix, name):
        raise denied(OTHER_KEY)


async def create(ask: Ask) -> dict[str, Any]:
    body = j.check_definition(ask.body, ask.settings)
    _check_name(ask, body["name"])
    count = await ask.session.execute(
        select(func.count())
        .select_from(AzurePipelineDefinition)
        .where(
            AzurePipelineDefinition.organization == ask.organization,
            AzurePipelineDefinition.project == ask.project,
        )
    )
    if int(count.scalar_one()) >= ask.settings.azure_pipelines_max_definitions:
        raise j.bad("This project has as many definitions as this machine keeps: delete one first.")
    taken = await ask.session.execute(
        _scoped(ask).where(AzurePipelineDefinition.name == body["name"])
    )
    if taken.scalar_one_or_none() is not None:
        raise Refused("ValidationException", TAKEN, 409)
    row = AzurePipelineDefinition(
        organization=ask.organization,
        project=ask.project,
        name=body["name"],
        revision=1,
        body=body,
        build_count=0,
        created_at=ask.now,
        updated_at=ask.now,
    )
    ask.session.add(row)
    await ask.session.flush()
    return j.definition_json(row, ask.app)


async def get(ask: Ask, definition_id: int) -> dict[str, Any]:
    row = await definition_row(ask, definition_id)
    return j.definition_json(row, ask.app)


def _filters(ask: Ask) -> tuple[int, list[int] | None, str | None]:
    """The page size, the IDs asked for, and the name asked for. A bad number is a refusal, not a
    default."""
    try:
        top = min(int(ask.query.get("$top") or ask.query.get("top") or DEFAULT_TOP), MAX_TOP)
    except ValueError:
        raise j.bad("$top is a whole number.") from None
    ids_text = ask.query.get("definitionIds")
    try:
        ids = [int(part) for part in ids_text.split(",")] if ids_text else None
    except ValueError:
        raise j.bad("definitionIds is a list of whole numbers.") from None
    return max(top, 1), ids, ask.query.get("name")


async def list_(ask: Ask) -> dict[str, Any]:
    top, ids, name = _filters(ask)
    if ask.prefix is None:
        return {"count": 0, "value": []}
    query = _scoped(ask).where(AzurePipelineDefinition.name.startswith(ask.prefix))
    if ids is not None:
        query = query.where(AzurePipelineDefinition.id.in_(ids))
    if name:
        query = query.where(AzurePipelineDefinition.name == name)
    rows = (
        (await ask.session.execute(query.order_by(AzurePipelineDefinition.id).limit(top)))
        .scalars()
        .all()
    )
    return {"count": len(rows), "value": [j.definition_reference(row, ask.app) for row in rows]}


async def update(ask: Ask, definition_id: int) -> dict[str, Any]:
    row = await definition_row(ask, definition_id)
    body = j.check_definition(ask.body, ask.settings)
    _check_name(ask, body["name"])
    if body["name"] != row.name:
        taken = await ask.session.execute(
            _scoped(ask).where(AzurePipelineDefinition.name == body["name"])
        )
        if taken.scalar_one_or_none() is not None:
            raise Refused("ValidationException", TAKEN, 409)
    row.name = body["name"]
    row.body = body
    row.revision = row.revision + 1
    row.updated_at = ask.now
    await ask.session.flush()
    return j.definition_json(row, ask.app)


async def delete(ask: Ask, definition_id: int) -> None:
    row = await definition_row(ask, definition_id)
    running = await ask.session.execute(
        select(func.count())
        .select_from(AzurePipelineBuild)
        .where(AzurePipelineBuild.definition_id == row.id, AzurePipelineBuild.status != "completed")
    )
    if int(running.scalar_one()) > 0:
        raise j.bad(BUILDS_RUNNING)
    await ask.session.delete(row)
    await ask.session.flush()
