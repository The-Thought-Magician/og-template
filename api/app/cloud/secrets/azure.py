"""Azure Key Vault secrets calls (`/secrets`, `/deletedsecrets`), and the Entra addresses."""

import json
import re
from collections.abc import Mapping

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.secrets import azure_vault as vault
from app.cloud.secrets import signin

VAULT_FIRST = frozenset({"secrets", "deletedsecrets"})
TOKEN = re.compile(r"/(?P<tenant>[^/]+)/oauth2/v2\.0/token")
CONFIG = re.compile(r"/(?P<tenant>[^/]+)/v2\.0/\.well-known/openid-configuration")
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("BadParameter", "A value holds a character that cannot be stored.")


def matches(raw_path: str, headers: Mapping[str, str]) -> bool:
    first = raw_path.strip("/").partition("/")[0]
    return first in VAULT_FIRST or bool(TOKEN.fullmatch(raw_path) or CONFIG.fullmatch(raw_path))


async def answer(call: Call) -> Response:
    path = call.request.raw_path
    if found := TOKEN.fullmatch(path):
        return await signin.entra_token(call, found["tenant"])
    if found := CONFIG.fullmatch(path):
        return signin.entra_config(call, found["tenant"])
    try:
        caller = await auth.azure_caller(call)
    except Refused as refused:
        if refused.status != 401:
            raise
        return challenge(call, call.request.request_id)
    return await vault.run(call, caller)


def challenge(call: Call, request_id: str) -> Response:
    """Tells the client where to get a token. Its first call is sent with no token on purpose."""
    login = f"{auth.public_url(call.settings)}/{auth.azure_tenant(call.settings)}"
    value = f'Bearer authorization="{login}", resource="{auth.AZURE_AUDIENCE}"'
    refused = Refused("Unauthorized", "Send a bearer token from the Microsoft login.", 401)
    return render(refused, request_id, {"WWW-Authenticate": value})


def render(refused: Refused, request_id: str, extra: Mapping[str, str] | None = None) -> Response:
    body = {"error": {"code": refused.code, "message": refused.message}}
    headers = {"x-ms-request-id": request_id} | dict(extra or {})
    return Response(
        json.dumps(body), refused.status, headers=headers, media_type="application/json"
    )
