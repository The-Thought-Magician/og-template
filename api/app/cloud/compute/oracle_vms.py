"""OCI Compute calls for instances and shapes, API version 20160918 (Core): the routes, the sign-in
and the error shape.

The request is claimed by its path, `/20160918/`, except `/20160918/container/`, which belongs to
the image registry.
Every call is signed (`auth.oracle_caller`). Oracle's error shape is a JSON body with `code` and
`message`, and the
header `opc-request-id`. A Core call this machine does not build is refused with one plain sentence,
and a path
that names nothing in Core is a 404. The calls are in docs/cloud/compute-oracle-vms.md, and what is
not confirmed
there is marked.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.compute import oracle_vms_calls as calls
from app.cloud.topics.oracle_shape import Req, decode_json, invalid

PREFIX = "/20160918"
OFF = "OCI Compute instances are off on this machine: set ORACLE_VMS_ENABLED=true to use them."
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.", 400)
# Core calls of the same service that this machine does not build, named so that the refusal says
# which one.
LATER = {
    "vnicAttachments": "VNIC attachments",
    "volumeAttachments": "Volume attachments",
    "bootVolumeAttachments": "Boot volume attachments",
    "instanceConsoleConnections": "Console connections",
    "instanceMaintenanceEvents": "Maintenance events",
    "computeCapacityReservations": "Capacity reservations",
    "computeHosts": "Dedicated hosts",
    "dedicatedVmHosts": "Dedicated VM hosts",
    "images": "Custom images",
    "firmwareBundles": "Firmware bundles",
    "consoleHistories": "Console history",
}


@dataclass(frozen=True)
class Route:
    method: str
    pattern: re.Pattern[str]
    handler: str


ROUTES: tuple[Route, ...] = (
    Route("POST", re.compile(r"/instances"), "launch"),
    Route("GET", re.compile(r"/instances"), "list"),
    Route("GET", re.compile(r"/instances/(?P<id>[^/]+)"), "get"),
    Route("PUT", re.compile(r"/instances/(?P<id>[^/]+)"), "update"),
    Route("DELETE", re.compile(r"/instances/(?P<id>[^/]+)"), "terminate"),
    Route("POST", re.compile(r"/instances/(?P<id>[^/]+)"), "action"),
    Route("GET", re.compile(r"/shapes"), "shapes"),
)


# The date prefix is shared with identity (users, groups, policies) and SQL (autonomous databases),
# so
# this part claims only its own collections, named here.
COMPUTE_NAMES = frozenset({"instances", "shapes", *LATER})


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    if not raw_path.startswith(PREFIX + "/") or raw_path.startswith(PREFIX + "/container/"):
        return False
    return raw_path[len(PREFIX) + 1 :].partition("/")[0] in COMPUTE_NAMES


def _query(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for name, value in parse_qsl(text, keep_blank_values=True):
        if name in found:
            raise invalid("A query parameter is repeated.")
        found[name] = value
    return found


def _later(path: str) -> Refused | None:
    head = path.strip("/").split("/", 1)[0]
    if head in LATER:
        return Refused("InvalidParameter", f"{LATER[head]} are not built on this machine.", 400)
    return None


async def answer(call: Call) -> Response:
    if not calls.settings().oracle_vms_enabled:
        raise Refused("InvalidParameter", OFF, 400)
    request = call.request
    path = request.raw_path[len(PREFIX) :]
    refused = _later(path)
    if refused is not None:
        raise refused
    other_method = False
    for route in ROUTES:
        match = route.pattern.fullmatch(path)
        if match is None:
            continue
        if route.method != request.method:
            other_method = True
            continue
        who = await auth.oracle_caller(call)
        query = _query(request.query)
        body = decode_json(request.body) if request.method in ("POST", "PUT") else {}
        req = Req(
            call,
            who,
            {key: unquote(value) for key, value in match.groupdict().items()},
            query,
            body,
        )
        return await _dispatch(req, route.handler)
    if other_method:
        raise Refused("MethodNotAllowed", "This method is not allowed on this address.", 405)
    raise Refused("NotFound", "There is no such operation.", 404)


async def _dispatch(req: Req, name: str) -> Response:
    if name == "launch":
        return await calls.launch(req)
    if name == "list":
        return await calls.list_(req)
    if name == "shapes":
        return await calls.list_shapes(req)
    ocid = req.args["id"]
    if name == "get":
        return await calls.get(req, ocid)
    if name == "update":
        return await calls.update(req, ocid)
    if name == "terminate":
        return await calls.terminate(req, ocid)
    action = req.query.get("action", "")
    if not action:
        raise Refused("InvalidParameter", "An instance POST needs an action, such as START.", 400)
    return await calls.action(req, ocid, action)


def render(refused: Refused, request_id: str) -> Response:
    body = {"code": refused.code, "message": refused.message}
    return Response(
        json.dumps(body),
        refused.status,
        headers={"opc-request-id": request_id},
        media_type="application/json",
    )
