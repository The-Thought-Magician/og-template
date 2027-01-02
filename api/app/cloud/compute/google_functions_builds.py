"""Cloud Build builds, and the builds that make a function's image.

A build is kept with its steps and its source, and its operation is done when the build ends. The
build runner, google_functions_runner.py, runs the steps in containers and calls `finish`. A new
build
is handed to it after this call's transaction ends; with no runner the start is refused. See
docs/cloud/compute-google.md.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.compute import google_functions_handoff as handoff
from app.cloud.compute import google_functions_json as j
from app.cloud.compute import google_functions_spec as spec
from app.cloud.compute import google_functions_store as store
from app.cloud.compute import google_functions_uploads as uploads
from app.cloud.compute import google_functions_values as x
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.compute.tables_google_functions import GoogleBuild, GoogleFunction
from app.cloud.containers.settings_containers import ContainerSettings
from app.cloud.topics import google_values as v

TERMINAL = ("SUCCESS", "FAILURE", "INTERNAL_ERROR", "TIMEOUT", "CANCELLED")
# Google's status codes for a build that did not succeed.
CODES = {"FAILURE": 13, "INTERNAL_ERROR": 13, "TIMEOUT": 4, "CANCELLED": 1}
OFF = (
    "Builds are off on this server: set GOOGLE_FUNCTIONS_ENABLED=true, and "
    "CLOUD_RUN_CONTAINERS=true to run the steps."
)
BUSY = "Too many builds are running on this server: try again when one has ended."
FILTER = "Build filters are not built: every build the key may see is listed."
APPROVAL = "Build approvals are not built: a build starts when it is created."


def _on(fn: GoogleFunctionsSettings) -> None:
    if not fn.google_functions_enabled or not ContainerSettings().cloud_run_containers:
        raise v.precondition(OFF)


async def check_busy(session: AsyncSession, fn: GoogleFunctionsSettings) -> None:
    if await store.running_builds(session) >= fn.google_functions_max_running_builds:
        raise Refused("RESOURCE_EXHAUSTED", BUSY, 429)


def _location_ok(call: Call, project: str, location: str) -> None:
    """Builds are global or in this server's one location. Any other location is not found."""
    if location != "global":
        x.check_location(call, project, location)


async def create(
    call: Call, prefix: str | None, project: str, location: str, body: dict[str, Any]
) -> dict[str, Any]:
    """POST builds: the build is stored as queued, and its operation waits for the runner."""
    fn = GoogleFunctionsSettings()
    _on(fn)
    if prefix is None:
        raise Refused("PERMISSION_DENIED", "This key may not make builds.", 403)
    _location_ok(call, project, location)
    build = spec.build_body(body, fn)
    token = build["source"]["storageSource"]["object"]
    source = await uploads.upload_for(call.session, token, project, None, call.now)
    await store.keep_upload(call.session, source.token)
    await check_busy(call.session, fn)
    row = await store.new_build(
        call.session, project, location, str(uuid.uuid4()), build, call.now, owner_prefix=prefix
    )
    handoff.handoff(row.build_id)
    op = await store.new_operation(
        call.session,
        "cloudbuild",
        x.operation_name(project, location, row.build_id),
        {
            "@type": "type.googleapis.com/google.devtools.cloudbuild.v1.BuildOperationMetadata",
            "build": j.build_json(row),
        },
        call.now,
    )
    return j.operation_json(op)


async def _build(
    session: AsyncSession, project: str, location: str, build_id: str, *, lock: bool = False
) -> GoogleBuild:
    row = await store.build_row(
        session, project, location, x.uuid_of(build_id, "The build"), lock=lock
    )
    if row is None:
        raise v.missing(
            f"Build not found: projects/{project}/locations/{location}/builds/{build_id}."
        )
    return row


async def get(
    call: Call, prefix: str | None, project: str, location: str, build_id: str
) -> dict[str, Any]:
    _location_ok(call, project, location)
    row = await _build(call.session, project, location, build_id)
    x.check_visible(prefix, row.function_id, row.owner_prefix)
    return j.build_json(row)


async def list_builds(
    call: Call, prefix: str | None, project: str, location: str, query: dict[str, str]
) -> dict[str, Any]:
    _location_ok(call, project, location)
    if query.get("filter"):
        raise v.later(FILTER)
    size, token = v.page_of(query)
    after = v.instant(token, "pageToken") if token else None
    rows = await store.build_page(call.session, project, location, after, size + 1)
    shown = [row for row in rows[:size] if x.may_see(prefix, row.function_id, row.owner_prefix)]
    out: dict[str, Any] = {"builds": [j.build_json(row) for row in shown]}
    if len(rows) > size:
        out["nextPageToken"] = v.stamp(rows[size - 1].create_time)
    return out


async def cancel(
    call: Call, prefix: str | None, project: str, location: str, build_id: str
) -> dict[str, Any]:
    _location_ok(call, project, location)
    row = await _build(call.session, project, location, build_id, lock=True)
    x.check_visible(prefix, row.function_id, row.owner_prefix)
    if row.status in store.ACTIVE_BUILDS:
        if row.status == "QUEUED":
            await finish(call.session, row, "CANCELLED", call.now, "The build was cancelled.")
        else:
            row.cancel_requested = True
    return j.build_json(row)


