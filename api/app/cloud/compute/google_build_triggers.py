"""Cloud Build triggers: a trigger keeps an inline build, and running it queues a build of that
build.

A trigger with a repository, a Git address, a Pub/Sub topic or a webhook is refused with a sentence,
because those
need a source service or a secret this server does not read yet. Running a trigger queues a build
that waits for the
build runner, as every build does here. The REST form only, as the other Google calls.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.compute import google_functions_builds as builds
from app.cloud.compute import google_functions_handoff as handoff
from app.cloud.compute import google_functions_json as j
from app.cloud.compute import google_functions_spec as spec
from app.cloud.compute import google_functions_store as store
from app.cloud.compute import google_functions_values as x
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.compute.tables_google_triggers import GoogleBuildTrigger
from app.cloud.topics import google_values as v

# The trigger fields a client may keep. Any other field is refused with its own sentence, below.
KEPT = ("name", "description", "tags", "substitutions", "disabled", "build", "includeBuildLogs")
REPO_RUN = ("repoName", "branchName", "commitSha", "tagName")
LATER: dict[str, str] = {
    "triggerTemplate": "Repository triggers are not built: this server has no source repository. "
    "Give the trigger an inline build.",
    "gitFileSource": "Build files read from a Git address are not built: give the build inline.",
    "github": "GitHub triggers are not built: this server has no repository events.",
    "bitbucketServerTriggerConfig": "Bitbucket triggers are not built: this server has no "
    "repository events.",
    "repositoryEventConfig": "Repository event triggers are not built: this server has no "
    "repository events.",
    "developerConnectEventConfig": "Developer Connect triggers are not built: this server has no "
    "repository events.",
    "pubsubConfig": "Pub/Sub triggers are not built: this server does not start a trigger from its "
    "topics yet.",
    "webhookConfig": "Webhook triggers are not built: this server does not check the secret of a "
    "webhook yet.",
    "approvalConfig": "Approval of a trigger's build is not built.",
    "filter": "Filters of a trigger are not built.",
    "eventType": "Event types of a trigger are not built.",
    "sourceToBuild": "Source to build is not built: give the build inline.",
    "includedFiles": "Included files are not built: this server has no repository.",
    "ignoredFiles": "Ignored files are not built: this server has no repository.",
    "autodetect": "Autodetect of a build file is not built: give the build inline.",
    "serviceAccount": "Service accounts are not built: builds run in this server's own box.",
    "filename": "A build file in a repository is not built: give the build inline.",
}
NOT_KNOWN = "This Cloud Build trigger call is not known."
MAX_PAGE = 1000


def _unknown() -> Refused:
    return Refused("NOT_FOUND", NOT_KNOWN, 404)


def checked(body: dict[str, Any], fn: GoogleFunctionsSettings) -> dict[str, Any]:
    """The fields of a trigger that are kept, with each step checked the way a build's steps are."""
    v.refuse_fields(body, LATER)
    build = body.get("build")
    if (
        not isinstance(build, dict)
        or not isinstance(build.get("steps"), list)
        or not build["steps"]
    ):
        raise v.bad("A trigger needs an inline build, with its steps.")
    v.refuse_fields(build, spec.BUILD_LATER_TOP)
    if "source" in build:
        raise v.later("A source in a trigger's build is not built: give steps that need no source.")
    if len(build["steps"]) > spec.BUILD_STEPS_MAX:
        raise v.bad(f"A build has at most {spec.BUILD_STEPS_MAX} steps.")
    steps = [spec._step(step, fn) for step in build["steps"]]
    kept = {key: body[key] for key in KEPT if key in body}
    kept["build"] = {**build, "steps": steps}
    if "disabled" in kept and not isinstance(kept["disabled"], bool):
        raise v.bad("disabled is true or false.")
    if "name" in kept and not isinstance(kept["name"], str):
        raise v.bad("name is text.")
    return kept


