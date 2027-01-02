"""Sign-in and sign-up: an email and a password, a custom token of a service account, and an email
link. A wrong password is counted, and the count is kept by returning the refusal.
"""

import asyncio
from typing import Any

from sqlalchemy.exc import IntegrityError

from app.auth import UNKNOWN_HASH, passwords
from app.cloud import tokens as cloud_tokens
from app.cloud.auth import server_secret
from app.cloud.call import Call, Refused
from app.cloud.identity import google_accounts as accounts
from app.cloud.identity import google_lockout as lockout
from app.cloud.identity import google_tokens as tokens
from app.cloud.identity import google_totp as totp
from app.cloud.identity import google_values as v
from app.cloud.identity.google_projects import Ctx, check_project
from app.cloud.identity.tables_google import CloudIdentityUser


def _wrong_password() -> Refused:
    return v.refusal("INVALID_LOGIN_CREDENTIALS", "The email or the password is not right.")


def _disabled() -> Refused:
    return v.refusal("USER_DISABLED", "The account has been disabled.")


async def _enabled(ctx: Ctx) -> None:
    assert ctx.project is not None
    if not accounts.config_email_enabled(ctx.project.config):
        raise v.refusal(
            "PASSWORD_LOGIN_DISABLED", "Sign-in with an email and password is off here."
        )


async def sign_up(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    project = ctx.project.project
    await _enabled(ctx)
    if v.text_of(ctx.body, "idToken") is not None:
        raise v.refusal(
            "OPERATION_NOT_ALLOWED", "Turning a signed-in account into a new one is not built here."
        )
    email = v.email_of(v.text_of(ctx.body, "email"))
    if email is None:
        raise v.refusal("MISSING_EMAIL", "Send the email address.")
    password = v.password_of(v.text_of(ctx.body, "password"))
    if await accounts.user_by_email(call.session, project, email) is not None:
        raise v.refusal("EMAIL_EXISTS", "The email address is already in use.")
    user = CloudIdentityUser(
        project=project,
        local_id=v.new_local_id(),
        email=email,
        email_verified=False,
        password_hash=await asyncio.to_thread(passwords.hash, password),
        display_name=v.text_of(ctx.body, "displayName"),
        disabled=False,
        valid_since=0,
        custom_attributes={},
        created_at=call.now,
        password_updated_at=call.now,
    )
    try:
        async with call.session.begin_nested():
            call.session.add(user)
            await call.session.flush()
    except IntegrityError:
        raise v.refusal("EMAIL_EXISTS", "The email address is already in use.") from None
    if v.flag_of(ctx.body, "returnSecureToken") is False:
        return {
            "kind": "identitytoolkit#SignupNewUserResponse",
            "localId": user.local_id,
            "email": email,
        }
    answer = await tokens.session_for(call, project, user, "password")
    answer["kind"] = "identitytoolkit#SignupNewUserResponse"
    return answer


async def sign_in_password(call: Call, ctx: Ctx) -> dict[str, Any] | Refused:
    assert ctx.project is not None
    project = ctx.project.project
    await _enabled(ctx)
    email = v.email_of(v.text_of(ctx.body, "email"))
    if email is None:
        raise v.refusal("MISSING_EMAIL", "Send the email address.")
    password = v.text_of(ctx.body, "password")
    if not password:
        raise v.refusal("MISSING_PASSWORD", "A password is needed.")
    await lockout.guard(call.session, project, email, call.now)
    user = await accounts.user_by_email(call.session, project, email)
    if user is None or user.password_hash is None:
        # The same hashing work as a real account, so that the time does not show the account.
        await asyncio.to_thread(passwords.verify, password, UNKNOWN_HASH)
        return await _refuse_wrong(call, project, email)
    matches, upgraded = await asyncio.to_thread(
        passwords.verify_and_update, password, user.password_hash
    )
    if not matches:
        return await _refuse_wrong(call, project, email)
    if upgraded is not None:
        user.password_hash = upgraded
    if user.disabled:
        raise _disabled()
    await lockout.clear(call.session, project, email)
    user.last_login_at = call.now
    enrolled = await accounts.factors_json(call.session, project, user.local_id)
    if enrolled:
        return _second_factor(call, project, user, enrolled)
    answer = await tokens.session_for(call, project, user, "password")
    answer["kind"] = "identitytoolkit#VerifyPasswordResponse"
    return answer


async def _refuse_wrong(call: Call, project: str, email: str) -> Refused:
    """Counts the wrong try and returns the refusal, so that the count is kept."""
    locked = await lockout.wrong(call.session, project, email, call.now)
    return lockout.LOCKED if locked else _wrong_password()


def _second_factor(
    call: Call, project: str, user: CloudIdentityUser, enrolled: list[dict[str, Any]]
) -> dict[str, Any]:
    pending = cloud_tokens.issue(
        server_secret(call.settings),
        totp.PENDING_CLOUD,
        {"sub": user.local_id, "project": project},
        call.now,
    )
    return {
        "kind": "identitytoolkit#VerifyPasswordResponse",
        "localId": user.local_id,
        "email": user.email,
        "mfaPendingCredential": pending,
        "mfaInfo": enrolled,
    }


async def sign_in_custom(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    project = ctx.project.project
    token = v.text_of(ctx.body, "token")
    if token is None:
        raise v.refusal("MISSING_CUSTOM_TOKEN", "Send the custom token.")
    uid, key = await tokens.custom_token(call, token)
    check_project(key, project)
    user = await accounts.user_by_id(call.session, project, uid)
    if user is None:
        user = CloudIdentityUser(
            project=project,
            local_id=uid,
            email=None,
            email_verified=False,
            disabled=False,
            valid_since=0,
            custom_attributes={},
            created_at=call.now,
        )
        if not await accounts.add_once(call.session, user):
            # Another sign-in made the same account first: use that one.
            user = await accounts.user_by_id(call.session, project, uid)
        assert user is not None
    if user.disabled:
        raise _disabled()
    user.last_login_at = call.now
    answer = await tokens.session_for(call, project, user, "custom")
    answer["kind"] = "identitytoolkit#VerifyCustomTokenResponse"
    return answer


async def sign_in_link(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    project = ctx.project.project
    email = v.email_of(v.text_of(ctx.body, "email"))
    if email is None:
        raise v.refusal("MISSING_EMAIL", "Send the email address.")
    row = await accounts.consume_code(
        call, project, v.text_of(ctx.body, "oobCode"), frozenset({"EMAIL_SIGNIN"}), use=True
    )
    if row.email != email:
        raise v.refusal("INVALID_EMAIL", "The link is for another email address.")
    user = await accounts.user_by_email(call.session, project, email)
    if user is None:
        user = CloudIdentityUser(
            project=project,
            local_id=v.new_local_id(),
            email=email,
            email_verified=True,
            disabled=False,
            valid_since=0,
            custom_attributes={},
            created_at=call.now,
        )
        if not await accounts.add_once(call.session, user):
            # Another sign-in made the account for this email first: use that one.
            user = await accounts.user_by_email(call.session, project, email)
        assert user is not None
    if user.disabled:
        raise _disabled()
    user.email_verified = True
    user.last_login_at = call.now
    answer = await tokens.session_for(call, project, user, "password")
    answer["kind"] = "identitytoolkit#EmailLinkSigninResponse"
    return answer
