"""Google Cloud Functions (2nd gen) and Cloud Build, as their REST calls.

The request's address picks the API: `/v2/.../functions`, `/v2/.../operations` and
`/v2/.../runtimes`
are Cloud Functions, and `/v1/projects/.../builds` and `/v1/projects/.../operations` are Cloud
Build.
The upload URL, `/google/functions/uploads/<token>`, takes no Google sign-in: its token is the key.

The REST form only, which the official clients use with `transport="rest"`. A call this server does
not have is refused with a sentence that says what to do instead.

The server must ask this part before the other Google parts, because the Cloud Tasks part also
claims `/v2/projects/.../locations/...`.
"""

import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote

from starlette.responses import Response

from app.cloud import auth, google_hosts
from app.cloud.call import Call, Refused
from app.cloud.compute import google_build_triggers as triggers
from app.cloud.compute import google_functions_builds as builds
from app.cloud.compute import google_functions_calls as calls
from app.cloud.compute import google_functions_ops as ops
from app.cloud.compute import google_functions_uploads as uploads
from app.cloud.compute import google_functions_v1 as gen1
from app.cloud.compute import google_functions_values as x
from app.cloud.compute import google_gen1_calls as gen1_calls
from app.cloud.topics import google_values as v

FUNCTIONS = re.compile(r"/v2/projects/[^/]+/locations/[^/]+/(functions|operations|runtimes)(/|:|$)")
BUILDS = re.compile(r"/v1/projects/[^/]+(/locations/[^/]+)?/(builds|triggers)(/|:|$)")
# A named build operation only: the bare list and Memorystore's own operation names (sql) are not
# ours.
BUILD_OPS = re.compile(
    r"/v1/projects/[^/]+/locations/[^/]+/operations/(?!operation-[0-9a-f]{32}(:cancel)?$)[^/:]+(:[a-z]+)?$"
)
OPERATION_LOCATION = re.compile(r"/v1/projects/[^/]+/locations/([^/]+)/operations/")
UPLOAD = re.compile(r"/google/functions/uploads/[a-f0-9]{32}$")
GEN1 = re.compile(r"/v1/projects/[^/]+/locations/[^/]+/functions(/|:|$)")
INTERNAL = Refused("INTERNAL", "The server failed. Try again.", 500)
STORE = Refused("INVALID_ARGUMENT", "A value holds a character that cannot be stored.", 400)
IAM = "Access policies are not built: this server has no IAM, so no policy is kept."
UPGRADE = "Function upgrades are not built: deploy the function again with the new settings."
DETACH = "Detaching a function is not built: delete the function instead."
LATER_VERBS = {
    "detachFunction": DETACH,
    "rollbackFunctionUpgradeTraffic": UPGRADE,
    "redirectFunctionUpgradeTraffic": UPGRADE,
    "setupFunctionUpgradeConfig": UPGRADE,
    "abortFunctionUpgrade": UPGRADE,
    "commitFunctionUpgrade": UPGRADE,
    "commitFunctionUpgradeAsGen2": UPGRADE,
}
IAM_VERBS = ("getIamPolicy", "setIamPolicy", "testIamPermissions")


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return google_hosts.only(headers, "cloudfunctions", "cloudbuild") and any(
        pattern.match(raw_path)
        for pattern in (FUNCTIONS, BUILDS, BUILD_OPS, UPLOAD, GEN1, gen1_calls.WEBHOOK)
    )


def defers_to_secrets(raw_path: str, headers: Mapping[str, str], region: str) -> bool:
    """Whether a call is an operation of our own region that Secret Manager answers: its operations
    are in that region too, so with no Host that names an API this part gives the call up (the
    server then asks the secrets part)."""
    found = OPERATION_LOCATION.match(raw_path)
    return (
        found is not None
        and found.group(1) == region
        and BUILD_OPS.match(raw_path) is not None
        and google_hosts.named(headers) is None
    )


def _unknown() -> Refused:
    return Refused("NOT_FOUND", "This Cloud Functions or Cloud Build call is not known.", 404)


def _body(call: Call) -> dict[str, Any]:
    return v.parse(call.request.body)