def _name_allowed(prefix: str | None, name: str) -> None:
    """A key names a trigger only with its own prefix, so that it can see what it made."""
    if prefix is None:
        raise Refused("PERMISSION_DENIED", "This key may not make triggers.", 403)
    if name and not name.startswith(prefix):
        raise Refused("PERMISSION_DENIED", "This key may not use that trigger name.", 403)


def _time(value: Any) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def trigger_json(row: GoogleBuildTrigger, project: str, location: str) -> dict[str, Any]:
    """The BuildTrigger a client reads: the kept fields, with its ID, time and resource name."""
    out: dict[str, Any] = dict(row.body)
    out["id"] = row.trigger_id
    out["disabled"] = row.disabled
    out["createTime"] = _time(row.create_time)
    out["resourceName"] = (
        f"projects/{project}/triggers/{row.trigger_id}"
        if location == "global"
        else f"projects/{project}/locations/{location}/triggers/{row.trigger_id}"
    )
    return out


async def _row(
    session: AsyncSession, project: str, location: str, trigger_id: str, prefix: str | None
) -> GoogleBuildTrigger:
    row = await session.scalar(
        select(GoogleBuildTrigger).where(
            GoogleBuildTrigger.project == project,
            GoogleBuildTrigger.location == location,
            GoogleBuildTrigger.trigger_id == trigger_id,
        )
    )
    if row is None:
        raise v.missing(f"Trigger not found: {trigger_id}.")
    x.check_visible(prefix, row.name, row.owner_prefix)
    return row


async def create(
    call: Call, prefix: str | None, project: str, location: str, body: dict[str, Any]
) -> dict[str, Any]:
    if location != "global":
        x.check_location(call, project, location)
    kept = checked(body, GoogleFunctionsSettings())
    name = str(kept.get("name") or "")
    _name_allowed(prefix, name)
    row = GoogleBuildTrigger(
        project=project,
        location=location,
        trigger_id=str(uuid.uuid4()),
        name=name,
        owner_prefix=prefix or "",
        disabled=bool(kept.get("disabled", False)),
        body=kept,
        create_time=call.now,
        update_time=call.now,
    )
    call.session.add(row)
    await call.session.flush()
    return trigger_json(row, project, location)


async def get(
    call: Call, prefix: str | None, project: str, location: str, trigger_id: str
) -> dict[str, Any]:
    row = await _row(call.session, project, location, trigger_id, prefix)
    return trigger_json(row, project, location)


async def list_triggers(
    call: Call, prefix: str | None, project: str, location: str, query: dict[str, str]
) -> dict[str, Any]:
    """The triggers the key may see, in order of creation, in pages. The token is this server's own
    offset."""
    rows = (
        await call.session.scalars(
            select(GoogleBuildTrigger)
            .where(GoogleBuildTrigger.project == project, GoogleBuildTrigger.location == location)
            .order_by(GoogleBuildTrigger.id)
        )
    ).all()
    shown = [row for row in rows if x.may_see(prefix, row.name, row.owner_prefix)]
    size = query.get("pageSize", "50")
    if not size.isdigit() or not 1 <= int(size) <= MAX_PAGE:
        raise v.bad(f"pageSize is a whole number from 1 to {MAX_PAGE}.")
    token = query.get("pageToken", "0")
    if not token.isdigit() or int(token) > len(shown):
        raise v.bad("pageToken is not one this server gave.")
    start = int(token)
    chunk = shown[start : start + int(size)]
    out: dict[str, Any] = {"triggers": [trigger_json(row, project, location) for row in chunk]}
    if start + int(size) < len(shown):
        out["nextPageToken"] = str(start + int(size))
    return out


