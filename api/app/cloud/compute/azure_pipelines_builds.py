"""Builds of Azure Pipelines: queue, get, list, cancel, delete, and each build's logs and timeline.

A build is queued from a definition and keeps a copy of that definition. It is handed to the runner
after
the call's transaction ends. A build is cancelled by a PATCH with status `cancelling`: the runner
stops
before its next step. A build that is still running cannot be deleted.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select, func, select

from app.cloud.call import Refused
from app.cloud.compute import azure_pipelines_defs as defs
from app.cloud.compute import azure_pipelines_json as j
from app.cloud.compute import azure_pipelines_run as runner
from app.cloud.compute.access import may_use
from app.cloud.compute.azure_pipelines_json import Ask
from app.cloud.compute.tables_azure_pipelines import (
    AzurePipelineBuild,
    AzurePipelineDefinition,
    AzurePipelineLog,
)

QUEUE_KEYS = frozenset(
    {
        "definition",
        "sourceBranch",
        "sourceVersion",
        "reason",
        "priority",
        "tags",
        "project",
        "_links",
        "queue",
    }
)
PATCH_KEYS = frozenset({"status"})
STATUSES = ("notStarted", "inProgress", "cancelling", "completed")
RESULTS = ("succeeded", "partiallySucceeded", "failed", "canceled", "none")
LIST_QUERY = frozenset({"definitions", "statusFilter", "resultFilter", "$top", "top", "queryOrder"})
DEFAULT_TOP = 50
MAX_TOP = 500
TOO_MANY = "Too many builds are running on this machine: try again when one has ended."
RUNNING_DELETE = (
    "A build that is still running cannot be deleted: cancel it and wait for it to end."
)
NOT_READ = "The build field {key} is not read on this machine."


def _scoped(ask: Ask) -> Select[AzurePipelineBuild]:
    return select(AzurePipelineBuild).where(
        AzurePipelineBuild.organization == ask.organization,
        AzurePipelineBuild.project == ask.project,
    )


async def build_row(ask: Ask, build_id: int) -> tuple[AzurePipelineBuild, AzurePipelineDefinition]:
    """A build of this project, with its definition. A build of a name this key may not use is not
    found."""
    row = (
        await ask.session.execute(_scoped(ask).where(AzurePipelineBuild.id == build_id))
    ).scalar_one_or_none()
    if row is None:
        raise j.missing("The build")
    definition = await ask.session.get(AzurePipelineDefinition, row.definition_id)
    if definition is None or not may_use(ask.prefix, definition.name):
        raise j.missing("The build")
    return row, definition


def _body(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise j.bad("The build is a JSON object.")
    for key in raw:
        if key not in QUEUE_KEYS:
            raise j.later(NOT_READ.format(key=key))
    return raw


async def _running_here(ask: Ask) -> int:
    query = (
        select(func.count())
        .select_from(AzurePipelineBuild)
        .where(AzurePipelineBuild.status.in_(("inProgress", "cancelling")))
    )
    return int((await ask.session.execute(query)).scalar_one())


async def queue(ask: Ask) -> dict[str, Any]:
    body = _body(ask.body)
    ref = body.get("definition")
    if not isinstance(ref, dict) or not isinstance(ref.get("id"), int):
        raise j.bad("The build names its definition by its ID.")
    definition = await defs.definition_row(ask, ref["id"])
    if await _running_here(ask) >= ask.settings.azure_pipelines_max_running:
        raise Refused("TooManyRequestsException", TOO_MANY, 429)
    snapshot = dict(definition.body)
    row = AzurePipelineBuild(
        organization=ask.organization,
        project=ask.project,
        definition_id=definition.id,
        number=str(definition.build_count + 1),
        status="notStarted",
        body={
            "reason": str(body.get("reason") or "manual")[:64],
            "sourceBranch": str(body.get("sourceBranch") or "")[:256],
            "sourceVersion": str(body.get("sourceVersion") or "")[:64],
            "definition": {"name": definition.name, "revision": definition.revision},
            "process": snapshot.get("process", {}),
            "variables": snapshot.get("variables", {}),
            "jobTimeoutInMinutes": snapshot.get(
                "jobTimeoutInMinutes", ask.settings.azure_pipelines_max_minutes
            ),
        },
        timeline=[],
        key_id=ask.key_id,
        queued_at=ask.now,
    )
    definition.build_count = definition.build_count + 1
    ask.session.add(row)
    await ask.session.flush()
    # The runner looks for the row once this call's transaction has ended. No runner means a
    # refusal, which undoes the call.
    runner.start(row.id)
    return j.build_json(row, definition, ask.app)


async def get(ask: Ask, build_id: int) -> dict[str, Any]:
    row, definition = await build_row(ask, build_id)
    return j.build_json(row, definition, ask.app)


def _list_filters(ask: Ask) -> tuple[int, list[int] | None, list[str] | None, list[str] | None]:
    query = ask.query
    unknown = [key for key in query if key not in LIST_QUERY and key != "api-version"]
    if unknown:
        raise j.later(f"The build filter {unknown[0]} is not read on this machine.")
    if query.get("queryOrder", "queueTimeDescending") != "queueTimeDescending":
        raise j.later("Only the newest builds first is read on this machine.")
    try:
        top = min(int(query.get("$top") or query.get("top") or DEFAULT_TOP), MAX_TOP)
        ids = (
            [int(part) for part in query["definitions"].split(",")]
            if query.get("definitions")
            else None
        )
    except ValueError:
        raise j.bad("The builds filter holds a whole number that is not one.") from None
    statuses = query["statusFilter"].split(",") if query.get("statusFilter") else None
    results = query["resultFilter"].split(",") if query.get("resultFilter") else None
    if statuses and any(s not in STATUSES for s in statuses):
        raise j.bad("statusFilter is a list of notStarted, inProgress, cancelling and completed.")
    if results and any(r not in RESULTS for r in results):
        raise j.bad(
            "resultFilter is a list of succeeded, partiallySucceeded, failed, canceled and none."
        )
    return max(top, 1), ids, statuses, results


async def list_(ask: Ask) -> dict[str, Any]:
    top, ids, statuses, results = _list_filters(ask)
    if ask.prefix is None:
        return {"count": 0, "value": []}
    # The definition comes with its build in one query: a build always has its definition.
    query = (
        select(AzurePipelineBuild, AzurePipelineDefinition)
        .join(
            AzurePipelineDefinition, AzurePipelineDefinition.id == AzurePipelineBuild.definition_id
        )
        .where(
            AzurePipelineBuild.organization == ask.organization,
            AzurePipelineBuild.project == ask.project,
            AzurePipelineDefinition.name.startswith(ask.prefix),
        )
    )
    if ids is not None:
        query = query.where(AzurePipelineBuild.definition_id.in_(ids))
    if statuses:
        query = query.where(AzurePipelineBuild.status.in_(statuses))
    if results:
        query = query.where(
            AzurePipelineBuild.result.in_([r for r in results if r != "none"])
            | AzurePipelineBuild.result.is_(None)
        )
    pairs = (
        await ask.session.execute(query.order_by(AzurePipelineBuild.id.desc()).limit(top))
    ).all()
    out = [j.build_json(row, definition, ask.app) for row, definition in pairs]
    return {"count": len(out), "value": out}


async def update(ask: Ask, build_id: int) -> dict[str, Any]:
    if not isinstance(ask.body, dict):
        raise j.bad("The build is a JSON object.")
    body = ask.body
    for key in body:
        if key not in PATCH_KEYS:
            raise j.later(NOT_READ.format(key=key))
    row, definition = await build_row(ask, build_id)
    if body.get("status") not in (None, "cancelling"):
        raise j.later("A build can only be cancelled: its status is set by the machine.")
    if body.get("status") == "cancelling" and row.status != "completed":
        row.cancel_requested = True
        row.status = "cancelling"
        await ask.session.flush()
    return j.build_json(row, definition, ask.app)


async def delete(ask: Ask, build_id: int) -> None:
    row, _ = await build_row(ask, build_id)
    if row.status != "completed":
        raise j.bad(RUNNING_DELETE)
    await ask.session.delete(row)
    await ask.session.flush()


async def logs(ask: Ask, build_id: int) -> dict[str, Any]:
    row, _ = await build_row(ask, build_id)
    rows = (
        (
            await ask.session.execute(
                select(AzurePipelineLog)
                .where(AzurePipelineLog.build_id == row.id)
                .order_by(AzurePipelineLog.log_id)
            )
        )
        .scalars()
        .all()
    )
    value = [j.log_json(item, row, ask.app) for item in rows]
    return {"count": len(value), "value": value}


async def log_text(ask: Ask, build_id: int, log_id: int) -> str:
    """The text of one step's log, as plain text. startLine and endLine are 1-based and inclusive,
    as Azure reads them."""
    row, _ = await build_row(ask, build_id)
    item = (
        await ask.session.execute(
            select(AzurePipelineLog).where(
                AzurePipelineLog.build_id == row.id, AzurePipelineLog.log_id == log_id
            )
        )
    ).scalar_one_or_none()
    if item is None:
        raise j.missing("The log")
    lines = item.content.splitlines()
    start = _line(ask.query.get("startLine"), 1)
    end = _line(ask.query.get("endLine"), len(lines))
    return "\n".join(lines[start - 1 : end]) + ("\n" if lines else "")


def _line(value: str | None, default: int) -> int:
    if value is None:
        return max(default, 1)
    try:
        return max(int(value), 1)
    except ValueError:
        raise j.bad("A line number is a whole number.") from None


async def timeline(ask: Ask, build_id: int, timeline_id: str | None) -> dict[str, Any]:
    row, _ = await build_row(ask, build_id)
    if timeline_id not in (None, f"timeline-{row.id}"):
        raise j.missing("The timeline")
    return j.timeline_json(row, ask.app)
