"""The browser sign-in of a person: the authorize address, the password, the second step, the
consent
and the redirect back to the application with a one-time code.

The steps carry their state in a signed token (the "pending" field), so the server keeps nothing
between pages. The token names the request, the step and the person, and it lasts ten minutes.
Every wrong password or code is counted on the person's sign-in state in the same transaction as
the page that says so, so the count is kept (the pages are returned, never raised).
"""

import asyncio
import base64
import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from starlette.responses import RedirectResponse, Response

from app.auth import UNKNOWN_HASH, passwords
from app.cloud import auth
from app.cloud import tokens as cloud_tokens
from app.cloud.auth import box, server_secret
from app.cloud.call import Call
from app.cloud.identity import azure_device
from app.cloud.identity import azure_pages as pages
from app.cloud.identity import azure_scopes as scopes_rules
from app.cloud.identity.azure_tokens import CODE_SECONDS, hash_of
from app.cloud.identity.google_totp import DIGITS, STEP_SECONDS, matching_step
from app.cloud.identity.settings_azure import IdentityAzureSettings
from app.cloud.identity.tables_azure import EntraApp, EntraUser
from app.cloud.identity.tables_azure_signin import (
    EntraAppRedirect,
    EntraAuthCode,
    EntraConsent,
    EntraPasswordAttempt,
    EntraSignInCode,
    EntraSignInState,
)
from app.platforms.email import Email

PENDING_CLOUD = "azure-signin"
PENDING_MINUTES = 10
# This server keeps no session, so a silent sign-in cannot succeed; the person is always asked.
# prompt=none then gets login_required, the OpenID Connect error for it (not read from Entra's
# page).
SILENT = "none"
PROMPTS = frozenset({"", "login", "none", "consent", "select_account"})
MODES = frozenset({"query", "fragment", "form_post"})
MAIL_WAIT = timedelta(seconds=60)  # a new mail code is not sent sooner than this after the last one
WRONG_PASSWORD = "The email or the password is not right."
UPN_MAX = 320  # the longest email address the standards allow
WRONG_CODE = "The code is not right."


def _sign(call: Call, state: dict[str, Any]) -> str:
    """The state as a signed token, with the time it ends."""
    until = call.now + timedelta(minutes=PENDING_MINUTES)
    data = {k: v for k, v in state.items() if v is not None}
    return cloud_tokens.issue(
        server_secret(call.settings),
        PENDING_CLOUD,
        data | {"until": int(until.timestamp())},
        call.now,
    )


def _read(call: Call, text: str) -> dict[str, Any] | None:
    """The state, or None when the token is not ours, was changed, or ran out."""
    try:
        claims = cloud_tokens.check(server_secret(call.settings), text, PENDING_CLOUD, call.now)
    except cloud_tokens.TokenError:
        return None
    until = claims.get("until")
    if not isinstance(until, int) or until <= call.now.timestamp():
        return None
    return {k: v for k, v in claims.items() if k not in ("cloud", "iat", "exp", "until")}


def _back(
    redirect_uri: str, state: str | None, values: dict[str, str], mode: str = "query"
) -> Response:
    """Sends the person back to the application's registered address with the result: in the query,
    in the fragment, or in a form that the browser posts to that address (form_post)."""
    result = dict(values)
    if state:
        result["state"] = state
    if mode == "form_post":
        return pages.form_post(redirect_uri, result)
    parts = urlsplit(redirect_uri)
    if mode == "fragment":
        return RedirectResponse(
            urlunsplit(parts._replace(fragment=urlencode(result))), 302, headers=pages.HEADERS
        )
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update(result)
    return RedirectResponse(
        urlunsplit(parts._replace(query=urlencode(query))), 302, headers=pages.HEADERS
    )


back = _back  # the same, for the sign-out address


def _refuse_back(state: dict[str, Any], error: str, description: str) -> Response:
    values = {"error": error, "error_description": description}
    return _back(state["redirect_uri"], state.get("state"), values, state.get("mode", "query"))