async def _functions(call: Call, prefix: str | None) -> dict[str, Any]:
    segments, verb = x.parts_of(call.request.raw_path)
    project, location, kind = segments[2], segments[4], segments[5]
    method = call.request.method
    query = v.query_of(call.request.query)
    if kind == "runtimes":
        if method != "GET" or len(segments) != 6 or verb:
            raise _unknown()
        return await calls.runtimes(call, prefix, project, location, query)
    if kind == "operations":
        if method != "GET" or verb:
            raise _unknown()
        if len(segments) == 6:
            return await ops.list_operations(call, prefix, project, location, query)
        if len(segments) == 7:
            return await ops.get(call, prefix, "functions", project, location, segments[6])
        raise _unknown()
    if len(segments) == 6:
        if verb == "":
            if method == "GET":
                return await calls.list_functions(call, prefix, project, location, query)
            if method == "POST":
                function_id = v.text_of(query.get("functionId", ""), "functionId", 64)
                return await calls.create(call, prefix, project, location, function_id, _body(call))
        if verb == "generateUploadUrl" and method == "POST":
            return await uploads.generate(call, prefix, project, location, _body(call))
        raise _unknown()
    if len(segments) != 7:
        raise _unknown()
    function_id = segments[6]
    if verb == "":
        if method == "GET":
            return await calls.get(call, prefix, project, location, function_id)
        if method == "PATCH":
            return await calls.patch(
                call, prefix, project, location, function_id, _body(call), query
            )
        if method == "DELETE":
            return await calls.delete(call, prefix, project, location, function_id)
        raise _unknown()
    if verb == "generateDownloadUrl" and method == "POST":
        return await calls.generate_download(call, prefix, project, location, function_id)
    if verb in IAM_VERBS:
        raise v.later(IAM)
    if verb in LATER_VERBS:
        raise v.later(LATER_VERBS[verb])
    raise _unknown()


async def _builds(call: Call, prefix: str | None) -> dict[str, Any]:
    segments, verb = x.parts_of(call.request.raw_path)
    method = call.request.method
    query = v.query_of(call.request.query)
    if segments[3] == "locations":
        project, location, kind, rest = segments[2], segments[4], segments[5], segments[6:]
    else:
        project, location, kind, rest = segments[2], "global", segments[3], segments[4:]
    if kind == "operations":
        if method == "GET" and verb == "":
            found = await gen1.op_get(call, prefix, project, location, rest[0])
            if found is not None:
                return found
            return await ops.get(call, prefix, "cloudbuild", project, location, rest[0])
        if method == "POST" and verb == "cancel":
            return await ops.cancel(call, prefix, project, location, rest[0])
        raise _unknown()
    if kind == "triggers":
        return await triggers.route(call, prefix, project, location, rest, verb)
    if not rest:
        if verb == "" and method == "GET":
            return await builds.list_builds(call, prefix, project, location, query)
        if verb == "" and method == "POST":
            return await builds.create(call, prefix, project, location, _body(call))
        raise _unknown()
    if len(rest) != 1:
        raise _unknown()
    build_id = rest[0]
    if verb == "" and method == "GET":
        return await builds.get(call, prefix, project, location, build_id)
    actions = {"cancel": builds.cancel, "retry": builds.retry, "approve": builds.approve}
    if method == "POST" and verb in actions:
        return await actions[verb](call, prefix, project, location, build_id)
    raise _unknown()


async def answer(call: Call) -> Any:
    """Answers one call, or returns a `gen1_calls.Pending` for a call that waits for its 1st gen
    run.

    A Pending is answered by `gen1_calls.finish` after the call's transaction ends.
    """
    raw = call.request.raw_path
    if UPLOAD.match(raw):
        token = raw.rsplit("/", 1)[-1]
        if call.request.method == "PUT":
            return await uploads.serve_put(call, token)
        if call.request.method == "GET":
            return await uploads.serve_get(call, token)
        raise _unknown()
    webhook = gen1_calls.WEBHOOK.match(raw)
    if webhook is not None:
        project, location, function_id = (unquote(part) for part in webhook.groups())
        return await gen1_calls.webhook(call, project, location, function_id)
    if GEN1.match(raw) is not None:
        caller = await auth.google_caller(call, "cloudfunctions")
        segments, verb = x.parts_of(raw)
        if verb == "call":
            if call.request.method != "POST" or len(segments) != 7:
                raise _unknown()
            return await gen1_calls.call_function(
                call, caller.function_prefix, segments[2], segments[4], segments[6], _body(call)
            )
        return Response(
            json.dumps(await gen1.route(call, caller.function_prefix, segments, verb)),
            200,
            media_type="application/json",
        )
    build_api = BUILDS.match(raw) is not None or BUILD_OPS.match(raw) is not None
    caller = await auth.google_caller(call, "cloudbuild" if build_api else "cloudfunctions")
    if build_api:
        result = await _builds(call, caller.function_prefix)
    else:
        result = await _functions(call, caller.function_prefix)
    return Response(json.dumps(result), 200, media_type="application/json")


def render(refused: Refused, request_id: str) -> Response:
    body = {"error": {"code": refused.status, "message": refused.message, "status": refused.code}}
    return Response(json.dumps(body), refused.status, media_type="application/json")