async def patch(
    call: Call,
    prefix: str | None,
    project: str,
    location: str,
    trigger_id: str,
    body: dict[str, Any],
    query: dict[str, str],
) -> dict[str, Any]:
    """Changes the fields the update mask names, or every kept field when there is no mask. Each is
    checked again."""
    row = await _row(call.session, project, location, trigger_id, prefix)
    fields = [item for item in query.get("updateMask", "").split(",") if item]
    if fields:
        candidate = dict(row.body)
        for field in fields:
            top = field.split(".")[0]
            if top not in KEPT:
                raise v.bad(f"{field} is not a field a trigger can change.")
            if top in body:
                candidate[top] = body[top]
            else:
                candidate.pop(top, None)
    else:
        candidate = body
    kept = checked(candidate, GoogleFunctionsSettings())
    name = str(kept.get("name") or "")
    _name_allowed(prefix, name)
    row.body = kept
    row.name = name
    row.disabled = bool(kept.get("disabled", False))
    row.update_time = call.now
    await call.session.flush()
    return trigger_json(row, project, location)


async def delete(
    call: Call, prefix: str | None, project: str, location: str, trigger_id: str
) -> dict[str, Any]:
    row = await _row(call.session, project, location, trigger_id, prefix)
    await call.session.delete(row)
    await call.session.flush()
    return {}


async def run(
    call: Call,
    prefix: str | None,
    project: str,
    location: str,
    trigger_id: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    """Queues a build of the trigger's inline build, with its substitutions. A repository commit is
    refused."""
    fn = GoogleFunctionsSettings()
    if not fn.google_functions_enabled:
        raise v.precondition("Builds are off on this server: set GOOGLE_FUNCTIONS_ENABLED=true.")
    row = await _row(call.session, project, location, trigger_id, prefix)
    given = body
    if any(given.get(field) for field in REPO_RUN):
        raise v.later(
            "Running a trigger on a repository commit is not built: this server has no source "
            "repository."
        )
    if not isinstance(given.get("substitutions") or {}, dict):
        raise v.bad("substitutions is an object of text values.")
    build = dict(row.body["build"])
    substitutions = {**(row.body.get("substitutions") or {}), **(given.get("substitutions") or {})}
    if substitutions:
        build["substitutions"] = substitutions
    await builds.check_busy(call.session, fn)
    build_id = str(uuid.uuid4())
    await store.new_build(
        call.session, project, location, build_id, build, call.now, owner_prefix=prefix or ""
    )
    # The runner starts the build; without the hand-off the build would wait for ever.
    handoff.handoff(build_id)
    # The operation is named by the build, so the runner's finish closes it.
    op = await store.new_operation(
        call.session,
        "cloudbuild",
        x.operation_name(project, location, build_id),
        {
            "@type": "type.googleapis.com/google.devtools.cloudbuild.v1.BuildOperationMetadata",
            "build": {"id": build_id, "status": "QUEUED", "buildTriggerId": row.trigger_id},
        },
        call.now,
    )
    return j.operation_json(op)


async def route(
    call: Call, prefix: str | None, project: str, location: str, rest: list[str], verb: str
) -> dict[str, Any]:
    """The trigger calls of Cloud Build. `rest` is what follows `triggers` in the path; `verb` is
    the `:action` after it."""
    method = call.request.method
    query = v.query_of(call.request.query)
    if not rest:
        if verb == "" and method == "POST":
            return await create(call, prefix, project, location, v.parse(call.request.body))
        if verb == "" and method == "GET":
            return await list_triggers(call, prefix, project, location, query)
        raise _unknown()
    if len(rest) != 1:
        raise _unknown()
    trigger_id = rest[0]
    if verb == "webhook":
        raise v.later(
            "Webhook triggers are not built: this server does not check the secret of a webhook "
            "yet."
        )
    if verb == "run" and method == "POST":
        return await run(call, prefix, project, location, trigger_id, v.parse(call.request.body))
    if verb != "":
        raise _unknown()
    if method == "GET":
        return await get(call, prefix, project, location, trigger_id)
    if method == "PATCH":
        return await patch(
            call, prefix, project, location, trigger_id, v.parse(call.request.body), query
        )
    if method == "DELETE":
        return await delete(call, prefix, project, location, trigger_id)
    raise _unknown()
