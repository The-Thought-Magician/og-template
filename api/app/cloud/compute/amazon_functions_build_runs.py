"""The build calls of CodeBuild: start, read, list, stop, retry and delete builds.

Starting a build writes its record and hands it to the runner, which runs the phases in the
background.
Each build keeps the settings it started with, so a later change to its project does not change it.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.compute import amazon_functions_execute as execute
from app.cloud.compute import amazon_functions_projects as projects
from app.cloud.compute.access import may_use
from app.cloud.compute.amazon_functions_common import Ask, Reply, refuse_present, string_param
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.compute.tables_compute import CloudBuild, CloudBuildProject

STATUS_RUNNING = "IN_PROGRESS"
# The start options that are used here. Any other override is refused, so nothing is accepted and
# dropped.
USED_OVERRIDES = (
    "projectName",
    "timeoutInMinutesOverride",
    "environmentVariablesOverride",
    "idempotencyToken",
)
REFUSED_OVERRIDES = (
    "secondarySourcesOverride",
    "secondarySourcesVersionOverride",
    "sourceVersion",
    "artifactsOverride",
    "secondaryArtifactsOverride",
    "sourceTypeOverride",
    "sourceLocationOverride",
    "sourceAuthOverride",
    "gitCloneDepthOverride",
    "gitSubmodulesConfigOverride",
    "buildspecOverride",
    "insecureSslOverride",
    "reportBuildStatusOverride",
    "buildStatusConfigOverride",
    "environmentTypeOverride",
    "imageOverride",
    "computeTypeOverride",
    "certificateOverride",
    "privilegedModeOverride",
    "queuedTimeoutInMinutesOverride",
    "cacheOverride",
    "serviceRoleOverride",
    "logsConfigOverride",
    "registryCredentialOverride",
    "imagePullCredentialsTypeOverride",
    "debugSessionEnabled",
    "fleetOverride",
    "autoRetryLimitOverride",
    "encryptionKeyOverride",
    "reportArns",
)
PHASE_NAMES = (
    "SUBMITTED",
    "PROVISIONING",
    "DOWNLOAD_SOURCE",
    "INSTALL",
    "PRE_BUILD",
    "BUILD",
    "POST_BUILD",
    "UPLOAD_ARTIFACTS",
    "FINALIZING",
    "COMPLETED",
)


def _invalid(message: str) -> Refused:
    return Refused("InvalidInputException", message, 400)


def build_shape(settings: ComputeSettings, region: str, row: CloudBuild) -> dict[str, Any]:
    """CodeBuild's Build. Times are epoch seconds. The log is not in the answer: it is kept in the
    database."""
    cfg = row.config
    out: dict[str, Any] = {
        "id": row.build_id,
        "arn": f"arn:aws:codebuild:{region}:{settings.functions_account_id}:build/{row.build_id}",
        "buildNumber": row.number,
        "startTime": row.started_at.timestamp(),
        "currentPhase": row.current_phase,
        "buildStatus": row.status,
        "projectName": row.project_name,
        "phases": list(row.phases),
        "source": {"type": "NO_SOURCE", "buildspec": cfg.get("buildspec", "")},
        "environment": {
            "type": "LINUX_CONTAINER",
            "image": cfg.get("image", ""),
            "computeType": projects._size_name(cfg.get("size", "small")),
            "environmentVariables": [
                {"name": k, "value": v, "type": "PLAINTEXT"}
                for k, v in dict(cfg.get("env", {})).items()
            ],
        },
        "serviceRole": cfg.get("service_role", ""),
        "timeoutInMinutes": cfg.get("timeout_min", 60),
        "buildComplete": row.status != STATUS_RUNNING,
        "initiator": row.initiator,
    }
    if row.ended_at is not None:
        out["endTime"] = row.ended_at.timestamp()
    return out


async def _project(ask: Ask, name: str) -> CloudBuildProject:
    if not may_use(ask.caller.function_prefix, name):
        raise Refused("AccessDeniedException", "This key may not use that project name.", 400)
    row = await projects.find(ask.session, name)
    if row is None:
        raise Refused("ResourceNotFoundException", f"Project does not exist: {name}", 400)
    return row


async def _build(session: AsyncSession, build_id: str) -> CloudBuild | None:
    return (
        await session.execute(select(CloudBuild).where(CloudBuild.build_id == build_id))
    ).scalar_one_or_none()


def _allowed(ask: Ask, row: CloudBuild) -> bool:
    return may_use(ask.caller.function_prefix, row.project_name)


def _overrides(
    params: dict[str, Any], settings: ComputeSettings, cfg: dict[str, Any]
) -> dict[str, Any]:
    """The start options this machine takes: a timeout and plain variables for one build only."""
    refuse_present(params, REFUSED_OVERRIDES)
    out = dict(cfg)
    timeout = params.get("timeoutInMinutesOverride")
    if timeout is not None:
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, int)
            or not 5 <= timeout <= settings.builds_max_minutes
        ):
            raise _invalid(
                f"The timeout is from 5 to {settings.builds_max_minutes} minutes on this machine."
            )
        out["timeout_min"] = timeout
    variables = params.get("environmentVariablesOverride")
    if variables is not None:
        merged = dict(out.get("env", {}))
        for item in variables:
            if not isinstance(item, dict) or item.get("type", "PLAINTEXT") != "PLAINTEXT":
                raise Refused(
                    "InvalidInputException", "Only plain variables can be given to one build.", 400
                )
            merged[str(item.get("name", ""))] = str(item.get("value", ""))
        out["env"] = merged
    return out


async def _running(session: AsyncSession, project_id: int | None = None) -> int:
    q = select(func.count(CloudBuild.id)).where(CloudBuild.status == STATUS_RUNNING)
    if project_id is not None:
        q = q.where(CloudBuild.project_id == project_id)
    return int((await session.execute(q)).scalar_one())


async def _admit(ask: Ask, project: CloudBuildProject) -> None:
    """A new build waits for no one: if the machine or the project is full, the start is refused."""
    if await _running(ask.session) >= ask.settings.builds_max_running:
        raise Refused(
            "AccountLimitExceededException",
            "This machine is already running the most builds it allows.",
            400,
        )
    limit = (project.config or {}).get("concurrent_limit")
    if limit is not None and await _running(ask.session, project.id) >= limit:
        raise Refused(
            "AccountLimitExceededException",
            "This project is already running the most builds its limit allows.",
            400,
        )


async def _new_build(
    ask: Ask, project: CloudBuildProject, cfg: dict[str, Any], token: str | None
) -> CloudBuild:
    await _admit(ask, project)
    number = project.next_number
    project.next_number = number + 1
    name = project.name
    phases = [
        {
            "phaseType": "SUBMITTED",
            "phaseStatus": "SUCCEEDED",
            "startTime": ask.now.timestamp(),
            "endTime": ask.now.timestamp(),
            "durationInSeconds": 0,
        }
    ]
    row = CloudBuild(
        build_id=f"{name}:{uuid.uuid4()}",
        project_id=project.id,
        project_name=name,
        number=number,
        status=STATUS_RUNNING,
        current_phase="SUBMITTED",
        phases=phases,
        config=cfg,
        logs="",
        stop_requested=False,
        idempotency_token=token,
        initiator=ask.caller.key_id,
        started_at=ask.now,
    )
    ask.session.add(row)
    await ask.session.flush()
    return row


async def _same_token(ask: Ask, project: CloudBuildProject, token: str | None) -> CloudBuild | None:
    if token is None:
        return None
    q = select(CloudBuild).where(
        CloudBuild.project_id == project.id, CloudBuild.idempotency_token == token
    )
    return (await ask.session.execute(q)).scalar_one_or_none()


def _handoff(build_id: str) -> None:
    """Gives the build to the runner, which runs it in the background, after this call's transaction
    has ended."""
    execute.start_build(build_id)


async def start_build(ask: Ask) -> Reply:
    params = ask.params
    name = params.get("projectName")
    if not isinstance(name, str):
        raise _invalid("projectName is the name of a project.")
    project = await _project(ask, name)
    token = string_param(params, "idempotencyToken", high=128)
    existing = await _same_token(ask, project, token)
    if existing is not None:
        return Reply(body={"build": build_shape(ask.settings, ask.region, existing)})
    cfg = _overrides(params, ask.settings, dict(project.config))
    row = await _new_build(ask, project, cfg, token)
    _handoff(row.build_id)
    return Reply(body={"build": build_shape(ask.settings, ask.region, row)})


async def retry_build(ask: Ask) -> Reply:
    token = string_param(ask.params, "idempotencyToken", high=128)
    original = await _build(ask.session, ask.params.get("id", ""))
    if original is None or not _allowed(ask, original):
        raise Refused("ResourceNotFoundException", "Build does not exist.", 400)
    project = await _project(ask, original.project_name)
    existing = await _same_token(ask, project, token)
    if existing is not None:
        return Reply(body={"build": build_shape(ask.settings, ask.region, existing)})
    row = await _new_build(ask, project, dict(original.config), token)
    _handoff(row.build_id)
    return Reply(body={"build": build_shape(ask.settings, ask.region, row)})


async def batch_get_builds(ask: Ask) -> Reply:
    ids = ask.params.get("ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 100:
        raise _invalid("ids is a list of 1 to 100 build IDs.")
    found: list[dict[str, Any]] = []
    missing: list[str] = []
    for build_id in ids:
        row = await _build(ask.session, str(build_id))
        if row is None or not _allowed(ask, row):
            missing.append(str(build_id))
        else:
            found.append(build_shape(ask.settings, ask.region, row))
    return Reply(body={"builds": found, "buildsNotFound": missing})


async def list_builds(ask: Ask) -> Reply:
    rows = (
        (
            await ask.session.execute(
                select(CloudBuild).order_by(CloudBuild.started_at, CloudBuild.id)
            )
        )
        .scalars()
        .all()
    )
    return _page([r for r in rows if _allowed(ask, r)], ask)


async def list_builds_for_project(ask: Ask) -> Reply:
    project = await _project(ask, str(ask.params.get("projectName", "")))
    rows = (
        (
            await ask.session.execute(
                select(CloudBuild)
                .where(CloudBuild.project_id == project.id)
                .order_by(CloudBuild.started_at, CloudBuild.id)
            )
        )
        .scalars()
        .all()
    )
    return _page(list(rows), ask)


def _page(rows: list[CloudBuild], ask: Ask) -> Reply:
    """Newest first unless ASCENDING is asked. The token is the build ID to continue after."""
    if ask.params.get("sortOrder") != "ASCENDING":
        rows = list(reversed(rows))
    start = 0
    token = ask.params.get("nextToken")
    if token:
        start = next((i + 1 for i, r in enumerate(rows) if r.build_id == token), len(rows))
    chunk = rows[start : start + 100]
    body: dict[str, Any] = {"ids": [r.build_id for r in chunk]}
    if start + 100 < len(rows) and chunk:
        body["nextToken"] = chunk[-1].build_id
    return Reply(body=body)


async def stop_build(ask: Ask) -> Reply:
    row = await _build(ask.session, str(ask.params.get("id", "")))
    if row is None or not _allowed(ask, row):
        raise Refused("ResourceNotFoundException", "Build does not exist.", 400)
    if row.status == STATUS_RUNNING:
        row.stop_requested = True
        await ask.session.flush()
    return Reply(body={"build": build_shape(ask.settings, ask.region, row)})


async def batch_delete_builds(ask: Ask) -> Reply:
    ids = ask.params.get("ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 100:
        raise _invalid("ids is a list of 1 to 100 build IDs.")
    deleted: list[str] = []
    refused: list[dict[str, str]] = []
    for build_id in ids:
        row = await _build(ask.session, str(build_id))
        if row is None or not _allowed(ask, row):
            refused.append({"id": str(build_id), "statusCode": "BUILD_NOT_FOUND"})
        elif row.status == STATUS_RUNNING:
            refused.append({"id": row.build_id, "statusCode": "BUILD_IN_PROGRESS"})
        else:
            await ask.session.delete(row)
            deleted.append(row.build_id)
    await ask.session.flush()
    return Reply(body={"buildsDeleted": deleted, "buildsNotDeleted": refused})
