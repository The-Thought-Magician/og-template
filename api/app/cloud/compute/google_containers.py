"""The Google Cloud Run calls (v2, REST): services, worker pools, jobs, revisions and operations.

The request decides the call, as for the other Google parts. `matches` is exact: it claims only the
Cloud Run paths, and the server asks it before the Cloud Tasks part, which claims all of /v2
locations.
A call that this machine cannot do is refused with Google's error shape and one plain sentence; a
path that names nothing in Cloud Run v2 is a 404. Nothing here is accepted and then ignored.

The containers are run by the shared driver (app/cloud/containers) and are off until switched on;
see docs/cloud/compute-google-containers.md.
"""

import json
import re
from collections.abc import Mapping
from typing import Any

from starlette.responses import Response

from app.cloud import auth, google_hosts
from app.cloud.call import Call, Refused
from app.cloud.compute import google_containers_ops as ops
from app.cloud.compute import google_containers_resources as res
from app.cloud.compute.google_containers_names import (
    Scope,
    check_id,
    check_project_location,
    split_path,
)
from app.cloud.compute.settings_google_containers import GoogleContainersSettings
from app.cloud.containers import ContainerSettings
from app.cloud.topics import google_values as v

API = "run"
# The collections we answer: services, worker pools and jobs, plus instances, which are refused.
COLLECTIONS = re.compile(
    r"/v2/projects/[^/]+/locations/[^/]+/(services|workerPools|jobs|instances)(/|:|$)"
)
OWN_OPERATION = re.compile(
    r"/v2/projects/[^/]+/locations/[^/]+/operations/run-[a-f0-9]{32}(:[a-z]+)?$"
)
LOCATION_VERBS = re.compile(
    r"/v2/projects/[^/]+/locations/[^/]+"
    r"(:uploadSource|:exportMetadata|:exportProjectMetadata|:exportImage"
    r"|:exportImageMetadata|/builds:submit)$"
)
# The operations a key made, listed. With no Host this path is Cloud Functions' own list, so only
# the Cloud Run host claims it.
OPERATIONS = re.compile(r"/v2/projects/[^/]+/locations/[^/]+/operations$")
KIND = {"services": "service", "workerPools": "worker_pool", "jobs": "job"}
INTERNAL = Refused("INTERNAL", "The server failed. Try again.", 500)
STORE = Refused("INVALID_ARGUMENT", "A value holds a character that cannot be stored.", 400)
IAM = "Access policies are not built: this server has no IAM, so no policy is kept."
INSTANCES = "Cloud Run instances are not built on this machine: use services, worker pools or jobs."
BUILDS = (
    "Building from source and exporting images are not built on this machine: send a ready image."
)
RUN = (
    "Jobs are not run on this machine: the container driver does not report exit codes, so a run "
    "is refused."
)
IAM_VERBS = ("getIamPolicy", "setIamPolicy", "testIamPermissions")
UNKNOWN = "No such call exists in Cloud Run v2 on this machine."
NO_EXECUTION = "That execution was not found on this machine."


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Exact: the Cloud Run collections, our own operations, and the location calls that this part
    refuses. Only for a Host that names Cloud Run, or none; the operations list needs the Cloud Run
    Host."""
    if google_hosts.named(headers) == "run" and OPERATIONS.match(raw_path) is not None:
        return True
    return google_hosts.only(headers, "run") and (
        COLLECTIONS.match(raw_path) is not None
        or OWN_OPERATION.match(raw_path) is not None
        or LOCATION_VERBS.match(raw_path) is not None
    )


def _body(raw: bytes) -> dict[str, Any]:
    return v.parse(raw)


async def answer(call: Call) -> Response:
    segments, verb = split_path(call.request.raw_path)
    if len(segments) == 4:  # the location with a verb, such as uploadSource or exportImage
        raise v.later(BUILDS)
    project, location = segments[1], segments[3]
    check_project_location(project, location)
    caller = await auth.google_caller(call, API)  # raises Refused when the token is wrong
    scope = Scope(call, caller, GoogleContainersSettings(), ContainerSettings(), project, location)
    query = v.query_of(call.request.query)
    if query.get("validateOnly") == "true":
        raise v.later(
            "Validate-only calls are not built here: send the call to change the resource."
        )
    result = await _route(scope, call.request.method, segments[4:], verb, query, call.request.body)
    return Response(json.dumps(result), 200, media_type="application/json")


def render(refused: Refused, request_id: str) -> Response:
    body = {"error": {"code": refused.status, "message": refused.message, "status": refused.code}}
    return Response(json.dumps(body), refused.status, media_type="application/json")


async def _route(
    scope: Scope, method: str, rest: list[str], verb: str, query: dict[str, str], raw: bytes
) -> dict[str, Any]:
    head = rest[0]
    if head == "instances":
        raise v.later(INSTANCES)
    if head == "operations":
        return await _operations(scope, method, rest[1:], verb, query)
    if head == "builds":
        raise v.later(BUILDS)
    kind = KIND[head]
    if len(rest) == 1:
        if method == "POST":
            return await res.create(scope, kind, query, _body(raw))
        if method == "GET":
            return await res.list_(scope, kind, query)
        raise v.missing(UNKNOWN)
    rid = check_id(kind, rest[1], "The name")
    if verb:
        return await _verb(scope, kind, rid, verb, method)
    tail = rest[2:]
    if not tail:
        return await _resource(scope, method, kind, rid, query, raw)
    if tail[0] == "revisions" and kind != "job":
        return await _revisions(scope, method, kind, rid, tail[1:], query)
    if tail[0] == "executions" and kind == "job" and len(tail) == 1 and method == "GET":
        await res.get(scope, kind, rid)  # the job must exist and be visible to the key
        return {"executions": []}
    if tail[0] == "executions" and kind == "job":
        raise v.missing(NO_EXECUTION)
    raise v.missing(UNKNOWN)


async def _verb(scope: Scope, kind: str, rid: str, verb: str, method: str) -> dict[str, Any]:
    if verb in IAM_VERBS:
        raise v.later(IAM)
    if verb == "run" and kind == "job" and method == "POST":
        raise v.later(RUN)
    raise v.missing(UNKNOWN)


async def _resource(
    scope: Scope, method: str, kind: str, rid: str, query: dict[str, str], raw: bytes
) -> dict[str, Any]:
    if method == "GET":
        return await res.get(scope, kind, rid)
    if method == "PATCH":
        return await res.patch(scope, kind, rid, query, _body(raw))
    if method == "DELETE":
        return await res.delete(scope, kind, rid, query)
    raise v.missing(UNKNOWN)


async def _revisions(
    scope: Scope, method: str, kind: str, rid: str, tail: list[str], query: dict[str, str]
) -> dict[str, Any]:
    if not tail:
        if method == "GET":
            return await res.revision_list(scope, kind, rid, query)
        raise v.missing(UNKNOWN)
    if len(tail) != 1:
        raise v.missing(UNKNOWN)
    revision_id = tail[0]
    if method == "GET":
        return await res.revision_get(scope, kind, rid, revision_id)
    if method == "DELETE":
        return await res.revision_delete(scope, kind, rid, revision_id, query)
    raise v.missing(UNKNOWN)


async def _operations(
    scope: Scope, method: str, rest: list[str], verb: str, query: dict[str, str]
) -> dict[str, Any]:
    if not rest:
        if method == "GET":
            return await ops.list_(scope, query)
        raise v.missing(UNKNOWN)
    op_id = rest[0]
    if verb == "cancel":
        return await ops.cancel(scope, op_id)
    if verb in ("", "wait"):
        if method == "GET" or (method == "POST" and verb == "wait"):
            return await ops.get(scope, op_id)
        if method == "DELETE":
            return await ops.delete(scope, op_id)
    raise v.missing(UNKNOWN)