async def _request_of(
    call: Call, params: dict[str, str]
) -> tuple[dict[str, Any] | None, Response | None]:
    """Checks an authorize request. Returns the state, or the page or redirect that refuses it. A
    redirect is sent only to an address the application registered, exactly."""
    client_id = params.get("client_id", "")
    app = (
        await call.session.execute(select(EntraApp).where(EntraApp.app_id == client_id))
    ).scalar_one_or_none()
    if app is None:
        return None, pages.message("Sign in", "This application is not known on this server.", 400)
    redirect_uri = params.get("redirect_uri", "")
    registered = (
        await call.session.execute(
            select(EntraAppRedirect).where(
                EntraAppRedirect.app_object_id == app.id, EntraAppRedirect.uri == redirect_uri
            )
        )
    ).scalar_one_or_none()
    if registered is None:
        return None, pages.message(
            "Sign in", "The redirect address is not registered for this application.", 400
        )
    state: dict[str, Any] = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": params.get("state") or None,
        "nonce": params.get("nonce") or None,
        "login_hint": params.get("login_hint") or "",
    }
    if params.get("response_type") != "code":
        return None, _refuse_back(
            state, "unsupported_response_type", "Only the code response type is built here."
        )
    mode = params.get("response_mode") or "query"
    if mode not in MODES:
        return None, pages.message(
            "Sign in", "response_mode must be query, fragment or form_post.", 400
        )
    state["mode"] = mode
    domain = params.get("domain_hint") or ""
    if domain and domain != auth.azure_tenant(call.settings):
        return None, _refuse_back(
            state, "invalid_request", "domain_hint must be this server's tenant."
        )
    scopes = scopes_rules.parse(params.get("scope"))
    if scopes is None:
        return None, _refuse_back(state, "invalid_scope", "A scope is not one this sign-in gives.")
    if not params.get("code_challenge") or params.get("code_challenge_method") != "S256":
        return None, _refuse_back(
            state, "invalid_request", "Send code_challenge with code_challenge_method S256."
        )
    if params.get("prompt", "") not in PROMPTS:
        return None, _refuse_back(
            state, "invalid_request", "prompt must be login, none, consent or select_account."
        )
    if params.get("prompt") == SILENT:
        return None, _refuse_back(
            state, "login_required", "The person must sign in; silent sign-in is not built."
        )
    state |= {
        "flow": "code",
        "scope": " ".join(scopes),
        "challenge": params["code_challenge"],
        "prompt": params.get("prompt") or "",
    }
    return state, None


def mail_allowed(call: Call) -> bool:
    return IdentityAzureSettings().identity_azure_email and call.mailer is not None


async def _row(call: Call, user: EntraUser) -> EntraSignInState:
    """The person's sign-in state, made on first use."""
    row = await call.session.get(EntraSignInState, user.id)
    if row is None:
        row = EntraSignInState(user_id=user.id, totp_last_step=-1, failures=0)
        call.session.add(row)
        await call.session.flush()
    return row


# A row that counts wrong tries: the person's sign-in state, or the count of an email.
Counted = EntraSignInState | EntraPasswordAttempt


def _locked_now(row: Counted, call: Call) -> bool:
    return row.locked_until is not None and row.locked_until > call.now


def _wrong(call: Call, row: Counted) -> bool:
    """Counts one wrong try. Returns True when this try locked the person."""
    settings = IdentityAzureSettings()
    window = timedelta(minutes=settings.identity_azure_lock_minutes)
    if row.window_start is None or call.now - row.window_start > window:
        row.window_start = call.now
        row.failures = 0
    row.failures += 1
    if row.failures < settings.identity_azure_lock_tries:
        return False
    row.locked_until = call.now + window
    row.failures = 0
    row.window_start = call.now
    return True


def _clear(row: Counted) -> None:
    row.failures = 0
    row.window_start = None
    row.locked_until = None


