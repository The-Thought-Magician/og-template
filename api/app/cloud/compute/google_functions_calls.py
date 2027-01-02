"""The Cloud Functions (2nd gen) calls: create, get, list, patch and delete, and the runtime list.

A deploy is a build of the uploaded source. Create and patch return an operation that is done when
the build is, see google_functions_builds.py. Delete finishes at once, because a function has no
container of its own to stop here.
"""

import uuid
from typing import Any

from app.cloud.call import Call, Refused
from app.cloud.compute import google_functions_builds as builds
from app.cloud.compute import google_functions_json as j
from app.cloud.compute import google_functions_spec as spec
from app.cloud.compute import google_functions_store as store
from app.cloud.compute import google_functions_uploads as uploads
from app.cloud.compute import google_functions_values as x
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.compute.tables_google_functions import GoogleFunction
from app.cloud.containers.settings_containers import ContainerSettings
from app.cloud.topics import google_values as v

OFF = (
    "Functions are off on this server: set GOOGLE_FUNCTIONS_ENABLED=true, and "
    "CLOUD_RUN_CONTAINERS=true to run them."
)
FULL = (
    "This location has as many functions as the server allows: delete one, or raise "
    "GOOGLE_FUNCTIONS_MAX_FUNCTIONS."
)
FILTER = "Function filters are not built: every function the key may see is listed."
ORDER = "Function ordering is not built: functions are listed by name."
RUNTIME_FILTER = "Runtime filters are not built: every runtime of this server is listed."
UPDATABLE = {"description", "labels", "buildConfig", "serviceConfig"}
BUSY = ("DEPLOYING", "DELETING")
DENIED = "This key may not use that name."


def _on() -> GoogleFunctionsSettings:
    fn = GoogleFunctionsSettings()
    if not fn.google_functions_enabled or not ContainerSettings().cloud_run_containers:
        raise v.precondition(OFF)
    return fn


def _limits() -> dict[str, float]:
    containers = ContainerSettings()
    return {"memory_mb": containers.container_max_memory_mb, "cpus": containers.container_max_cpus}


def _name_ok(prefix: str | None, function_id: str) -> None:
    """A key sees and uses only the function names that start with its prefix."""
    if not x.may_see(prefix, function_id):
        raise Refused("PERMISSION_DENIED", DENIED, 403)


async def _row(call: Call, project: str, location: str, function_id: str) -> GoogleFunction:
    row = await store.function_row(call.session, project, location, function_id)
    if row is None:
        raise v.missing(f"Function not found: {x.function_name(project, location, function_id)}.")
    return row


