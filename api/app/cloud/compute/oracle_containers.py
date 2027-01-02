"""Oracle Cloud Container Instances, API version 20210415: the routes, the sign-in and the error
shape.

The request decides the service by its path, `/20210415/`. Every call is signed
(`auth.oracle_caller`),
and each address is one route: its method, its pattern, and its handler. Oracle's error shape is a
JSON
body with `code` and `message`, and the header `opc-request-id`. The calls are described in
docs/cloud/compute-oracle-containers.md, and what is not confirmed there is marked.
"""

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from urllib.parse import parse_qsl

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.compute import oracle_containers_calls as calls
from app.cloud.compute import oracle_containers_containers as containers
from app.cloud.compute import oracle_containers_work as work
from app.cloud.compute.oracle_containers_common import PREFIX, check_enabled
from app.cloud.topics.oracle_shape import Req, args_of, decode_json, invalid

Handler = Callable[[Req], Awaitable[Response]]
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.", 400)


@dataclass(frozen=True)
class Route:
    method: str
    pattern: re.Pattern[str]
    handler: Handler


def _route(method: str, template: str, handler: Handler) -> Route:
    """`{name}` in the template is one path part; every other character is itself."""
    regex = ""
    for part in re.split(r"(\{\w+\})", template):
        if part.startswith("{") and part.endswith("}"):
            regex += f"(?P<{part[1:-1]}>[^/]+)"
        else:
            regex += re.escape(part)
    return Route(method, re.compile(regex), handler)


INSTANCES = "/containerInstances"
ONE = f"{INSTANCES}/{{containerInstanceId}}"
ROUTES: tuple[Route, ...] = (
    _route("POST", INSTANCES, calls.create_container_instance),
    _route("GET", INSTANCES, calls.list_container_instances),
    _route("GET", ONE, calls.get_container_instance),
    _route("PUT", ONE, calls.update_container_instance),
    _route("DELETE", ONE, calls.delete_container_instance),
    _route("POST", f"{ONE}/actions/changeCompartment", calls.change_container_instance_compartment),
    _route("POST", f"{ONE}/actions/start", calls.start_container_instance),
    _route("POST", f"{ONE}/actions/stop", calls.stop_container_instance),
    _route("POST", f"{ONE}/actions/restart", calls.restart_container_instance),
    _route("GET", "/containerInstanceShapes", containers.list_container_instance_shapes),
    _route("GET", "/containers", containers.list_containers),
    _route("GET", "/containers/{containerId}", containers.get_container),
    _route("PUT", "/containers/{containerId}", containers.update_container),
    _route("POST", "/containers/{containerId}/actions/retrieveLogs", containers.retrieve_logs),
    _route("GET", "/workRequests", work.list_work_requests),
    _route("GET", "/workRequests/{workRequestId}", work.get_work_request),
    _route("GET", "/workRequests/{workRequestId}/logs", work.get_work_request_logs),
    _route("GET", "/workRequests/{workRequestId}/errors", work.get_work_request_errors),
)


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return raw_path.startswith(f"{PREFIX}/")


def _query(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for name, value in parse_qsl(text, keep_blank_values=True):
        if name in found:
            raise invalid("A query parameter is repeated.")
        found[name] = value
    return found


async def answer(call: Call) -> Response:
    # The service switch first: with it off, every call is refused with the same plain sentence.
    check_enabled()
    request = call.request
    path = request.raw_path[len(PREFIX) :]
    other_method = False
    for route in ROUTES:
        match = route.pattern.fullmatch(path)
        if match is None:
            continue
        if route.method != request.method:
            other_method = True
            continue
        who = await auth.oracle_caller(call)
        body = decode_json(request.body)
        req = Req(call, who, args_of(match.groupdict()), _query(request.query), body)
        return await route.handler(req)
    if other_method:
        raise Refused("MethodNotAllowed", "This method is not allowed on this address.", 405)
    raise Refused("NotFound", "There is no such operation.", 404)


def render(refused: Refused, request_id: str) -> Response:
    body = {"code": refused.code, "message": refused.message}
    return Response(
        json.dumps(body),
        refused.status,
        headers={"opc-request-id": request_id},
        media_type="application/json",
    )
