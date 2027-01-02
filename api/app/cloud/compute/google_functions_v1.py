"""Cloud Functions 1st gen, the v1 API: create, read, list, change and delete, in the v1 shapes.

A 1st gen function is kept in its own table. Its source is an archive sent to generateUploadUrl, as
for 2nd gen.
A create or a change is a deploy run: the function stays DEPLOYING until the runner ends it
(google_gen1_runner.py),
and its operation is done then. A trigger is either an HTTP one (its webhook is served by
google_gen1_calls.py) or a
Pub/Sub topic publish (the runs are made by google_gen1_runs.py when a message is published). The
REST form only,
as the other Google calls.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.compute import google_functions_json as j
from app.cloud.compute import google_functions_store as store
from app.cloud.compute import google_functions_uploads as uploads
from app.cloud.compute import google_functions_values as x
from app.cloud.compute import google_gen1_runs as runs
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.compute.tables_google_gen1 import GoogleGen1Function
from app.cloud.topics import google_values as v

# The 1st gen memory sizes, and the longest timeout the API gives (seconds).
MEMORY_MB = (128, 256, 512, 1024, 2048, 4096, 8192)
TIMEOUT = re.compile(r"([1-9][0-9]{0,2})s")
TIMEOUT_MAX = 540
INGRESS = ("ALLOW_ALL",)
SECURITY = ("SECURE_ALWAYS", "SECURE_OPTIONAL")
# A Pub/Sub topic, as the full name Google's event trigger takes.
TOPIC = re.compile(r"projects/(" + v.PROJECT.pattern + r")/topics/(" + v.TOPIC_ID.pattern + r")")
# The fields a client may set on a 1st gen function. The others are read-only, or refused with their
# own sentence.
KEPT = (
    "description",
    "runtime",
    "entryPoint",
    "httpsTrigger",
    "eventTrigger",
    "sourceUploadUrl",
    "environmentVariables",
    "labels",
    "timeout",
    "availableMemoryMb",
    "maxInstances",
    "minInstances",
    "ingressSettings",
)
READ_ONLY = ("name", "status", "updateTime", "versionId", "buildId", "buildName")
LATER: dict[str, str] = {
    "sourceArchiveUrl": "Source from a Cloud Storage archive is not built: send the archive with "
    "generateUploadUrl.",
    "sourceRepository": "Source from a repository is not built: send the archive with "
    "generateUploadUrl.",
    "sourceToken": "Source tokens are not built: send the archive with generateUploadUrl.",
    "kmsKeyName": "Customer keys are not built: this server keeps the keys of its own data.",
    "secretEnvironmentVariables": "Secret variables are not built: put plain values in "
    "environmentVariables.",
    "secretVolumes": "Secret volumes are not built.",
    "vpcConnector": "VPC connectors are not built.",
    "vpcConnectorEgressSettings": "VPC connectors are not built.",
    "network": "Networks are not built.",
    "serviceAccountEmail": "Service accounts are not built: builds and boxes run as this server's "
    "own box.",
    "buildServiceAccount": "Service accounts are not built.",
    "buildWorkerPool": "Worker pools are not built.",
    "buildEnvironmentVariables": "Build variables of 1st gen functions are not built.",
    "dockerRegistry": "Image registries are not built for 1st gen functions.",
    "dockerRepository": "Image registries are not built for 1st gen functions.",
    "onDeployUpdatePolicy": "Update policies are not built.",
    "automaticUpdatePolicy": "Update policies are not built.",
}
NOT_KNOWN = "This Cloud Functions 1st gen call is not known."
MAX_PAGE = 1000
MAX_INSTANCES = 3000


def _unknown() -> Refused:
    return Refused("NOT_FOUND", NOT_KNOWN, 404)


def _on(fn: GoogleFunctionsSettings) -> None:
    """A deploy needs the functions on and the container service on, as a build does."""
    runs.check_on()


def _host(call: Call) -> str:
    return call.request.headers.get("host", "")


def _event_trigger(trigger: Any) -> None:
    """A Pub/Sub topic trigger: the event type, the topic, and no retry, which is not built."""
    if not isinstance(trigger, dict):
        raise v.bad("eventTrigger is an object.")
    if trigger.get("eventType") not in runs.EVENT_TYPES:
        raise v.later(
            "Only Pub/Sub topic triggers are built: set eventType to google.pubsub.topic.publish."
        )
    if not isinstance(trigger.get("resource"), str) or not TOPIC.fullmatch(trigger["resource"]):
        raise v.bad(
            "eventTrigger resource is the full name of a topic: projects/PROJECT/topics/TOPIC."
        )
    if trigger.get("service", "pubsub.googleapis.com") != "pubsub.googleapis.com":
        raise v.bad("eventTrigger service is pubsub.googleapis.com for a Pub/Sub trigger.")
    policy = trigger.get("failurePolicy") or {}
    if not isinstance(policy, dict):
        raise v.bad("failurePolicy is an object.")
    if policy.get("retry") is not None:
        raise v.later("Retrying a failed event is not built: an event runs once.")


def _seconds(value: Any) -> None:
    if value is None:
        return
    if not isinstance(value, str) or not TIMEOUT.fullmatch(value) or int(value[:-1]) > TIMEOUT_MAX:
        raise v.bad(f"timeout is a number of seconds with s, from 1s to {TIMEOUT_MAX}s.")


def checked(body: Any, fn: GoogleFunctionsSettings, *, full: bool) -> dict[str, Any]:
    """The fields a function keeps, as the client sent them, each checked. `full` asks for the
    fields a create needs."""
    if not isinstance(body, dict):
        raise v.bad("The function is a JSON object.")
    v.refuse_fields(body, LATER)
    for key in body:
        if key not in KEPT and key not in READ_ONLY and key not in LATER:
            raise v.later(f"The field {key} is not built for 1st gen functions.")
    kept = {key: body[key] for key in KEPT if key in body}
    if "httpsTrigger" in kept and "eventTrigger" in kept:
        raise v.bad("A function has one trigger: httpsTrigger or eventTrigger, not both.")
    if full:
        runtime = v.text_of(body.get("runtime"), "runtime", 64)
        if runtime not in fn.google_functions_runtimes:
            raise v.later(
                f"The runtime {runtime} is not on this server: see GOOGLE_FUNCTIONS_RUNTIMES."
            )
        v.text_of(body.get("entryPoint"), "entryPoint", 256)
        if not isinstance(body.get("httpsTrigger"), dict) and not isinstance(
            body.get("eventTrigger"), dict
        ):
            raise v.bad(
                "A function needs a trigger: httpsTrigger, or eventTrigger for a Pub/Sub topic."
            )
        if "sourceUploadUrl" not in body:
            raise v.later(
                "Source from a repository or an archive address is not built: send the archive "
                "with generateUploadUrl."
            )
    if "eventTrigger" in kept:
        _event_trigger(kept["eventTrigger"])
    if "httpsTrigger" in kept:
        if not isinstance(kept["httpsTrigger"], dict):
            raise v.bad("httpsTrigger is an object.")
        security = kept["httpsTrigger"].get("securityLevel", "SECURE_OPTIONAL")
        if security not in SECURITY:
            raise v.bad("securityLevel is SECURE_ALWAYS or SECURE_OPTIONAL.")
    if kept.get("ingressSettings") not in (None, "", *INGRESS):
        raise v.later("Internal-only ingress is not built: use ALLOW_ALL.")
    memory = kept.get("availableMemoryMb")
    if memory is not None and memory not in MEMORY_MB:
        raise v.bad(f"availableMemoryMb is one of {', '.join(str(m) for m in MEMORY_MB)}.")
    _seconds(kept.get("timeout"))
    for key in ("maxInstances", "minInstances"):
        if key in kept and (
            not isinstance(kept[key], int)
            or isinstance(kept[key], bool)
            or not 0 <= kept[key] <= MAX_INSTANCES
        ):
            raise v.bad(f"{key} is a whole number from 0 to {MAX_INSTANCES}.")
    if "environmentVariables" in kept:
        x.env_of(kept["environmentVariables"], "environmentVariables")
    return kept


def _name_allowed(prefix: str | None, function_id: str) -> None:
    if prefix is None or not function_id.startswith(prefix):
        raise Refused("PERMISSION_DENIED", "This key may not use that name.", 403)


def _time(value: Any) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def function_json(
    row: GoogleGen1Function, project: str, location: str, host: str = ""
) -> dict[str, Any]:
    """The CloudFunction a client reads: the kept fields, with the name, state, time and version.

    An HTTP function's URL is this server's address for it, so it is given only when the request's
    host is known.
    """
    out: dict[str, Any] = dict(row.body)
    out["name"] = x.function_name(project, location, row.function_id)
    out["status"] = row.state
    out["updateTime"] = _time(row.update_time)
    out["versionId"] = "1"
    if host and isinstance(out.get("httpsTrigger"), dict):
        out["httpsTrigger"] = {
            **out["httpsTrigger"],
            "url": f"https://{host}/google/functions/gen1/{project}/{location}/{row.function_id}",
        }
    return out


def _source_token(body: dict[str, Any]) -> str:
    """The upload a function names, from the last part of its upload URL. It must be one of ours."""
    url = str(body.get("sourceUploadUrl", ""))
    return url.rsplit("/", 1)[-1]


async def _row(
    session: AsyncSession, project: str, location: str, function_id: str
) -> GoogleGen1Function | None:
    return await session.scalar(
        select(GoogleGen1Function).where(
            GoogleGen1Function.project == project,
            GoogleGen1Function.location == location,
            GoogleGen1Function.function_id == function_id,
        )
    )


async def _found(
    session: AsyncSession, project: str, location: str, function_id: str, prefix: str | None
) -> GoogleGen1Function:
    row = await _row(session, project, location, function_id)
    if row is None or not x.may_see(prefix, function_id):
        raise v.missing(f"Function not found: {x.function_name(project, location, function_id)}.")
    return row


async def create(
    call: Call, prefix: str | None, project: str, location: str, function_id: str, body: Any
) -> dict[str, Any]:
    fn = GoogleFunctionsSettings()
    _on(fn)
    x.check_location(call, project, location)
    x.function_id_of(function_id)
    _name_allowed(prefix, function_id)
    if await _row(call.session, project, location, function_id) is not None:
        raise v.exists(
            f"Function already exists: {x.function_name(project, location, function_id)}."
        )
    count = await call.session.scalar(
        select(func.count())
        .select_from(GoogleGen1Function)
        .where(GoogleGen1Function.project == project, GoogleGen1Function.location == location)
    )
    if (count or 0) >= fn.google_functions_max_functions:
        raise Refused(
            "RESOURCE_EXHAUSTED",
            "This location has as many functions as the server allows: delete one.",
            429,
        )
    kept = checked(body, fn, full=True)
    source = await uploads.upload_for(
        call.session, _source_token(kept), project, location, call.now
    )
    if source.expires_at is None:
        raise v.precondition(
            "This source archive is already used by a function: send a new archive."
        )
    await store.keep_upload(call.session, source.token)
    row = GoogleGen1Function(
        project=project,
        location=location,
        function_id=function_id,
        owner_prefix=prefix or "",
        state="DEPLOYING",
        body=kept,
        run_id="",
        create_time=call.now,
        update_time=call.now,
    )
    call.session.add(row)
    await call.session.flush()
    return await _deploy(call, project, location, row, "CREATE_FUNCTION")


async def _deploy(
    call: Call, project: str, location: str, row: GoogleGen1Function, kind: str
) -> dict[str, Any]:
    """Starts the deploy run of the function and its operation. The operation is done when the run
    ends."""
    run = await runs.start_run(
        call.session, project, location, row.function_id, "deploy", "", call.now
    )
    row.run_id = run.run_id
    row.state = "DEPLOYING"
    row.update_time = call.now
    await call.session.flush()
    op = await store.new_operation(
        call.session,
        "functions1",
        x.operation_name(project, location, run.run_id),
        {"type": kind, "target": x.function_name(project, location, row.function_id)},
        call.now,
    )
    return j.operation_json(op)


async def get(
    call: Call, prefix: str | None, project: str, location: str, function_id: str
) -> dict[str, Any]:
    row = await _found(call.session, project, location, function_id, prefix)
    return function_json(row, project, location, _host(call))


async def list_functions(
    call: Call, prefix: str | None, project: str, location: str, query: dict[str, str]
) -> dict[str, Any]:
    rows = (
        await call.session.scalars(
            select(GoogleGen1Function)
            .where(GoogleGen1Function.project == project, GoogleGen1Function.location == location)
            .order_by(GoogleGen1Function.id)
        )
    ).all()
    shown = [row for row in rows if x.may_see(prefix, row.function_id)]
    size = query.get("pageSize", "50")
    if not size.isdigit() or not 1 <= int(size) <= MAX_PAGE:
        raise v.bad(f"pageSize is a whole number from 1 to {MAX_PAGE}.")
    token = query.get("pageToken", "0")
    if not token.isdigit() or int(token) > len(shown):
        raise v.bad("pageToken is not one this server gave.")
    start = int(token)
    out: dict[str, Any] = {
        "functions": [
            function_json(row, project, location, _host(call))
            for row in shown[start : start + int(size)]
        ],
        "unreachable": [],
    }
    if start + int(size) < len(shown):
        out["nextPageToken"] = str(start + int(size))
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
    """Changes the fields the update mask names, or every kept field without a mask, and deploys
    again. The source is not sent again."""
    _on(GoogleFunctionsSettings())
    row = await _found(call.session, project, location, function_id, prefix)
    if row.state == "DEPLOYING":
        raise v.precondition("The function is busy: wait for its operation to finish.")
    fields = [item for item in query.get("updateMask", "").split(",") if item]
    if fields:
        candidate = dict(row.body)
        for field in fields:
            top = field.split(".")[0]
            if top not in KEPT or top in ("runtime", "entryPoint", "sourceUploadUrl"):
                raise v.later(f"{field} cannot change on a 1st gen function: deploy it again.")
            if top in body:
                candidate[top] = body[top]
            else:
                candidate.pop(top, None)
    else:
        candidate = {
            **row.body,
            **{
                k: val
                for k, val in body.items()
                if k in KEPT and k not in ("runtime", "entryPoint", "sourceUploadUrl")
            },
        }
    row.body = checked(candidate, GoogleFunctionsSettings(), full=False)
    return await _deploy(call, project, location, row, "UPDATE_FUNCTION")


async def delete(
    call: Call, prefix: str | None, project: str, location: str, function_id: str
) -> dict[str, Any]:
    """Deletes the function and its source at once. A run still going for it ends without a function
    to change."""
    row = await _found(call.session, project, location, function_id, prefix)
    await store.drop_upload(call.session, _source_token(row.body))
    await call.session.delete(row)
    await call.session.flush()
    target = x.function_name(project, location, function_id)
    op = await store.new_operation(
        call.session,
        "functions1",
        x.operation_name(project, location, uuid.uuid4().hex),
        {"type": "DELETE_FUNCTION", "target": target},
        call.now,
    )
    op.done = True
    op.response = {"@type": "type.googleapis.com/google.protobuf.Empty"}
    return j.operation_json(op)


async def generate_upload(
    call: Call, prefix: str | None, project: str, location: str, body: Any
) -> dict[str, Any]:
    """generateUploadUrl: the same archive address as 2nd gen, with only the URL in the answer."""
    if prefix is None:
        raise Refused("PERMISSION_DENIED", "This key may not upload sources.", 403)
    if isinstance(body, dict) and body.get("kmsKeyName"):
        raise v.later(LATER["kmsKeyName"])
    # The body is passed on, so the checks of the upload (the environment, for one) see what the
    # client sent.
    answer = await uploads.generate(
        call, prefix, project, location, body if isinstance(body, dict) else {}
    )
    return {"uploadUrl": answer["uploadUrl"]}


async def op_get(
    call: Call, prefix: str | None, project: str, location: str, op_id: str
) -> dict[str, Any] | None:
    """The operation of a 1st gen change, or None when the name is not one of these (it may be a
    Cloud Build one)."""
    row = await store.operation_row(
        call.session, "functions1", x.operation_name(project, location, op_id)
    )
    if row is None:
        return None
    return j.operation_json(row)


async def route(call: Call, prefix: str | None, segments: list[str], verb: str) -> dict[str, Any]:
    """The 1st gen calls. `segments` is the path split on `/`, as the other Google parts read it."""
    project, location, kind = segments[2], segments[4], segments[5]
    method = call.request.method
    query = v.query_of(call.request.query)
    if kind != "functions":
        raise _unknown()
    if len(segments) == 6:
        if verb == "" and method == "GET":
            return await list_functions(call, prefix, project, location, query)
        if verb == "" and method == "POST":
            body = v.parse(call.request.body)
            name = str(body.get("name", "")) if isinstance(body, dict) else ""
            prefix_name = x.function_name(project, location, "")
            if not name.startswith(prefix_name) or "/" in name[len(prefix_name) :]:
                raise v.bad(f"name is {prefix_name}ID, the name of the function.")
            return await create(call, prefix, project, location, name[len(prefix_name) :], body)
        if verb == "generateUploadUrl" and method == "POST":
            return await generate_upload(
                call, prefix, project, location, v.parse(call.request.body)
            )
        raise _unknown()
    if len(segments) != 7:
        raise _unknown()
    function_id = segments[6]
    if verb in ("getIamPolicy", "setIamPolicy", "testIamPermissions"):
        raise v.later(
            "Access policies are not built: this server has no IAM, so no policy is kept."
        )
    if verb != "":
        raise _unknown()
    if method == "GET":
        return await get(call, prefix, project, location, function_id)
    if method == "PATCH":
        return await patch(
            call, prefix, project, location, function_id, v.parse(call.request.body), query
        )
    if method == "DELETE":
        return await delete(call, prefix, project, location, function_id)
    raise _unknown()
