"""Microsoft Entra identity calls of Microsoft Graph on this server: applications, users, groups and
service principals (with their members, owners, memberOf and delta calls). Any other Graph path is
refused with a plain sentence, so that a client gets an answer and not a 404 from elsewhere. The
token address is answered by app/cloud/identity/azure_signin.py: a Graph client credentials grant
goes to azure_token.py, the Key Vault one goes to app/cloud/secrets/signin.py, and the sign-in
grants
go to the sign-in (azure_login.py, azure_device.py and azure_tokens.py).

Handler interface, as for the other cloud parts (the request and the call are in
app/cloud/call.py):

- `matches(raw_path, headers) -> bool`: is this request a Graph identity call.
- `async answer(call: Call) -> Response`: checks the token, then does the call in `call.session`.
- `render(refused, request_id) -> Response`: the Graph error body and headers.
- `INTERNAL` and `STORE`: the refusals for a crash and for a value Postgres cannot store.
"""

import json
from collections.abc import Mapping
from urllib.parse import unquote

from starlette.responses import Response

from app.cloud.call import Call, Refused
from app.cloud.identity import (
    SWITCHED_OFF,
    azure_apps,
    azure_checks,
    azure_deleted,
    azure_groups,
    azure_me,
    azure_roles,
    azure_signin,
    azure_sp,
    azure_token,
    azure_users,
)

GRAPH_PREFIX = "/v1.0/"
APPLICATIONS = "applications"
USERS = "users"
GROUPS = "groups"
SERVICE_PRINCIPALS = "servicePrincipals"
DIRECTORY = "directory"
DIRECTORY_OBJECTS = "directoryObjects"
CONTACTS = "contacts"  # organizational contacts and devices: refused, as this server keeps neither
DEVICES = "devices"
ME = "me"
DIRECTORY_ROLES = "directoryRoles"
ROLE_TEMPLATES = "directoryRoleTemplates"
BUILT = frozenset(
    {
        APPLICATIONS,
        USERS,
        GROUPS,
        SERVICE_PRINCIPALS,
        DIRECTORY,
        DIRECTORY_OBJECTS,
        CONTACTS,
        DEVICES,
        ME,
        DIRECTORY_ROLES,
        ROLE_TEMPLATES,
    }
)
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("BadRequest", "A value holds a character that cannot be stored.", 400)
IDENTITY_OFF = Refused("ServiceNotAvailable", SWITCHED_OFF, 503)


def _segments(raw_path: str) -> list[str]:
    return [unquote(part) for part in raw_path[len(GRAPH_PREFIX) :].split("/")]


def matches(raw_path: str, headers: Mapping[str, str]) -> bool:
    if azure_signin.route(raw_path) is not None:
        return True
    if not raw_path.startswith(GRAPH_PREFIX):
        return False
    first = _segments(raw_path)[0]
    return first in BUILT


async def answer(call: Call) -> Response:
    if found := azure_signin.route(call.request.raw_path):
        # The sign-in of people and the token, configuration and key addresses answer their own way.
        return await azure_signin.answer(call, *found)
    if not call.settings.identity_azure_enabled:
        raise Refused(
            "ServiceNotAvailable", "The Entra identity calls are off on this server.", 503
        )
    caller = await azure_token.graph_caller(
        call
    )  # raises Refused(401) for a missing or wrong token
    parts = _segments(call.request.raw_path)
    if caller.user_id is not None:
        # A signed-in person's token reaches /me only; the other calls need an application's token.
        if parts[0] == ME:
            return await azure_me.run(call, caller.user_id, parts[1:])
        raise Refused(
            "Authorization_RequestDenied",
            "A signed-in person's token can call /me only on this server.",
            403,
        )
    if parts[0] == ME:
        raise Refused("BadRequest", "/me needs a token of a signed-in person.", 400)
    if parts[0] == DIRECTORY_ROLES:
        return await azure_roles.run(call, parts[1:])
    if parts[0] == ROLE_TEMPLATES:
        return await azure_roles.templates(call, parts[1:])
    if parts[0] == APPLICATIONS:
        return await azure_apps.run(call, parts[1:])
    if parts[0] == USERS:
        return await azure_users.run(call, parts[1:])
    if parts[0] == GROUPS:
        return await azure_groups.run(call, parts[1:])
    if parts[0] == SERVICE_PRINCIPALS:
        return await azure_sp.run(call, parts[1:])
    if parts[0] == DIRECTORY:
        return await azure_deleted.directory_route(call, parts[1:])
    if parts[0] == DIRECTORY_OBJECTS:
        return await azure_checks.directory_object(call, parts[1:])
    # Every name in BUILT is routed above, so what is left is contacts or devices.
    return azure_checks.refuse_contacts(call)


def render(refused: Refused, request_id: str) -> Response:
    """The Graph error body, as the client reads it. The inner error is not confirmed from the
    OpenAPI; see the spec's "Not confirmed" list."""
    body = {
        "error": {
            "code": refused.code,
            "message": refused.message,
            "innerError": {"request-id": request_id, "client-request-id": request_id},
        }
    }
    headers = {"request-id": request_id, "client-request-id": request_id}
    return Response(
        json.dumps(body), refused.status, headers=headers, media_type="application/json"
    )