async def retry(
    call: Call, prefix: str | None, project: str, location: str, build_id: str
) -> dict[str, Any]:
    fn = GoogleFunctionsSettings()
    _on(fn)
    _location_ok(call, project, location)
    row = await _build(call.session, project, location, build_id)
    x.check_visible(prefix, row.function_id, row.owner_prefix)
    if row.status not in TERMINAL:
        raise v.precondition("Only a build that has ended can be retried.")
    if row.function_id:
        raise v.later("A function's build is not retried on its own: deploy the function again.")
    await check_busy(call.session, fn)
    new = await store.new_build(
        call.session,
        project,
        location,
        str(uuid.uuid4()),
        dict(row.body),
        call.now,
        owner_prefix=prefix or "",
    )
    handoff.handoff(new.build_id)
    op = await store.new_operation(
        call.session,
        "cloudbuild",
        x.operation_name(project, location, new.build_id),
        {"build": j.build_json(new)},
        call.now,
    )
    return j.operation_json(op)


async def approve(
    call: Call, prefix: str | None, project: str, location: str, build_id: str
) -> dict[str, Any]:
    """Approvals are refused, so the build is never waiting for one."""
    raise v.later(APPROVAL)


async def start_function_build(
    call: Call,
    fn: GoogleFunctionsSettings,
    prefix: str,
    project: str,
    location: str,
    row: GoogleFunction,
    verb: str,
) -> dict[str, Any]:
    """Makes the build of a function's source with its runtime's image. Its operation is the build's
    ID."""
    config = row.body
    token = config["buildConfig"]["source"]["storageSource"]["object"]
    runtime = config["buildConfig"]["runtime"]
    await check_busy(call.session, fn)
    build_id = str(uuid.uuid4())
    body = {
        "source": {"storageSource": {"object": token}},
        "steps": [
            {
                "name": fn.google_functions_runtimes[runtime],
                "id": "function",
                "entrypoint": "",
                "dir": "",
                "args": [config["buildConfig"]["entryPoint"]],
                "env": [
                    f"{k}={val}"
                    for k, val in config["buildConfig"].get("environmentVariables", {}).items()
                ],
            }
        ],
        "timeout": f"{fn.google_functions_build_minutes * 60}s",
        "tags": [row.function_id],
    }
    await uploads.upload_for(call.session, token, project, None, call.now)
    await store.keep_upload(call.session, token)
    await store.new_build(
        call.session,
        project,
        location,
        build_id,
        body,
        call.now,
        function_id=row.function_id,
        owner_prefix=prefix,
    )
    handoff.handoff(build_id)
    row.build_id = build_id
    row.update_time = call.now
    target = x.function_name(project, location, row.function_id)
    metadata = j.function_metadata(
        verb,
        target,
        x.build_name(project, location, build_id),
        {**config, "name": target},
        call.now,
    )
    op = await store.new_operation(
        call.session, "functions", x.operation_name(project, location, build_id), metadata, call.now
    )
    return j.operation_json(op)


async def cancel_for(session: AsyncSession, project: str, location: str, function_id: str) -> None:
    """Asks every build of a function to stop, for when the function is deleted."""
    query = select(GoogleBuild).where(
        GoogleBuild.project == project,
        GoogleBuild.location == location,
        GoogleBuild.function_id == function_id,
        GoogleBuild.status.in_(store.ACTIVE_BUILDS),
    )
    for row in (await session.execute(query)).scalars():
        row.cancel_requested = True


async def finish(
    session: AsyncSession, row: GoogleBuild, status: str, now: datetime, message: str = ""
) -> None:
    """Ends a build with a final status, and closes its operation and, for a function, the function.

    The build runner calls this once per build. A function whose build is no longer its latest
    build keeps its state, so an old build cannot overwrite a newer deploy.
    """
    if status not in TERMINAL:
        raise ValueError("finish takes a final status only.")
    row.status = status
    row.finish_time = now
    ok = status == "SUCCESS"
    name = x.operation_name(row.project, row.location, row.build_id)
    error = (
        None
        if ok
        else {
            "code": CODES[status],
            "message": message or "The build did not succeed.",
            "details": [],
        }
    )
    if row.function_id:
        fn = await store.function_row(session, row.project, row.location, row.function_id)
        if fn is not None and fn.build_id == row.build_id:
            fn.state = "ACTIVE" if ok else "FAILED"
            fn.update_time = now
        op = await store.operation_row(session, "functions", name)
        response = j.function_json(fn, row.project, row.location) if ok and fn is not None else None
    else:
        op = await store.operation_row(session, "cloudbuild", name)
        response = (
            {
                "@type": "type.googleapis.com/google.devtools.cloudbuild.v1.Build",
                **j.build_json(row),
            }
            if ok
            else None
        )
    assert op is not None  # a build and its function build always keep their operation
    op.done = True
    op.response = response
    op.error = error
