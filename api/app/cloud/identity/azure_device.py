"""The device code sign-in: a device that has no browser asks for a code, shows it, and polls until
a
person signs in on another device at the sign-in page and types the code.

The device code is kept as its digest and works only for the client that asked for it. The user
code is short and typed by a person, so it is matched without its separator and any case. Polling
faster than the interval gets `slow_down`, which raises the interval by five seconds, as RFC 8628
asks. A device code works once: the poll that gets the tokens removes it.
"""

import secrets
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call
from app.cloud.identity import azure_pages as pages
from app.cloud.identity import azure_scopes as scopes_rules
from app.cloud.identity import azure_tokens
from app.cloud.identity.azure_tokens import hash_of, oauth_error
from app.cloud.identity.tables_azure import EntraApp, EntraUser
from app.cloud.identity.tables_azure_signin import EntraDeviceCode

LIFETIME_SECONDS = 900  # The device docs give 15 minutes as the default expires_in.
INTERVAL = 5
SLOW_STEP = 5
ALPHABET = "BCDFGHJKLMNPQRSTVWXZ"  # No vowels and no look-alike digits, so a code is read easily.
CODE_LENGTH = 8
TRIES = 5


def _normal(text: str) -> str:
    return "".join(ch for ch in text.upper() if ch.isalnum())


def _shown(code: str) -> str:
    return f"{code[:4]}-{code[4:]}"


def _new_user_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))


async def devicecode(call: Call, tenant: str, form: dict[str, str]) -> Response:
    """The device authorization address: makes the two codes and says where to type the user
    code."""
    if not azure_tokens.tenant_ok(call, tenant):
        return oauth_error("unauthorized_client", "This server has no such tenant.", 400)
    client_id = form.get("client_id", "")
    app = (
        await call.session.execute(select(EntraApp).where(EntraApp.app_id == client_id))
    ).scalar_one_or_none()
    if app is None:
        return oauth_error("invalid_client", "The client id is not known.", 401)
    scopes = scopes_rules.parse(form.get("scope"))
    if scopes is None:
        return oauth_error("invalid_scope", "A scope is not one this sign-in gives.")
    user_code = ""
    for _ in range(TRIES):
        candidate = _new_user_code()
        taken = await call.session.execute(
            select(EntraDeviceCode.device_hash).where(EntraDeviceCode.user_code == candidate)
        )
        if taken.first() is None:
            user_code = candidate
            break
    if not user_code:
        return oauth_error("temporarily_unavailable", "No code could be made. Try again.", 503)
    device_code = secrets.token_urlsafe(32)
    call.session.add(
        EntraDeviceCode(
            device_hash=hash_of(device_code),
            user_code=user_code,
            client_id=client_id,
            scope=scopes_rules.text_of(scopes),
            expires_at=call.now + timedelta(seconds=LIFETIME_SECONDS),
            interval=INTERVAL,
        )
    )
    try:
        await call.session.flush()
    except (
        IntegrityError
    ):  # another request took the same user code between the check and this insert
        return oauth_error("temporarily_unavailable", "No code could be made. Try again.", 503)
    verify = f"{auth.public_url(call.settings)}/{tenant}/oauth2/v2.0/devicelogin"
    shown = _shown(user_code)
    return azure_tokens.json_response(
        {
            "device_code": device_code,
            "user_code": shown,
            "verification_uri": verify,
            "expires_in": LIFETIME_SECONDS,
            "interval": INTERVAL,
            "message": f"To sign in, open {verify} and type the code {shown}.",
        }
    )


async def poll(call: Call, tenant: str, form: dict[str, str]) -> Response:
    """The token address for the device grant: pending, slow down, expired, or the tokens once."""
    client_id = form.get("client_id", "")
    row = await call.session.get(
        EntraDeviceCode, hash_of(form.get("device_code", "")), with_for_update=True
    )
    if row is None or row.client_id != client_id:
        return oauth_error("bad_verification_code", "The device code is not known.")
    if row.expires_at <= call.now:
        await call.session.delete(row)
        return oauth_error("expired_token", "The code has expired. Start the sign-in again.")
    if row.declined:
        await call.session.delete(row)
        # The error name is not confirmed from Entra's page; see the spec's "Not confirmed" list.
        return oauth_error("authorization_declined", "The person declined the sign-in.")
    if row.last_poll_at is not None and call.now < row.last_poll_at + timedelta(
        seconds=row.interval
    ):
        row.interval += SLOW_STEP
        row.last_poll_at = call.now
        return oauth_error("slow_down", "Poll less often.")
    row.last_poll_at = call.now
    if row.user_id is None:
        return oauth_error("authorization_pending", "The person has not signed in yet.")
    user = await call.session.get(EntraUser, row.user_id)
    if user is None or not user.account_enabled:
        await call.session.delete(row)
        return oauth_error("invalid_grant", "The account of this code is disabled or gone.")
    scopes = scopes_rules.parse(row.scope) or []
    await call.session.delete(row)
    return azure_tokens.json_response(
        await azure_tokens.issue(call, tenant, user, client_id, scopes, None)
    )


async def entry(call: Call, tenant: str, form: dict[str, str]) -> Response:
    """The page where the person types the user code. A right code starts the sign-in steps."""
    from app.cloud.identity import azure_login

    action = call.request.raw_path
    if not azure_tokens.tenant_ok(call, tenant):
        return pages.message("Sign in", "This server has no such tenant.", 404)
    if not form.get("user_code"):
        return pages.device_entry(action)
    code = _normal(form["user_code"])
    row = (
        await call.session.execute(select(EntraDeviceCode).where(EntraDeviceCode.user_code == code))
    ).scalar_one_or_none()
    if row is None or row.expires_at <= call.now or row.user_id is not None:
        return pages.device_entry(action, "The code is not right, or it has expired.")
    state: dict[str, Any] = {
        "flow": "device",
        "tenant": tenant,
        "action": action,
        "client_id": row.client_id,
        "scope": row.scope,
        "device_user_code": code,
        "login_hint": "",
    }
    return azure_login.password_page(call, state)


async def decline(call: Call, state: dict[str, Any]) -> None:
    """The person refused the application on the sign-in page: the next poll says so, once."""
    row = (
        await call.session.execute(
            select(EntraDeviceCode).where(EntraDeviceCode.user_code == state["device_user_code"])
        )
    ).scalar_one_or_none()
    if row is not None and row.user_id is None:
        row.declined = True


async def approve(call: Call, state: dict[str, Any], user: EntraUser) -> Response:
    """The person signed in at the page: the waiting device may now take its tokens."""
    row = (
        await call.session.execute(
            select(EntraDeviceCode).where(EntraDeviceCode.user_code == state["device_user_code"])
        )
    ).scalar_one_or_none()
    if row is None or row.expires_at <= call.now or row.user_id is not None:
        return pages.message(
            "Sign in", "This code is no longer waiting. Start again on the device.", 400
        )
    row.user_id = user.id
    return pages.message("Signed in", "You are signed in. You can go back to your device.")
