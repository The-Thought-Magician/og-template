"""The Entra token address for Microsoft Graph: the client credentials of our applications.

It is the same address as the Key Vault one, which calls this module when the scope is Graph's.
The token names the application and has the Graph audience, so Key Vault refuses it and Graph
refuses a vault token. Its errors are the OAuth ones, as for every token address.
"""

import hmac
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl

from cryptography.fernet import InvalidToken
from sqlalchemy import select
from starlette.responses import Response

from app.cloud import auth, tokens
from app.cloud.auth import SignInError, box, server_secret
from app.cloud.call import Call, Refused
from app.cloud.identity.tables_azure import EntraApp, EntraAppSecret, EntraUser

GRAPH_SCOPE = "https://graph.microsoft.com/.default"
GRAPH_AUDIENCE = auth.AZURE_AUDIENCES[GRAPH_SCOPE]


@dataclass(frozen=True)
class GraphCaller:
    """Who sent a Graph call. `user_id` is set only for a token of a signed-in person (the sign-in's
    access token, which has an `scp` claim); such a token may call /me and nothing else."""

    app_object_id: str | None
    app_id: str
    user_id: str | None = None


def _form(body: bytes) -> dict[str, str]:
    return dict(parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True))


def _refused(error: SignInError) -> Response:
    body = {"error": error.error, "error_description": error.description}
    return Response(
        json.dumps(body),
        error.status,
        headers={"cache-control": "no-store"},
        media_type="application/json",
    )


async def _application(call: Call, form: dict[str, str], tenant: str) -> EntraApp:
    """Checks the scope, the tenant and the client secret. Raises SignInError. The token address
    sends only client_credentials here, so the grant is not checked again."""
    if form.get("scope") != GRAPH_SCOPE:
        raise SignInError("invalid_scope", f"The scope must be {GRAPH_SCOPE}.")
    if tenant != auth.azure_tenant(call.settings):
        raise SignInError("unauthorized_client", "The tenant does not match this client.", 401)
    app = (
        await call.session.execute(
            select(EntraApp).where(EntraApp.app_id == form.get("client_id", ""))
        )
    ).scalar_one_or_none()
    if app is None:
        raise SignInError("invalid_client", "The client id is not known.", 401)
    given = (form.get("client_secret") or "").encode()
    if not await _secret_matches(call, app.id, given):
        raise SignInError("invalid_client", "The client secret is not right.", 401)
    return app


async def _secret_matches(call: Call, app_object_id: str, given: bytes) -> bool:
    """A secret counts only between its start and end times, so an expired one is no use."""
    rows = await call.session.execute(
        select(EntraAppSecret).where(EntraAppSecret.app_object_id == app_object_id)
    )
    for row in rows.scalars():
        if not row.start_at <= call.now < row.end_at:
            continue
        try:
            stored = box(server_secret(call.settings)).decrypt(row.secret)
        except InvalidToken:
            raise SignInError(
                "invalid_client", "This secret was made with another CLOUD_SECRET.", 401
            ) from None
        if hmac.compare_digest(given, stored):
            return True
    return False


async def token(call: Call, tenant: str) -> Response:
    """Trades an application's client id and secret for a Graph token, for the set lifetime."""
    try:
        app = await _application(call, _form(call.request.body), tenant)
    except SignInError as error:
        return _refused(error)
    claims = {"oid": app.id, "appid": app.app_id, "aud": GRAPH_AUDIENCE, "tid": tenant}
    access = tokens.issue(server_secret(call.settings), "azure", claims, call.now)
    lifetime = call.settings.identity_azure_token_seconds
    body = {"token_type": "Bearer", "expires_in": lifetime, "access_token": access}
    return Response(
        json.dumps(body), 200, headers={"cache-control": "no-store"}, media_type="application/json"
    )


async def graph_caller(call: Call) -> GraphCaller:
    """The application named by a Graph token of ours. A token stops working with its
    application."""
    token_text = auth.bearer(call.request.headers)
    if token_text is None:
        raise Refused(
            "InvalidAuthenticationToken", "Send an access token as Authorization: Bearer.", 401
        )
    try:
        claims = tokens.check(server_secret(call.settings), token_text, "azure", call.now)
    except tokens.TokenError as error:
        raise Refused("InvalidAuthenticationToken", str(error), 401) from None
    if claims.get("aud") != GRAPH_AUDIENCE or claims.get("tid") != auth.azure_tenant(call.settings):
        raise Refused("InvalidAuthenticationToken", "The token is for another resource.", 401)
    if "scp" in claims:
        return await _person_caller(call, claims)
    oid = claims.get("oid")
    app = await call.session.get(EntraApp, oid) if isinstance(oid, str) else None
    if app is None:
        raise Refused("InvalidAuthenticationToken", "The application of this token is gone.", 401)
    return GraphCaller(app.id, app.app_id)


async def _person_caller(call: Call, claims: dict[str, Any]) -> GraphCaller:
    """A signed-in person's Graph token. The person and the application must both still exist, and
    the
    person's account must be enabled; a disabled account loses its token at once."""
    sub = claims.get("sub")
    user = await call.session.get(EntraUser, sub) if isinstance(sub, str) else None
    if user is None or not user.account_enabled:
        raise Refused(
            "InvalidAuthenticationToken", "The person of this token is gone or disabled.", 401
        )
    appid = claims.get("appid")
    app = None
    if isinstance(appid, str):
        app = (
            await call.session.execute(select(EntraApp).where(EntraApp.app_id == appid))
        ).scalar_one_or_none()
    if app is None:
        raise Refused("InvalidAuthenticationToken", "The application of this token is gone.", 401)
    return GraphCaller(None, app.app_id, user.id)
