"""Google Identity Platform and its token service, on our own server and port.

The request decides the call: `/v1/accounts:*`, `/v1/token`, `/v2/accounts/*`, the project calls
under `/v1/projects/{p}/accounts` and `/v2/projects/{p}/...`, and the legacy `/identitytoolkit/v3/`
names. The official Python client (firebase-admin) and the JavaScript client speak these calls over
REST, so they need only the address and the key.

Shape of the modules: google_routes says which call it is, google_projects says which project and
who may use it, google_accounts / google_signin / google_admin / google_totp / google_tokens do the
calls, google_lockout counts wrong tries, google_mail sends codes, google_values makes the JSON.
Every call runs in one transaction, which is undone when a Refused is raised.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import parse_qsl

from starlette.responses import Response

from app.cloud import google_hosts
from app.cloud.call import Call, Refused
from app.cloud.identity import SWITCHED_OFF
from app.cloud.identity import google_accounts as accounts
from app.cloud.identity import google_admin as admin
from app.cloud.identity import google_routes as routes
from app.cloud.identity import google_signin as signin
from app.cloud.identity import google_tokens as tokens
from app.cloud.identity import google_totp as totp
from app.cloud.identity import google_values as values
from app.cloud.identity.google_projects import (
    Ctx,
    admin_key,
    admin_project,
    by_api_key,
    check_project,
)
from app.cloud.identity.settings_google import IdentityGoogleSettings

OFF = "Identity Platform is off on this server. Set IDENTITY_GOOGLE_ENABLED=true to turn it on."
INTERNAL = Refused("INTERNAL_ERROR", "The server failed. Try again.", 500)
STORE = Refused("INVALID_ARGUMENT", "A value holds a character that cannot be stored.")
IDENTITY_OFF = Refused("UNAVAILABLE", SWITCHED_OFF, 503)
Handler = Callable[[Call, Ctx], Awaitable[dict[str, Any] | Refused]]
HANDLERS: dict[str, Handler] = {
    "sign_up": signin.sign_up,
    "sign_in_password": signin.sign_in_password,
    "sign_in_custom": signin.sign_in_custom,
    "sign_in_link": signin.sign_in_link,
    "lookup_self": accounts.lookup_self,
    "update_self": accounts.update_self,
    "delete_self": accounts.delete_self,
    "send_code": accounts.send_code,
    "reset_password": accounts.reset_password,
    "create_auth_uri": accounts.create_auth_uri,
    "mfa_enroll_start": totp.enroll_start,
    "mfa_enroll_finish": totp.enroll_finish,
    "mfa_withdraw": totp.withdraw,
    "mfa_sign_in_start": totp.sign_in_start,
    "mfa_sign_in_finish": totp.sign_in_finish,
    "refresh_token": tokens.refresh,
    "certificates": tokens.certificates,
    "jwks": tokens.jwks,
    "password_policy": admin.password_policy,
    "admin_create": admin.create,
    "admin_lookup": admin.lookup,
    "admin_list": admin.listing,
    "admin_update": admin.update,
    "admin_delete": admin.delete,
    "admin_batch_delete": admin.batch_delete,
    "admin_batch_create": admin.batch_create,
    "admin_link": admin.admin_link,
    "initialize": admin.initialize,
    "get_config": admin.get_config,
    "update_config": admin.update_config,
}
# The calls that need no project: the certificates and the JWK, which are public.
PUBLIC = frozenset({"certificates", "jwks"})


def claims(raw_path: str, headers: Mapping[str, str]) -> bool:
    """Whether the address is one of Identity Platform's, for a Host that names it or none."""
    return routes.claims(raw_path) and google_hosts.only(headers, "identitytoolkit")


def render(refused: Refused, request_id: str) -> Response:
    del request_id
    return values.error_response(refused)


def _query(raw: str) -> dict[str, str]:
    """The first value of each name in the query. A repeated name keeps the first."""
    found: dict[str, str] = {}
    for name, value in parse_qsl(raw, keep_blank_values=True):
        found.setdefault(name, value)
    return found


async def _project_for(call: Call, route: routes.Route, query: dict[str, str]) -> Any:
    """The project row of the call, and the key check of the admin calls."""
    if route.name == "initialize":
        key = await admin_key(call)
        check_project(key, route.project or "")
        return None
    if route.admin:
        return await admin_project(call, route)
    if route.name in PUBLIC:
        return None
    return await by_api_key(call.session, query.get("key"))


async def answer(call: Call) -> Response:
    """Answers one call. Refused is returned as the cloud's error, and the count of a wrong try is
    kept because the handler returns the refusal instead of raising it."""
    if not IdentityGoogleSettings().identity_google_enabled:
        raise Refused("OPERATION_NOT_ALLOWED", OFF, 400)
    route = routes.resolve(call.request.method, call.request.raw_path)
    if route.name == "refuse":
        raise Refused("OPERATION_NOT_ALLOWED", route.reason, 400)
    query = _query(call.request.query)
    raw = call.request.body
    body = {} if route.name == "refresh_token" else values.parse_object(raw)
    project = await _project_for(call, route, query)
    ctx = Ctx(route=route, body=body, query=query, project=project, raw=raw)
    result = await HANDLERS[route.name](call, ctx)
    if isinstance(result, Refused):
        return values.error_response(result)
    return Response(json.dumps(result, separators=(",", ":")), 200, media_type="application/json")
