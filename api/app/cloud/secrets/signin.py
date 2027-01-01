"""The token addresses: Google's /google/token, and Entra's token and configuration addresses.

Their errors are the OAuth ones, not the cloud's error shape, because that is what the clients
read from a token address.
"""

import json
from urllib.parse import parse_qsl

from starlette.responses import Response

from app.cloud import auth, tokens
from app.cloud.auth import SignInError
from app.cloud.call import Call


def _form(body: bytes) -> dict[str, str]:
    return dict(parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True))


def _json(status: int, data: dict[str, object]) -> Response:
    return Response(
        json.dumps(data),
        status,
        headers={"cache-control": "no-store"},
        media_type="application/json",
    )


def _refused(error: SignInError) -> Response:
    return _json(error.status, {"error": error.error, "error_description": error.description})


async def google_token(call: Call) -> Response:
    """Trades the signed grant of a service account key for a token of ours, for one hour."""
    form = _form(call.request.body)
    if form.get("grant_type") != auth.GRANT_TYPE:
        return _refused(SignInError("unsupported_grant_type", "Use the JWT bearer grant."))
    try:
        key = await auth.google_grant(call, form.get("assertion", ""))
    except SignInError as error:
        return _refused(error)
    token = tokens.issue(auth.server_secret(call.settings), "google", {"key": key.id}, call.now)
    return _json(200, {"access_token": token, "expires_in": 3600, "token_type": "Bearer"})


async def entra_token(call: Call, tenant: str) -> Response:
    """The client credentials grant: a client id and secret for a token to the vault."""
    try:
        key = await auth.azure_client_secret(call, _form(call.request.body), tenant)
    except SignInError as error:
        return _refused(error)
    claims = {"key": key.id, "aud": auth.AZURE_AUDIENCE, "tid": tenant}
    token = tokens.issue(auth.server_secret(call.settings), "azure", claims, call.now)
    return _json(
        200,
        {"token_type": "Bearer", "expires_in": 3600, "access_token": token},
    )


def entra_config(call: Call, tenant: str) -> Response:
    """The OpenID configuration a client reads to find the token address."""
    base = auth.public_url(call.settings)
    return _json(
        200,
        {
            "issuer": f"{base}/{tenant}/v2.0",
            # The client wants this address to be there, though this grant never opens it.
            "authorization_endpoint": f"{base}/{tenant}/oauth2/v2.0/authorize",
            "token_endpoint": f"{base}/{tenant}/oauth2/v2.0/token",
            "token_endpoint_auth_methods_supported": ["client_secret_post"],
            "grant_types_supported": ["client_credentials"],
        },
    )
