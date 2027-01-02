"""OCI DevOps projects, build pipelines and build stages: create, get, list, update and delete.

A key sees and changes only the objects whose display names begin with its function prefix. A
project
holds pipelines and a pipeline holds stages; a project with pipelines is not deleted, and a
pipeline's
stages go with it. Each name and each tag is checked before it is kept.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, overload

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.call import Refused
from app.cloud.compute.access import may_use
from app.cloud.compute.tables_oracle_devops import OciBuildPipeline, OciBuildStage, OciDevopsProject

NAME_MAX = 255
DESCRIPTION_MAX = 400
ITEMS_MAX = 50
STAGE_KEYS = frozenset(
    {
        "displayName",
        "description",
        "buildPipelineId",
        "buildPipelineStageType",
        "buildPipelineStagePredecessorCollection",
        "freeformTags",
        "definedTags",
        "image",
        "buildSpecFile",
        "stageExecutionTimeoutInSeconds",
        "buildSourceCollection",
        "primaryBuildSource",
        "buildRunnerShapeConfig",
        "privateAccessConfig",
    }
)
STAGE_TYPE = "BUILD"
NO_NOTIFY = "Notifications are not sent from this machine: leave the notification setting out."
NOT_FOUND = "The object does not exist, or you are not authorized to access it."
FULL = "This machine keeps as many of these as it is set to: delete one first."


@dataclass
class Ctx:
    """One call: the transaction, the time, the key's prefix, and the parsed body and query."""

    session: AsyncSession
    now: datetime
    prefix: str | None
    body: dict[str, Any]
    query: dict[str, str]
    request_id: str
    limits: Any


def bad(message: str) -> Refused:
    return Refused("InvalidParameter", message, 400)


def later(message: str) -> Refused:
    return Refused("NotSupported", message, 400)


def missing() -> Refused:
    return Refused("NotAuthorizedOrNotFound", NOT_FOUND, 404)


def denied() -> Refused:
    return Refused("NotAuthorized", "This key may not use that name.", 403)


def stamp(when: datetime | None) -> str | None:
    if when is None:
        return None
    return when.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def reply(request_id: str, body: object, status: int = 200) -> Response:
    """A JSON answer with the request id, as OCI sends it."""
    return Response(
        json.dumps(body),
        status,
        headers={"opc-request-id": request_id},
        media_type="application/json",
    )


@overload
def _text(value: Any, what: str, high: int, *, required: Literal[True] = True) -> str: ...


@overload
def _text(value: Any, what: str, high: int, *, required: Literal[False]) -> str | None: ...


def _text(value: Any, what: str, high: int, *, required: bool = True) -> str | None:
    """Text of 1 to `high` characters. An optional text may also be left out or be empty."""
    if not required and value in (None, ""):
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= high or "\x00" in value:
        raise bad(f"{what} is text of 1 to {high} characters.")
    return value


