"""Sign-in for Azure's monitor calls: a token our token address gave out, for the audience of the
API
the call is to. A token for one API's audience is refused by the others, as the real services do.

The token is read with the public token module and the public server secret, and the key it names is
read from the database; only public names of the auth module are used here.
"""

from typing import Any

from app.cloud import auth, tokens
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.monitor.common import Problem
from app.models import CloudKey

AUDIENCES = {
    "ingest": "https://monitor.azure.com",
    "logs": "https://api.loganalytics.io",
    "metrics": "https://metrics.monitor.azure.com",
    "push": "https://monitoring.azure.com/",
    "arm": "https://management.azure.com/",
}


async def _key_of(call: Call, token: str) -> tuple[dict[str, Any], CloudKey]:
    """The claims of a token of ours, and its key. A token that is not ours, is expired, or whose
    key
    is gone is refused as an invalid token, as the real service refuses a malformed one."""
    try:
        claims = tokens.check(auth.server_secret(call.settings), token, "azure", call.now)
    except tokens.TokenError:
        raise Refused("InvalidAuthenticationToken", "The token is not valid.", 403) from None
    key_id = claims.get("key")
    key = await call.session.get(CloudKey, key_id) if isinstance(key_id, str) else None
    if key is None or key.cloud != "azure":
        raise Refused("InvalidAuthenticationToken", "The key this token was given to is gone.", 403)
    return claims, key


async def caller(call: Call, api: str) -> Caller:
    """The key behind the bearer token, when the token is ours and is for this API's audience.
    A call with no bearer token is refused as not authenticated. The monitor audiences are listed in
    auth.AZURE_AUDIENCES, so a token for one of them is issued by the token address."""
    token = auth.bearer(call.request.headers)
    if token is None:
        raise Refused("AuthenticationFailed", "Send a bearer token from the Microsoft login.", 401)
    claims, key = await _key_of(call, token)
    audience = str(claims.get("aud", "")).rstrip("/")
    if audience != AUDIENCES[api].rstrip("/"):
        raise Refused(
            "InvalidAuthenticationTokenAudience", "The token is for another resource.", 403
        )
    return Caller(
        key.id,
        key.queue_prefix,
        key.group_prefix,
        key.cloud,
        key.secret_prefix,
        key.monitor_prefix,
    )


def allow(caller_: Caller, name: str) -> None:
    """Refuses a name the key's monitor prefix does not cover."""
    if not caller_.may_use_monitor(name):
        raise Problem("denied", "The key may not use this name.")
