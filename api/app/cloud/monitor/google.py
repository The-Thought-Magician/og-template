"""Google's monitor calls: Cloud Logging (v2) and Cloud Monitoring (v3), over JSON and over gRPC.

The JSON door takes the REST paths, and the gRPC door takes the same calls by their method names.
A gRPC call is turned into the REST method and path it means, with its message as the body (or
the query, for the reads), and it then goes through the same route table, so each operation is
written once. The routes are in google_routes.py, the filter language in google_filter.py, the
query language in google_query.py, the alarm rules in google_alarms.py, and the gRPC tables in
google_grpc.py.
"""

import json
import re
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, unquote

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth, google_hosts
from app.cloud.call import Call, Refused, Request
from app.cloud.monitor import google_alarms, google_grpc, google_routes
from app.cloud.monitor.alarms import Judgement
from app.cloud.monitor.common import KINDS, STATUS_NAMES, Problem, Reply
from app.models import CloudAlarm

NAME = "google"
GRPC_PREFIXES = ("/google.logging.v2.", "/google.monitoring.v3.")
LOGGING_LOCATION = re.compile(r"^/v2/projects/[^/]+/locations/[^/:]+(:[a-zA-Z]+)?$")
CONTENT_TYPE = "application/json; charset=UTF-8"
NAMES: dict[str, tuple[str, int]] = {kind: ("INVALID_ARGUMENT", 400) for kind in KINDS}
NAMES["missing"] = ("NOT_FOUND", 404)
NAMES["exists"] = ("ALREADY_EXISTS", 409)
NAMES["denied"] = ("PERMISSION_DENIED", 403)
NAMES["too_much"] = ("RESOURCE_EXHAUSTED", 429)
NAMES["limit"] = ("RESOURCE_EXHAUSTED", 429)
INTERNAL = Refused("INTERNAL", "The server failed. Try again.", 500)
STORE = Refused("INVALID_ARGUMENT", "A value has a character that cannot be stored.", 400)
# Not confirmed: Google's metric retention is not in the facts file, so points are kept until a
# rule is set here.
RETENTION: tuple[Any, ...] = ()
publish = google_alarms.publish


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the path is a monitor call of Google: a gRPC method, or a REST path of the routes. A
    Host that names another Google API keeps the call away. Cloud Logging's location address is
    also Cloud Tasks' and Cloud Run's, so only a Host that names Logging takes it."""
    if LOGGING_LOCATION.match(raw_path) is not None:
        return google_hosts.named(headers) == "logging"
    if not google_hosts.only(headers, "monitoring", "logging"):
        return False
    if raw_path.startswith(GRPC_PREFIXES):
        return True
    return any(route.pattern.match(raw_path) for route in google_routes.ROUTES)


def _body(request: Request) -> dict[str, Any]:
    if not request.body:
        return {}
    try:
        value = json.loads(request.body)
    except ValueError:
        raise Problem("invalid", "The body is not valid JSON.") from None
    if not isinstance(value, dict):
        raise Problem("invalid", "The body must be a JSON object.")
    return value


def _find(method: str, path: str) -> tuple[google_routes.Route, Mapping[str, str]] | None:
    for route in google_routes.ROUTES:
        if route.method != method:
            continue
        found = route.pattern.match(path)
        if found is not None:
            names = {
                key: unquote(value) for key, value in found.groupdict().items() if value is not None
            }
            return route, names
    return None


async def answer(call: Call) -> dict[str, Any] | Reply:
    request = call.request
    query = parse_qs(request.query, keep_blank_values=True)
    body = _body(request)
    method, path = request.method, request.raw_path
    if path.startswith(GRPC_PREFIXES):
        method, path, query, body = google_grpc.rest_form(path, body)
    found = _find(method, path)
    if found is None:
        raise Refused("NOT_FOUND", "No monitor call has this name.", 404)
    route, names = found
    caller = await auth.google_caller(call, route.api)
    return await route.handler(call, caller, names, body, query)


def respond(body: bytes, status: int, extra: dict[str, str], request: Request) -> Response:
    return Response(body, status_code=status, headers=extra, media_type=CONTENT_TYPE)


def render(refused: Refused, request: Request) -> Response:
    error = {
        "code": refused.status,
        "message": refused.message,
        "status": STATUS_NAMES.get(refused.status, refused.code),
    }
    return Response(
        json.dumps({"error": error}), status_code=refused.status, media_type=CONTENT_TYPE
    )


async def evaluate(session: AsyncSession, alarm: CloudAlarm, now: datetime) -> Judgement:
    return await google_alarms.evaluate(session, alarm, now)


def grpc_services(invoke: Callable[..., Any]) -> list[Any]:
    """The gRPC services of Cloud Logging and Cloud Monitoring, served through `invoke`."""
    return google_grpc.services(invoke)