def _tags(value: Any, what: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 64:
        raise bad(f"{what} is an object of up to 64 names.")
    return value


def _new(kind: str) -> str:
    return f"ocid1.{kind}.oc1..{uuid.uuid4().hex}"


def _check_name(ctx: Ctx, name: str) -> None:
    if not may_use(ctx.prefix, name):
        raise denied()


def _ensure_prefix(ctx: Ctx) -> None:
    """A key with no prefix may use no object at all, so nothing is listed or made for it."""
    if ctx.prefix is None:
        raise missing()


# Projects


def project_json(row: OciDevopsProject) -> dict[str, Any]:
    return {
        "id": row.ocid,
        "name": row.name,
        "description": row.description,
        "compartmentId": row.compartment_id,
        "namespace": row.namespace,
        "timeCreated": stamp(row.created_at),
        "timeUpdated": stamp(row.updated_at),
        "lifecycleState": "ACTIVE",
        "freeformTags": row.tags,
        "definedTags": row.defined_tags,
        "systemTags": {},
    }


async def _project(ctx: Ctx, ocid: str) -> OciDevopsProject:
    _ensure_prefix(ctx)
    row = await ctx.session.get(OciDevopsProject, ocid)
    if row is None or not may_use(ctx.prefix, row.name):
        raise missing()
    return row


async def _project_name_free(
    ctx: Ctx, compartment: str, name: str, ignore: str | None = None
) -> None:
    query = select(OciDevopsProject.ocid).where(
        OciDevopsProject.compartment_id == compartment, OciDevopsProject.name == name
    )
    found = (
        (await ctx.session.execute(query)).scalars().first()
    )  # a race can leave two; either one is a clash
    if found is not None and found != ignore:
        raise Refused(
            "Conflict", "A DevOps project with that name already exists in this compartment.", 409
        )


async def create_project(ctx: Ctx) -> dict[str, Any]:
    _ensure_prefix(ctx)
    body = ctx.body
    if body.get("notificationConfig"):
        raise later(NO_NOTIFY)
    name = _text(body.get("name"), "The name", NAME_MAX)
    compartment = _text(body.get("compartmentId"), "The compartment", 255)
    _check_name(ctx, name)
    count = await ctx.session.execute(select(func.count()).select_from(OciDevopsProject))
    if int(count.scalar_one()) >= ctx.limits.oracle_devops_max_projects:
        raise Refused("LimitExceeded", FULL, 400)
    await _project_name_free(ctx, compartment, name)
    row = OciDevopsProject(
        ocid=_new("devopsproject"),
        compartment_id=compartment,
        name=name,
        description=_text(
            body.get("description", ""), "The description", DESCRIPTION_MAX, required=False
        )
        or "",
        namespace=uuid.uuid4().hex[:16],
        tags=_tags(body.get("freeformTags"), "freeformTags"),
        defined_tags=_tags(body.get("definedTags"), "definedTags"),
        created_at=ctx.now,
        updated_at=ctx.now,
    )
    ctx.session.add(row)
    await ctx.session.flush()
    return project_json(row)


async def get_project(ctx: Ctx, ocid: str) -> dict[str, Any]:
    return project_json(await _project(ctx, ocid))


async def list_projects(ctx: Ctx) -> list[dict[str, Any]]:
    compartment = ctx.query.get("compartmentId")
    if not compartment or ctx.prefix is None:
        return []
    # autoescape: a prefix's % and _ are plain text, not LIKE wildcards, so the query keeps to the
    # prefix.
    query = select(OciDevopsProject).where(
        OciDevopsProject.compartment_id == compartment,
        OciDevopsProject.name.startswith(ctx.prefix, autoescape=True),
    )
    rows = (
        (await ctx.session.execute(query.order_by(OciDevopsProject.name).limit(_limit(ctx))))
        .scalars()
        .all()
    )
    return [project_json(row) for row in rows if may_use(ctx.prefix, row.name)]


def _limit(ctx: Ctx) -> int:
    try:
        return min(max(int(ctx.query.get("limit", "100")), 1), 1000)
    except ValueError:
        raise bad("limit is a whole number.") from None


async def update_project(ctx: Ctx, ocid: str) -> dict[str, Any]:
    row = await _project(ctx, ocid)
    body = ctx.body
    if body.get("notificationConfig"):
        raise later(NO_NOTIFY)
    if body.get("name") is not None:
        name = _text(body["name"], "The name", NAME_MAX)
        _check_name(ctx, name)
        await _project_name_free(ctx, row.compartment_id, name, ignore=row.ocid)
        row.name = name
    if "description" in body:
        row.description = (
            _text(body["description"], "The description", DESCRIPTION_MAX, required=False) or ""
        )
    if "freeformTags" in body:
        row.tags = _tags(body["freeformTags"], "freeformTags")
    if "definedTags" in body:
        row.defined_tags = _tags(body["definedTags"], "definedTags")
    row.updated_at = ctx.now
    await ctx.session.flush()
    return project_json(row)


async def delete_project(ctx: Ctx, ocid: str) -> None:
    row = await _project(ctx, ocid)
    pipelines = await ctx.session.execute(
        select(func.count())
        .select_from(OciBuildPipeline)
        .where(OciBuildPipeline.project_ocid == row.ocid)
    )
    if int(pipelines.scalar_one()) > 0:
        raise Refused(
            "Conflict", "The DevOps project still has build pipelines: delete them first.", 409
        )
    await ctx.session.delete(row)
    await ctx.session.flush()


# Build pipelines


def pipeline_json(row: OciBuildPipeline, compartment: str) -> dict[str, Any]:
    return {
        "id": row.ocid,
        "displayName": row.display_name,
        "description": row.description,
        "projectId": row.project_ocid,
        "compartmentId": compartment,
        "buildPipelineParameters": {"items": row.parameters},
        "timeCreated": stamp(row.created_at),
        "timeUpdated": stamp(row.updated_at),
        "lifecycleState": "ACTIVE",
        "freeformTags": row.tags,
        "definedTags": row.defined_tags,
        "systemTags": {},
    }


def _parameters(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    items = value.get("items") if isinstance(value, dict) else None
    if not isinstance(items, list) or len(items) > ITEMS_MAX:
        raise bad(f"buildPipelineParameters holds a list of up to {ITEMS_MAX} items.")
    out = []
    for item in items:
        if not isinstance(item, dict):
            raise bad("Each parameter is an object with a name.")
        out.append(
            {
                "name": _text(item.get("name"), "A parameter's name", 255),
                "defaultValue": _text(
                    item.get("defaultValue", ""),
                    "A parameter's default value",
                    4096,
                    required=False,
                )
                or "",
                "description": _text(
                    item.get("description", ""),
                    "A parameter's description",
                    DESCRIPTION_MAX,
                    required=False,
                )
                or "",
            }
        )
    return out


async def _pipeline(ctx: Ctx, ocid: str) -> OciBuildPipeline:
    _ensure_prefix(ctx)
    row = await ctx.session.get(OciBuildPipeline, ocid)
    if row is None or not may_use(ctx.prefix, row.display_name):
        raise missing()
    return row


async def _compartment_of(ctx: Ctx, project_ocid: str) -> str:
    project = await ctx.session.get(OciDevopsProject, project_ocid)
    return project.compartment_id if project is not None else ""


async def create_pipeline(ctx: Ctx) -> dict[str, Any]:
    _ensure_prefix(ctx)
    body = ctx.body
    name = _text(body.get("displayName"), "The display name", NAME_MAX)
    _check_name(ctx, name)
    project = await _project(ctx, _text(body.get("projectId"), "The project", 255))
    count = await ctx.session.execute(select(func.count()).select_from(OciBuildPipeline))
    if int(count.scalar_one()) >= ctx.limits.oracle_devops_max_pipelines:
        raise Refused("LimitExceeded", FULL, 400)
    row = OciBuildPipeline(
        ocid=_new("devopsbuildpipeline"),
        project_ocid=project.ocid,
        display_name=name,
        description=_text(
            body.get("description", ""), "The description", DESCRIPTION_MAX, required=False
        )
        or "",
        parameters=_parameters(body.get("buildPipelineParameters")),
        tags=_tags(body.get("freeformTags"), "freeformTags"),
        defined_tags=_tags(body.get("definedTags"), "definedTags"),
        created_at=ctx.now,
        updated_at=ctx.now,
    )
    ctx.session.add(row)
    await ctx.session.flush()
    return pipeline_json(row, project.compartment_id)


async def get_pipeline(ctx: Ctx, ocid: str) -> dict[str, Any]:
    row = await _pipeline(ctx, ocid)
    return pipeline_json(row, await _compartment_of(ctx, row.project_ocid))


async def list_pipelines(ctx: Ctx) -> list[dict[str, Any]]:
    project_ocid = ctx.query.get("projectId")
    if not project_ocid or ctx.prefix is None:
        return []
    query = select(OciBuildPipeline).where(
        OciBuildPipeline.project_ocid == project_ocid,
        OciBuildPipeline.display_name.startswith(ctx.prefix, autoescape=True),
    )
    rows = (
        (
            await ctx.session.execute(
                query.order_by(OciBuildPipeline.display_name).limit(_limit(ctx))
            )
        )
        .scalars()
        .all()
    )
    compartment = await _compartment_of(ctx, project_ocid)
    return [
        pipeline_json(row, compartment) for row in rows if may_use(ctx.prefix, row.display_name)
    ]


async def update_pipeline(ctx: Ctx, ocid: str) -> dict[str, Any]:
    row = await _pipeline(ctx, ocid)
    body = ctx.body
    if body.get("displayName") is not None:
        name = _text(body["displayName"], "The display name", NAME_MAX)
        _check_name(ctx, name)
        row.display_name = name
    if "description" in body:
        row.description = (
            _text(body["description"], "The description", DESCRIPTION_MAX, required=False) or ""
        )
    if "buildPipelineParameters" in body:
        row.parameters = _parameters(body["buildPipelineParameters"])
    if "freeformTags" in body:
        row.tags = _tags(body["freeformTags"], "freeformTags")
    row.updated_at = ctx.now
    await ctx.session.flush()
    return pipeline_json(row, await _compartment_of(ctx, row.project_ocid))


async def delete_pipeline(ctx: Ctx, ocid: str) -> None:
    row = await _pipeline(ctx, ocid)
    await ctx.session.delete(row)
    await ctx.session.flush()


# Build stages


def stage_json(row: OciBuildStage, pipeline: OciBuildPipeline, compartment: str) -> dict[str, Any]:
    return {
        **row.body,
        "id": row.ocid,
        "displayName": row.display_name,
        "description": row.description,
        "buildPipelineId": pipeline.ocid,
        "projectId": pipeline.project_ocid,
        "compartmentId": compartment,
        "buildPipelineStageType": row.stage_type,
        "timeCreated": stamp(row.created_at),
        "timeUpdated": stamp(row.updated_at),
        "lifecycleState": "ACTIVE",
        "freeformTags": row.tags,
        "definedTags": row.defined_tags,
        "systemTags": {},
    }


def _stage_body(body: dict[str, Any]) -> dict[str, Any]:
    for key in body:
        if key not in STAGE_KEYS:
            raise later(f"The stage field {key} is not read on this machine.")
    if body.get("buildPipelineStageType", STAGE_TYPE) != STAGE_TYPE:
        raise later(
            "Only BUILD stages are kept on this machine: the other stage types are not run here."
        )
    image = body.get("image")
    spec = body.get("buildSpecFile")
    if image is not None:
        _text(image, "The image", 255)
    if spec is not None:
        _text(spec, "The build spec file", 512)
    seconds = body.get("stageExecutionTimeoutInSeconds", 3600)
    if not isinstance(seconds, int) or not 60 <= seconds <= 36000:
        raise bad("stageExecutionTimeoutInSeconds is from 60 to 36000.")
    return {
        key: value
        for key, value in body.items()
        if key
        not in (
            "freeformTags",
            "definedTags",
            "displayName",
            "description",
            "buildPipelineId",
            "buildPipelineStageType",
        )
    }


async def _stage(ctx: Ctx, ocid: str) -> tuple[OciBuildStage, OciBuildPipeline]:
    _ensure_prefix(ctx)
    # A stage always has its pipeline (the foreign key cascades), so an inner join finds both.
    found = (
        await ctx.session.execute(
            select(OciBuildStage, OciBuildPipeline)
            .join(OciBuildPipeline, OciBuildPipeline.ocid == OciBuildStage.pipeline_ocid)
            .where(OciBuildStage.ocid == ocid)
        )
    ).first()
    if found is None:
        raise missing()
    row, pipeline = found
    if not may_use(ctx.prefix, row.display_name):
        raise missing()
    return row, pipeline


async def create_stage(ctx: Ctx) -> dict[str, Any]:
    _ensure_prefix(ctx)
    body = ctx.body
    name = _text(body.get("displayName"), "The display name", NAME_MAX)
    _check_name(ctx, name)
    pipeline = await _pipeline(ctx, _text(body.get("buildPipelineId"), "The build pipeline", 255))
    count = await ctx.session.execute(select(func.count()).select_from(OciBuildStage))
    if int(count.scalar_one()) >= ctx.limits.oracle_devops_max_stages:
        raise Refused("LimitExceeded", FULL, 400)
    row = OciBuildStage(
        ocid=_new("devopsbuildpipelinestage"),
        pipeline_ocid=pipeline.ocid,
        display_name=name,
        description=_text(
            body.get("description", ""), "The description", DESCRIPTION_MAX, required=False
        )
        or "",
        stage_type=STAGE_TYPE,
        body=_stage_body(body),
        tags=_tags(body.get("freeformTags"), "freeformTags"),
        defined_tags=_tags(body.get("definedTags"), "definedTags"),
        created_at=ctx.now,
        updated_at=ctx.now,
    )
    ctx.session.add(row)
    await ctx.session.flush()
    return stage_json(row, pipeline, await _compartment_of(ctx, pipeline.project_ocid))


async def get_stage(ctx: Ctx, ocid: str) -> dict[str, Any]:
    row, pipeline = await _stage(ctx, ocid)
    return stage_json(row, pipeline, await _compartment_of(ctx, pipeline.project_ocid))


async def list_stages(ctx: Ctx) -> list[dict[str, Any]]:
    pipeline_ocid = ctx.query.get("buildPipelineId")
    if not pipeline_ocid or ctx.prefix is None:
        return []
    pipeline = await _pipeline(ctx, pipeline_ocid)
    rows = (
        (
            await ctx.session.execute(
                select(OciBuildStage)
                .where(
                    OciBuildStage.pipeline_ocid == pipeline.ocid,
                    OciBuildStage.display_name.startswith(ctx.prefix, autoescape=True),
                )
                .order_by(OciBuildStage.display_name)
                .limit(_limit(ctx))
            )
        )
        .scalars()
        .all()
    )
    compartment = await _compartment_of(ctx, pipeline.project_ocid)
    return [
        stage_json(row, pipeline, compartment)
        for row in rows
        if may_use(ctx.prefix, row.display_name)
    ]


async def update_stage(ctx: Ctx, ocid: str) -> dict[str, Any]:
    row, pipeline = await _stage(ctx, ocid)
    body = ctx.body
    if body.get("displayName") is not None:
        name = _text(body["displayName"], "The display name", NAME_MAX)
        _check_name(ctx, name)
        row.display_name = name
    if "description" in body:
        row.description = (
            _text(body["description"], "The description", DESCRIPTION_MAX, required=False) or ""
        )
    row.body = {**row.body, **_stage_body(body)}
    if "freeformTags" in body:
        row.tags = _tags(body["freeformTags"], "freeformTags")
    row.updated_at = ctx.now
    await ctx.session.flush()
    return stage_json(row, pipeline, await _compartment_of(ctx, pipeline.project_ocid))


async def delete_stage(ctx: Ctx, ocid: str) -> None:
    row, _ = await _stage(ctx, ocid)
    await ctx.session.delete(row)
    await ctx.session.flush()
