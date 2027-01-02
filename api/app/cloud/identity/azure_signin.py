"""The Entra sign-in addresses of people, on this server: the authorize, device code and token
addresses, the sign-in pages, the OpenID configuration and the key set.

One tenant, the server's own (`auth.azure_tenant`); any other name is refused. The sign-in grants
(authorization code, refresh token, device code) need `IDENTITY_AZURE_ENABLED=true`, and are refused
with an OAuth error until then. The client credentials grant is not a sign-in: it goes to the Graph
token or to the Key Vault token, as it always did, so it works whether or not sign-in is on.

The routes are exact: a path must match one of the patterns below, so nothing else is claimed here.
"""

import re
from datetime import datetime, timedelta
from urllib.parse import parse_qsl

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.call import Call
from app.cloud.identity import (
    azure_deleted,
    azure_device,
    azure_login,
    azure_logout,
    azure_pages,
    azure_token,
    azure_tokens,
)
from app.cloud.identity.tables_azure_signin import (
    EntraAuthCode,
    EntraDeviceCode,
    EntraPasswordAttempt,
    EntraRefresh,
    EntraSignInCode,
)
from app.cloud.secrets import signin as vault_signin

TENANT = r"(?P<tenant>[^/]+)"
ROUTES = (
    ("authorize", re.compile(rf"/{TENANT}/oauth2/v2\.0/authorize")),
    ("devicecode", re.compile(rf"/{TENANT}/oauth2/v2\.0/devicecode")),
    ("devicelogin", re.compile(rf"/{TENANT}/oauth2/v2\.0/devicelogin")),
    ("token", re.compile(rf"/{TENANT}/oauth2/v2\.0/token")),
    ("config", re.compile(rf"/{TENANT}/v2\.0/\.well-known/openid-configuration")),
    ("keys", re.compile(rf"/{TENANT}/discovery/v2\.0/keys")),
    ("logout", re.compile(rf"/{TENANT}/oauth2/v2\.0/logout")),
    ("userinfo", re.compile(r"/oidc/userinfo")),  # not under a tenant, as Entra's is not
)
SIGN_IN_GRANTS = frozenset(
    {"authorization_code", "refresh_token", "urn:ietf:params:oauth:grant-type:device_code"}
)
KEEP_DAYS = 1


def route(raw_path: str) -> tuple[str, str] | None:
    """The kind of address and its tenant, or None when the path is not one of ours."""
    for kind, pattern in ROUTES:
        found = pattern.fullmatch(raw_path)
        if found:
            return kind, found.groupdict().get("tenant") or ""
    return None


def _query(call: Call) -> dict[str, str]:
    return dict(parse_qsl(call.request.query, keep_blank_values=True))


def _off(call: Call, kind: str) -> Response | None:
    """The sign-in is off until the owner turns it on; its pages and grants say so."""
    if call.settings.identity_azure_enabled:
        return None
    if kind in ("authorize", "devicelogin"):
        return azure_pages.message("Sign in", "The sign-in on this server is off.", 503)
    return azure_tokens.oauth_error(
        "temporarily_unavailable", "The sign-in on this server is off.", 503
    )


async def answer(call: Call, kind: str, tenant: str) -> Response:
    method = call.request.method.upper()
    if kind == "userinfo":
        return await azure_tokens.userinfo(call)
    if kind == "logout":
        return await azure_logout.answer(call, tenant)
    if kind in ("config", "keys"):
        if method != "GET":
            return azure_tokens.oauth_error("invalid_request", "Use GET.", 405)
        handler = azure_tokens.discovery if kind == "config" else azure_tokens.keys
        return await handler(call, tenant)
    if kind == "token":
        return await _token(call, tenant)
    if (refused := _off(call, kind)) is not None:
        return refused
    if not azure_tokens.tenant_ok(call, tenant):
        return azure_pages.message("Sign in", "This server has no such tenant.", 404)
    form = azure_tokens.form_of(call.request.body) if method == "POST" else {}
    if kind == "authorize":
        if method == "GET":
            return await azure_login.start(call, tenant, _query(call), call.request.raw_path)
        if method == "POST" and "pending" in form:
            return await azure_login.step(call, tenant, form)
        if method == "POST":
            return await azure_login.start(call, tenant, form, call.request.raw_path)
    if kind == "devicelogin":
        if method == "GET":
            return await azure_device.entry(call, tenant, {})
        if method == "POST" and "pending" in form:
            return await azure_login.step(call, tenant, form)
        if method == "POST":
            return await azure_device.entry(call, tenant, form)
    if kind == "devicecode" and method == "POST":
        return await azure_device.devicecode(call, tenant, form)
    return azure_tokens.oauth_error("invalid_request", "That method is not allowed here.", 405)


async def _token(call: Call, tenant: str) -> Response:
    """The token address. Client credentials go to the Graph or Key Vault token; the sign-in grants
    go to the sign-in."""
    form = azure_tokens.form_of(call.request.body)
    grant = form.get("grant_type", "")
    if grant == "client_credentials":
        if form.get("scope") == azure_token.GRAPH_SCOPE:
            return await azure_token.token(call, tenant)
        return await vault_signin.entra_token(call, tenant)
    if grant not in SIGN_IN_GRANTS:
        return azure_tokens.oauth_error(
            "unsupported_grant_type", "This grant is not built on this server."
        )
    if (refused := _off(call, "token")) is not None:
        return refused
    if not azure_tokens.tenant_ok(call, tenant):
        return azure_tokens.oauth_error(
            "unauthorized_client", "This server has no such tenant.", 401
        )
    if grant == "authorization_code":
        return await azure_tokens.authorization_code(call, tenant, form)
    if grant == "refresh_token":
        return await azure_tokens.refresh(call, tenant, form)
    return await azure_device.poll(call, tenant, form)


async def expire(session: AsyncSession, now: datetime) -> None:
    """Run by the background loop: removes the device codes, codes, refresh tokens and mail codes
    that ended long ago. Users, consents and the applications stay until their own calls remove
    them."""
    cutoff = now - timedelta(days=KEEP_DAYS)
    await session.execute(delete(EntraDeviceCode).where(EntraDeviceCode.expires_at < cutoff))
    await session.execute(delete(EntraAuthCode).where(EntraAuthCode.expires_at < cutoff))
    await session.execute(delete(EntraRefresh).where(EntraRefresh.expires_at < cutoff))
    await session.execute(delete(EntraSignInCode).where(EntraSignInCode.expires_at < cutoff))
    # A lock lasts at most a day, so a count whose window began before the cutoff is over.
    await session.execute(
        delete(EntraPasswordAttempt).where(EntraPasswordAttempt.window_start < cutoff)
    )
    await azure_deleted.expire(session, now)  # deleted directory objects are kept for 30 days