async def _attempt(call: Call, upn: str) -> EntraPasswordAttempt:
    """The wrong-password count of this email, known or not. The row is locked until the commit,
    so parallel tries are counted one after the other."""
    await call.session.execute(
        pg_insert(EntraPasswordAttempt).values(upn=upn, failures=0).on_conflict_do_nothing()
    )
    row = await call.session.scalar(
        select(EntraPasswordAttempt)
        .where(EntraPasswordAttempt.upn == upn)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert row is not None  # the insert above made it, or it was already there
    return row


def password_page(call: Call, state: dict[str, Any], error: str = "") -> Response:
    token = _sign(call, state | {"stage": "password"})
    return pages.password(state["action"], token, state.get("login_hint", ""), error)


async def start(call: Call, tenant: str, params: dict[str, str], action: str) -> Response:
    """The authorize address, opened by a browser: checks the request and shows the password
    page."""
    state, refused = await _request_of(call, params)
    if refused is not None:
        return refused
    assert state is not None
    return password_page(call, state | {"action": action, "tenant": tenant})


async def step(call: Call, tenant: str, form: dict[str, str]) -> Response:
    """One POSTed step of a flow. The signed state says where the person is."""
    state = _read(call, form.get("pending", ""))
    if state is None or state.get("tenant") != tenant:
        return pages.message(
            "Sign in", "This sign-in has ended. Start again from the application.", 400
        )
    kind, stage = form.get("step", ""), state.get("stage")
    if kind == "password" and stage == "password":
        return await _password(call, state, form)
    if stage == "second" and kind in ("code", "mail"):
        return await _second(call, state, form, kind)
    if stage == "consent" and kind == "consent":
        return await _consent(call, state, form)
    return pages.message(
        "Sign in", "That step is not the next one. Start again from the application.", 400
    )


async def _password(call: Call, state: dict[str, Any], form: dict[str, str]) -> Response:
    upn = (form.get("username") or "").strip().lower()
    password = form.get("password") or ""
    if not upn or not password or len(upn) > UPN_MAX or not upn.isprintable():
        return password_page(call, state, "Send the email and the password.")
    user = (
        await call.session.execute(select(EntraUser).where(EntraUser.user_principal_name == upn))
    ).scalar_one_or_none()
    stored = user.password_hash if user is not None else None
    # The hash is checked for every email, known or not, and before any lock is read, so the time
    # does not show the account.
    checked = UNKNOWN_HASH if stored is None else stored
    matches, upgraded = await asyncio.to_thread(passwords.verify_and_update, password, checked)
    # The count is kept for every email, known or not, so the lock does not show the account either.
    attempt = await _attempt(call, upn)
    if _locked_now(attempt, call):
        return pages.locked()
    if user is None or stored is None or not matches:
        if _wrong(call, attempt):
            return pages.locked()
        return password_page(call, state, WRONG_PASSWORD)
    if upgraded is not None:
        user.password_hash = upgraded
    if not user.account_enabled:
        return pages.message("Sign in", "This account is disabled.", 403)
    _clear(attempt)
    row = await _row(call, user)
    _clear(row)
    state = state | {"user": user.id}
    if not IdentityAzureSettings().identity_azure_second_step:
        return await _after_second(call, state, user)
    state = state | {"stage": "second"}
    if row.totp_secret is None:
        return await _enroll_page(call, state, row)
    return pages.second_step(
        state["action"], _sign(call, state), "code", mail_allowed=mail_allowed(call)
    )


async def _enroll_page(
    call: Call, state: dict[str, Any], row: EntraSignInState, error: str = ""
) -> Response:
    """No authenticator yet: show the pending secret, and make one only when there is none. A wrong
    first code therefore shows the same key again, so an authenticator entry already added still
    works, and the page says the code was not right."""
    key = box(server_secret(call.settings))
    if row.totp_pending is None:
        row.totp_pending = key.encrypt(secrets.token_bytes(20))
    secret = key.decrypt(row.totp_pending)
    shown = base64.b32encode(secret).decode().rstrip("=")
    return pages.second_step(
        state["action"], _sign(call, state), "enroll", shown, mail_allowed(call), error
    )


async def _second(call: Call, state: dict[str, Any], form: dict[str, str], kind: str) -> Response:
    user = await call.session.get(EntraUser, state.get("user"))
    if user is None or not user.account_enabled:
        return pages.message("Sign in", "This account is disabled or gone.", 403)
    row = await _row(call, user)
    if kind == "mail":
        return await _send_mail_code(call, state, user, row)
    if _locked_now(row, call):
        return pages.locked()
    if await _second_ok(call, user, row, (form.get("code") or "").strip()):
        _clear(row)
        return await _after_second(call, state, user)
    if _wrong(call, row):
        return pages.locked()
    if row.totp_secret is None:
        return await _enroll_page(call, state, row, WRONG_CODE)
    return pages.second_step(
        state["action"],
        _sign(call, state),
        "code",
        error=WRONG_CODE,
        mail_allowed=mail_allowed(call),
    )


async def _second_ok(call: Call, user: EntraUser, row: EntraSignInState, code: str) -> bool:
    """An authenticator code (the first right one confirms a new authenticator), or a mail code.
    Each authenticator step works once; a mail code works once and is then removed."""
    if len(code) != DIGITS or not code.isascii() or not code.isdigit():
        return False
    key = box(server_secret(call.settings))
    now_step = int(call.now.timestamp()) // STEP_SECONDS
    if row.totp_secret is not None:
        hit = matching_step(key.decrypt(row.totp_secret), code, now_step, row.totp_last_step)
        if hit is not None:
            row.totp_last_step = hit
            return True
    elif row.totp_pending is not None:
        hit = matching_step(key.decrypt(row.totp_pending), code, now_step, -1)
        if hit is not None:
            row.totp_secret, row.totp_pending, row.totp_last_step = row.totp_pending, None, hit
            return True
    mail = await call.session.get(EntraSignInCode, user.id)
    if mail is None or mail.expires_at <= call.now or mail.code_hash != hash_of(code):
        return False
    await call.session.delete(mail)
    return True


async def _send_mail_code(
    call: Call, state: dict[str, Any], user: EntraUser, row: EntraSignInState
) -> Response:
    """Makes a six digit code, keeps its digest for the set minutes, and mails it to the person."""
    if not mail_allowed(call) or call.mailer is None:
        return pages.second_step(
            state["action"],
            _sign(call, state),
            _mode_of(row),
            error="Mail codes are off here.",
        )
    mail_row = await call.session.get(EntraSignInCode, user.id)
    if mail_row is not None and mail_row.sent_at + MAIL_WAIT > call.now:
        return pages.second_step(
            state["action"],
            _sign(call, state),
            _mode_of(row),
            error="A code was sent a moment ago. Wait a minute, then ask again.",
            mail_allowed=True,
        )
    code = f"{secrets.randbelow(10**DIGITS):0{DIGITS}d}"
    expires = call.now + timedelta(minutes=IdentityAzureSettings().identity_azure_code_minutes)
    if mail_row is None:
        call.session.add(
            EntraSignInCode(
                user_id=user.id, code_hash=hash_of(code), expires_at=expires, sent_at=call.now
            )
        )
    else:
        mail_row.code_hash, mail_row.expires_at, mail_row.sent_at = hash_of(code), expires, call.now
    await call.session.flush()
    text = (
        f"Your sign-in code is {code}. It works for a few minutes.\n"
        "If you did not ask for it, ignore this mail.\n"
    )
    mail = Email(
        sender=call.settings.email_from,
        to=user.user_principal_name,
        subject="Your sign-in code",
        text=text,
    )
    try:
        await call.mailer.send(mail)
    except Exception as error:  # Only the type: a mail error can quote the address.
        return pages.second_step(
            state["action"],
            _sign(call, state),
            _mode_of(row),
            error=f"The code could not be sent ({type(error).__name__}).",
            mail_allowed=True,
        )
    return pages.second_step(
        state["action"],
        _sign(call, state),
        _mode_of(row),
        error="A code was sent to your mail.",
        mail_allowed=True,
    )


def _mode_of(row: EntraSignInState) -> str:
    return "code" if row.totp_secret is not None else "enroll"


async def _after_second(call: Call, state: dict[str, Any], user: EntraUser) -> Response:
    """Consent is asked when the person has not allowed these scopes yet, or when asked to again."""
    row = await call.session.get(EntraConsent, (user.id, state["client_id"]))
    covered = row is not None and set(state["scope"].split()) <= set(row.scope.split())
    if state.get("prompt") == "consent" or not covered:
        return await _consent_page(call, state | {"stage": "consent"})
    return await finish(call, state, user)


async def _consent_page(call: Call, state: dict[str, Any]) -> Response:
    app = (
        await call.session.execute(select(EntraApp).where(EntraApp.app_id == state["client_id"]))
    ).scalar_one()
    return pages.consent(
        state["action"], _sign(call, state), app.display_name, state["scope"].split()
    )


async def _consent(call: Call, state: dict[str, Any], form: dict[str, str]) -> Response:
    user = await call.session.get(EntraUser, state.get("user"))
    if user is None or not user.account_enabled:
        return pages.message("Sign in", "This account is disabled or gone.", 403)
    if form.get("allow") != "yes":
        if state.get("flow") == "device":
            await azure_device.decline(call, state)
            return pages.message(
                "Sign in", "You did not allow the application. Start again on the device.", 403
            )
        return _refuse_back(state, "access_denied", "The person did not allow the application.")
    row = await call.session.get(EntraConsent, (user.id, state["client_id"]))
    given = set(state["scope"].split()) | (set(row.scope.split()) if row else set())
    text = " ".join(sorted(given))
    if row is None:
        call.session.add(
            EntraConsent(
                user_id=user.id, client_id=state["client_id"], scope=text, granted_at=call.now
            )
        )
    else:
        row.scope, row.granted_at = text, call.now
    return await finish(call, state, user)


async def finish(call: Call, state: dict[str, Any], user: EntraUser) -> Response:
    """The last step. A browser flow gets a one-time code at its redirect address; a device flow
    is marked as approved for the device that waits."""
    if state.get("flow") == "device":
        return await azure_device.approve(call, state, user)
    code = secrets.token_urlsafe(32)
    call.session.add(
        EntraAuthCode(
            code_hash=hash_of(code),
            user_id=user.id,
            client_id=state["client_id"],
            redirect_uri=state["redirect_uri"],
            scope=state["scope"],
            code_challenge=state["challenge"],
            nonce=state.get("nonce"),
            expires_at=call.now + timedelta(seconds=CODE_SECONDS),
        )
    )
    await call.session.flush()
    return _back(
        state["redirect_uri"], state.get("state"), {"code": code}, state.get("mode", "query")
    )