async def create(
    call: Call,
    prefix: str | None,
    project: str,
    location: str,
    function_id: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    fn = _on()
    x.check_location(call, project, location)
    x.function_id_of(function_id)
    if prefix is None:
        raise Refused("PERMISSION_DENIED", DENIED, 403)
    _name_ok(prefix, function_id)
    if await store.function_row(call.session, project, location, function_id) is not None:
        raise v.exists(
            f"Function already exists: {x.function_name(project, location, function_id)}."
        )
    if (
        await store.function_count(call.session, project, location)
        >= fn.google_functions_max_functions
    ):
        raise Refused("RESOURCE_EXHAUSTED", FULL, 429)
    config = spec.function_body(body, _limits(), fn)
    token = config["buildConfig"]["source"]["storageSource"]["object"]
    source = await uploads.upload_for(call.session, token, project, location, call.now)
    if source.expires_at is None:
        raise v.precondition(
            "This source archive is already used by a function: send a new archive."
        )
    row = await store.new_function(call.session, project, location, function_id, config, call.now)
    return await builds.start_function_build(call, fn, prefix, project, location, row, "create")


async def get(
    call: Call, prefix: str | None, project: str, location: str, function_id: str
) -> dict[str, Any]:
    x.check_location(call, project, location)
    _name_ok(prefix, function_id)
    return j.function_json(await _row(call, project, location, function_id), project, location)


async def list_functions(
    call: Call, prefix: str | None, project: str, location: str, query: dict[str, str]
) -> dict[str, Any]:
    x.check_location(call, project, location)
    if query.get("filter"):
        raise v.later(FILTER)
    if query.get("orderBy"):
        raise v.later(ORDER)
    size, token = v.page_of(query)
    if prefix is None:
        return {"functions": [], "unreachable": []}
    rows = await store.function_page(call.session, project, location, prefix, token, size + 1)
    out: dict[str, Any] = {
        "functions": [j.function_json(row, project, location) for row in rows[:size]],
        "unreachable": [],
    }
    if len(rows) > size:
        out["nextPageToken"] = rows[size - 1].function_id
    return out


async def patch(
    call: Call,
    prefix: str | None,
    project: str,
    location: str,
    function_id: str,
    body: dict[str, Any],
    query: dict[str, str],
) -> dict[str, Any]:
    fn = _on()
    x.check_location(call, project, location)
    _name_ok(prefix, function_id)
    row = await _row(call, project, location, function_id)
    if row.state in BUSY:
        raise v.precondition("The function is busy: wait for its operation to finish.")
    fields = (
        v.mask_of(query["updateMask"])
        if "updateMask" in query
        else {k for k in body if k != "name"}
    )
    for field in fields:
        if "." in field:
            raise v.later(
                "Update one section at a time: name buildConfig or serviceConfig, not its fields."
            )
    if not fields <= UPDATABLE:
        raise v.later(
            "Only description, labels, buildConfig and serviceConfig can be updated: the others "
            "are not built."
        )
    merged = dict(row.body)
    for field in fields:
        if field in body:
            merged[field] = body[field]
    config = spec.function_body(merged, _limits(), fn)
    old = row.body["buildConfig"]["source"]["storageSource"]["object"]
    token = config["buildConfig"]["source"]["storageSource"]["object"]
    if token != old:
        source = await uploads.upload_for(call.session, token, project, location, call.now)
        if source.expires_at is None:
            raise v.precondition(
                "This source archive is already used by a function: send a new archive."
            )
        await store.drop_upload(call.session, old)
    row.body = config
    row.state = "DEPLOYING"
    row.update_time = call.now
    return await builds.start_function_build(
        call, fn, prefix or "", project, location, row, "update"
    )


async def delete(
    call: Call, prefix: str | None, project: str, location: str, function_id: str
) -> dict[str, Any]:
    x.check_location(call, project, location)
    _name_ok(prefix, function_id)
    row = await _row(call, project, location, function_id)
    await builds.cancel_for(call.session, project, location, function_id)
    await store.drop_upload(
        call.session, row.body["buildConfig"]["source"]["storageSource"]["object"]
    )
    await call.session.delete(row)
    op_id = str(uuid.uuid4())
    target = x.function_name(project, location, function_id)
    metadata = j.function_metadata("delete", target, "", {"name": target}, call.now)
    op = await store.new_operation(
        call.session, "functions", x.operation_name(project, location, op_id), metadata, call.now
    )
    op.done = True
    op.response = {"@type": "type.googleapis.com/google.protobuf.Empty"}
    return j.operation_json(op)


async def runtimes(
    call: Call, prefix: str | None, project: str, location: str, query: dict[str, str]
) -> dict[str, Any]:
    """The runtimes this server has an image for. Only those can be deployed."""
    fn = GoogleFunctionsSettings()
    x.check_location(call, project, location)
    if query.get("filter"):
        raise v.later(RUNTIME_FILTER)
    items = [
        {"name": name, "displayName": name, "environment": "GEN_2"}
        for name in sorted(fn.google_functions_runtimes)
    ]
    return {"runtimes": items}


async def generate_download(
    call: Call, prefix: str | None, project: str, location: str, function_id: str
) -> dict[str, Any]:
    x.check_location(call, project, location)
    _name_ok(prefix, function_id)
    row = await _row(call, project, location, function_id)
    return await uploads.download_url(
        call, row.body["buildConfig"]["source"]["storageSource"]["object"]
    )
