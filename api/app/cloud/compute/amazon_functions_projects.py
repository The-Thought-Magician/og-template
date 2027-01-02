"""CodeBuild projects: create, change, read, list and delete.

A project runs its buildspec, in a box made from its image, with the limits of its size. Only
projects
whose files come inline from the buildspec (NO_SOURCE) and that keep no artifacts run on this
machine.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.compute import amazon_functions_buildspec as buildspec
from app.cloud.compute.access import may_use
from app.cloud.compute.amazon_functions_common import (
    Ask,
    Reply,
    refuse_feature,
    refuse_present,
    string_param,
    tags_param,
)
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.compute.tables_compute import CloudBuildProject
from app.cloud.containers.spec import IMAGE_RE

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-_]{1,149}")
# The three sizes this machine runs. Amazon's larger sizes and its Lambda-backed sizes are refused.
SIZES = {
    "BUILD_GENERAL1_SMALL": "small",
    "BUILD_GENERAL1_MEDIUM": "medium",
    "BUILD_GENERAL1_LARGE": "large",
}
# Project settings that have no meaning on this machine: a network, a cache, reports, a batch, a
# retry.
REFUSED = (
    "secondarySources",
    "secondarySourceVersions",
    "secondaryArtifacts",
    "vpcConfig",
    "fileSystemLocations",
    "buildBatchConfig",
    "encryptionKey",
    "queuedTimeoutInMinutes",
    "autoRetryLimit",
    "badgeEnabled",
)


def _invalid(message: str) -> Refused:
    return Refused("InvalidInputException", message, 400)


def _name(value: Any) -> str:
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise _invalid(
            "A project name is 2 to 150 letters, digits, dashes or underscores, starting "
            "with a letter or digit."
        )
    return value


def _source(source: Any, plan_text: str | None) -> str:
    """The buildspec of a NO_SOURCE project. Any other source type is refused."""
    if not isinstance(source, dict):
        raise _invalid("The source is an object with a type and a buildspec in it.")
    kind = source.get("type")
    if kind != "NO_SOURCE":
        raise refuse_feature(
            f"A {kind or 'missing'} source; only NO_SOURCE projects run on this machine"
        )
    for key in (
        "location",
        "auth",
        "gitCloneDepth",
        "gitSubmodulesConfig",
        "insecureSsl",
        "buildStatusConfig",
    ):
        if source.get(key) not in (None, "", {}, False, 0):
            raise refuse_feature(f"The source setting {key}")
    text = source.get("buildspec", plan_text)
    if not isinstance(text, str):
        raise _invalid("The source's buildspec is text, as a JSON buildspec.")
    buildspec.parse(text)
    return text


def _artifacts(value: Any) -> None:
    if not isinstance(value, dict) or value.get("type") != "NO_ARTIFACTS":
        raise refuse_feature(
            "Artifacts sent to a bucket or a pipeline: only NO_ARTIFACTS builds run on this machine"
        )


def _environment(env: Any, settings: ComputeSettings) -> dict[str, Any]:
    if not isinstance(env, dict):
        raise _invalid(
            "The environment is an object with a type, an image and a compute type in it."
        )
    if env.get("type") != "LINUX_CONTAINER":
        raise refuse_feature(f"The environment type {env.get('type')}")
    if env.get("privilegedMode"):
        raise refuse_feature("A privileged build, which may not run here")
    image = env.get("image")
    if not isinstance(image, str) or not IMAGE_RE.fullmatch(image):
        raise _invalid("The image name has characters that are not allowed.")
    size = SIZES.get(str(env.get("computeType")))
    if size is None:
        raise refuse_feature(f"The compute type {env.get('computeType')}")
    variables: dict[str, str] = {}
    for item in env.get("environmentVariables") or []:
        if not isinstance(item, dict) or item.get("type", "PLAINTEXT") != "PLAINTEXT":
            raise refuse_feature("An environment variable from the parameter store or a secret")
        name, value = item.get("name"), item.get("value")
        if (
            not isinstance(name, str)
            or not isinstance(value, str)
            or not name
            or len(variables) >= 64
        ):
            raise _invalid(
                "An environment variable is a name and a text value, and a project takes "
                "64 at most."
            )
        variables[name] = value
    return {"image": image, "size": size, "env": variables}


def _timeout(value: Any, settings: ComputeSettings, current: int) -> int:
    if value is None:
        return current
    top = settings.builds_max_minutes
    if isinstance(value, bool) or not isinstance(value, int) or not 5 <= value <= top:
        raise _invalid(f"The timeout is from 5 to {top} minutes on this machine.")
    return value


def _limit(value: Any, settings: ComputeSettings) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= settings.builds_max_running
    ):
        raise _invalid(f"The concurrent build limit is from 1 to {settings.builds_max_running}.")
    return value


def _logs(value: Any) -> None:
    """Logs are kept in the database of this machine, so the cloud's log groups are refused when
    switched on."""
    if not isinstance(value, dict):
        return
    for kind in ("cloudWatchLogs", "s3Logs"):
        part = value.get(kind)
        if isinstance(part, dict) and part.get("status") not in (None, "DISABLED"):
            raise refuse_feature(f"Logs to {kind}; the log of a build is kept on this machine")


def settings_from(
    params: dict[str, Any], settings: ComputeSettings, old: dict[str, Any] | None
) -> dict[str, Any]:
    """The project's settings from a create or an update. An update keeps each setting the call does
    not name."""
    refuse_present(params, REFUSED)
    _logs(params.get("logsConfig"))
    if old is None:
        for key in ("source", "artifacts", "environment", "serviceRole"):
            if params.get(key) is None:
                raise _invalid(f"{key} is required to create a project.")
    cache = params.get("cache")
    if isinstance(cache, dict) and cache.get("type", "NO_CACHE") != "NO_CACHE":
        raise refuse_feature("A build cache")
    base = dict(old or {})
    if params.get("source") is not None:
        base["buildspec"] = _source(params["source"], base.get("buildspec"))
    if params.get("artifacts") is not None:
        _artifacts(params["artifacts"])
    if params.get("environment") is not None:
        base.update(_environment(params["environment"], settings))
    role = string_param(params, "serviceRole", high=10000)
    if role is not None:
        base["service_role"] = role
    base["timeout_min"] = _timeout(
        params.get("timeoutInMinutes"),
        settings,
        base.get("timeout_min", min(60, settings.builds_max_minutes)),
    )
    if params.get("concurrentBuildLimit") is not None:
        base["concurrent_limit"] = _limit(params.get("concurrentBuildLimit"), settings)
    if params.get("description") is not None:
        base["description"] = string_param(params, "description", high=255) or ""
    base.setdefault("description", "")
    base.setdefault("concurrent_limit", None)
    base.setdefault("env", {})
    return base


def shape(
    settings: ComputeSettings, region: str, name: str, row: CloudBuildProject
) -> dict[str, Any]:
    """CodeBuild's Project. Times are epoch seconds, as CodeBuild's JSON protocol sends them."""
    cfg = row.config
    account = settings.functions_account_id
    out: dict[str, Any] = {
        "name": name,
        "arn": f"arn:aws:codebuild:{region}:{account}:project/{name}",
        "description": row.description,
        "source": {"type": "NO_SOURCE", "buildspec": cfg.get("buildspec", "")},
        "artifacts": {"type": "NO_ARTIFACTS"},
        "environment": {
            "type": "LINUX_CONTAINER",
            "image": cfg.get("image", ""),
            "computeType": _size_name(cfg.get("size", "small")),
            "privilegedMode": False,
            "environmentVariables": [
                {"name": k, "value": v, "type": "PLAINTEXT"}
                for k, v in dict(cfg.get("env", {})).items()
            ],
        },
        "serviceRole": cfg.get("service_role", ""),
        "timeoutInMinutes": cfg.get("timeout_min", 60),
        "tags": [{"key": k, "value": v} for k, v in dict(row.tags).items()],
        "created": row.created_at.timestamp(),
        "lastModified": row.updated_at.timestamp(),
        "logsConfig": {"cloudWatchLogs": {"status": "DISABLED"}, "s3Logs": {"status": "DISABLED"}},
        "projectVisibility": "PRIVATE",
        "badge": {"badgeEnabled": False},
    }
    if cfg.get("concurrent_limit") is not None:
        out["concurrentBuildLimit"] = cfg["concurrent_limit"]
    return out


def _size_name(size: str) -> str:
    return {v: k for k, v in SIZES.items()}.get(size, "BUILD_GENERAL1_SMALL")


async def find(session: AsyncSession, name: str) -> CloudBuildProject | None:
    return (
        await session.execute(select(CloudBuildProject).where(CloudBuildProject.name == name))
    ).scalar_one_or_none()


def check_key(ask: Ask, name: str) -> None:
    if not may_use(ask.caller.function_prefix, name):
        raise Refused("AccessDeniedException", "This key may not use that project name.", 400)


async def create_project(ask: Ask) -> Reply:
    params = ask.params
    name = _name(params.get("name"))
    check_key(ask, name)
    if await find(ask.session, name) is not None:
        raise Refused("ResourceAlreadyExistsException", f"Project already exists: {name}", 400)
    total = (await ask.session.execute(select(func.count(CloudBuildProject.id)))).scalar_one()
    if total >= ask.settings.builds_max_projects:
        raise Refused(
            "AccountLimitExceededException",
            "This machine has the most projects its limit allows.",
            400,
        )
    cfg = settings_from(params, ask.settings, None)
    row = CloudBuildProject(
        name=name,
        config=cfg,
        tags=tags_param(
            {
                t["key"]: t["value"]
                for t in params.get("tags") or []
                if isinstance(t, dict) and "key" in t and "value" in t
            }
        ),
        description=cfg["description"],
        created_at=ask.now,
        updated_at=ask.now,
    )
    ask.session.add(row)
    await ask.session.flush()
    return Reply(body={"project": shape(ask.settings, ask.region, name, row)})


async def update_project(ask: Ask) -> Reply:
    name = _name(ask.params.get("name"))
    check_key(ask, name)
    row = await find(ask.session, name)
    if row is None:
        raise Refused("ResourceNotFoundException", f"Project does not exist: {name}", 400)
    row.config = settings_from(ask.params, ask.settings, dict(row.config))
    row.description = row.config["description"]
    if ask.params.get("tags") is not None:
        row.tags = tags_param(
            {
                t["key"]: t["value"]
                for t in ask.params["tags"] or []
                if isinstance(t, dict) and "key" in t and "value" in t
            }
        )
    row.updated_at = ask.now
    await ask.session.flush()
    return Reply(body={"project": shape(ask.settings, ask.region, name, row)})


async def delete_project(ask: Ask) -> Reply:
    name = _name(ask.params.get("name"))
    check_key(ask, name)
    row = await find(ask.session, name)
    if row is not None:
        await ask.session.delete(row)
        await ask.session.flush()
    return Reply(body={})


async def batch_get_projects(ask: Ask) -> Reply:
    names = ask.params.get("names")
    if not isinstance(names, list) or not 1 <= len(names) <= 100:
        raise _invalid("names is a list of 1 to 100 project names.")
    found: list[dict[str, Any]] = []
    missing: list[str] = []
    for raw in names:
        name = _name(raw)
        row = await find(ask.session, name) if may_use(ask.caller.function_prefix, name) else None
        if row is None:
            missing.append(name)
        else:
            found.append(shape(ask.settings, ask.region, name, row))
    return Reply(body={"projects": found, "projectsNotFound": missing})


async def list_projects(ask: Ask) -> Reply:
    rows = (
        (await ask.session.execute(select(CloudBuildProject.name).order_by(CloudBuildProject.name)))
        .scalars()
        .all()
    )
    allowed = [n for n in rows if may_use(ask.caller.function_prefix, n)]
    if ask.params.get("sortOrder") == "DESCENDING":
        allowed.reverse()
    start = 0
    token = ask.params.get("nextToken")
    if token:
        start = allowed.index(token) + 1 if token in allowed else len(allowed)
    chunk = allowed[start : start + 100]
    body: dict[str, Any] = {"projects": chunk}
    if start + 100 < len(allowed) and chunk:
        body["nextToken"] = chunk[-1]
    return Reply(body=body)
