"""Google Cloud Secret Manager calls (`/v1/projects/...`), and the token address `/google/token`.

The REST form only: the official client is told `transport="rest"`, because gRPC is not served.
The shape of the modules: google_path reads the address, google_secrets does the secrets and their
versions, google_backups does backups, operations and locations, google_values makes the JSON.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from starlette.responses import Response

from app.cloud import auth, google_hosts
from app.cloud.call import Call, Refused
from app.cloud.mailai.google_path import PREFIX as VERTEX_PREFIX
from app.cloud.secrets import google_backups as backups
from app.cloud.secrets import google_path as paths
from app.cloud.secrets import google_secrets as secrets
from app.cloud.secrets import google_values as values
from app.cloud.secrets import google_versions as versions
from app.cloud.secrets import signin
from app.cloud.topics.google import PUBSUB

PREFIX = "/v1/projects/"
TOKEN = "/google/token"
INTERNAL = Refused("INTERNAL", "The server failed. Try again.", 500)
STORE = Refused("INVALID_ARGUMENT", "A value holds a character that cannot be stored.")
Handler = Callable[[Call, auth.Caller, paths.Route], Awaitable[dict[str, Any]]]
HANDLERS: dict[str, Handler] = {
    "create_secret": secrets.create_secret,
    "list_secrets": secrets.list_secrets,
    "get_secret": secrets.get_secret,
    "update_secret": secrets.update_secret,
    "delete_secret": secrets.delete_secret,
    "add_version": versions.add_version,
    "refuse_rotation": secrets.refuse_rotation,
    "refuse_iam": secrets.refuse_iam,
    "list_versions": versions.list_versions,
    "get_version": versions.get_version,
    "access_version": versions.access_version,
    "change_version": versions.change_version,
    "create_backup": backups.create_backup,
    "list_backups": backups.list_backups,
    "get_backup": backups.get_backup,
    "update_backup": backups.update_backup,
    "delete_backup": backups.delete_backup,
    "restore_backup": backups.restore_backup,
    "list_operations": backups.list_operations,
    "get_operation": backups.get_operation,
    "cancel_operation": backups.cancel_operation,
    "get_location": backups.get_location,
    "list_locations": backups.list_locations,
}


def matches(raw_path: str, headers: Mapping[str, str]) -> bool:
    """Secret Manager's addresses. The Pub/Sub and Vertex AI addresses start the same way, so
    they are left to their own services, which claim them first, and are not claimed here. The
    token address is shared by every Google API, so no Host stops it."""
    if raw_path == TOKEN:
        return True
    if not raw_path.startswith(PREFIX) or not google_hosts.only(headers, "secretmanager"):
        return False
    return PUBSUB.match(raw_path) is None and VERTEX_PREFIX.match(raw_path) is None


async def answer(call: Call) -> Response:
    if call.request.raw_path == TOKEN:
        return await signin.google_token(call)
    caller = await auth.google_caller(call)
    route = paths.route(call.request)
    place = route.place
    if place.location not in (None, call.settings.cloud_region):
        raise values.missing("Location", f"projects/{place.project}/locations/{place.location}")
    result = await HANDLERS[route.action](call, caller, route)
    return Response(json.dumps(result), 200, media_type="application/json")


def render(refused: Refused, request_id: str) -> Response:
    """Google's error object: the HTTP status, the message, and the gRPC status name."""
    error = {"code": refused.status, "message": refused.message, "status": refused.code}
    return Response(json.dumps({"error": error}), refused.status, media_type="application/json")
