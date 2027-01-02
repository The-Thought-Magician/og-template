"""The sign-out address of the sign-in: `/{tenant}/oauth2/v2.0/logout`, for GET and POST.

This server keeps no session, so there is no session to end here. The address sends the person on
to `post_logout_redirect_uri` when an application registered that exact address, and otherwise
shows a plain page. A `logout_hint` is read and not used: with no session there is no account to
pick.
"""

from urllib.parse import parse_qsl

from sqlalchemy import select
from starlette.responses import Response

from app.cloud.call import Call
from app.cloud.identity import azure_login, azure_pages, azure_tokens
from app.cloud.identity.tables_azure_signin import EntraAppRedirect


async def answer(call: Call, tenant: str) -> Response:
    method = call.request.method.upper()
    if method not in ("GET", "POST"):
        return azure_tokens.oauth_error("invalid_request", "Use GET or POST.", 405)
    if not azure_tokens.tenant_ok(call, tenant):
        return azure_pages.message("Sign out", "This server has no such tenant.", 404)
    params = dict(parse_qsl(call.request.query, keep_blank_values=True))
    if method == "POST":
        params |= azure_tokens.form_of(call.request.body)
    target = params.get("post_logout_redirect_uri", "")
    if target:
        found = (
            await call.session.execute(
                select(EntraAppRedirect.uri).where(EntraAppRedirect.uri == target).limit(1)
            )
        ).first()
        if found is not None:
            return azure_login.back(target, params.get("state") or None, {}, "query")
    return azure_pages.message("Signed out", "You are signed out. You can close this page.")
