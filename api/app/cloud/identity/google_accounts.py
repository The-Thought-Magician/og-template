"""The account calls of the app's client: look up, change and delete one's own account, send and
use the codes of mail, reset a password, and ask which sign-in methods an email has.

Handlers return a dict, or a Refused when the transaction must keep what it wrote before refusing
(a wrong try is counted that way). A raised Refused undoes the transaction.
"""

import asyncio
import secrets
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import passwords
from app.cloud.call import Call, Refused
from app.cloud.identity import google_mail as mail
from app.cloud.identity import google_tokens as tokens
from app.cloud.identity import google_values as v
from app.cloud.identity.google_projects import Ctx
from app.cloud.identity.settings_google import IdentityGoogleSettings
from app.cloud.identity.tables_google import (
    CloudIdentityCode,
    CloudIdentityFactor,
    CloudIdentityRefresh,
    CloudIdentityUser,
)

# The codes a client may ask for, by the cloud's request types. RECOVER_EMAIL is not built: there
# is no record of an old address to go back to.
REQUEST_TYPES = frozenset(
    {"PASSWORD_RESET", "VERIFY_EMAIL", "EMAIL_SIGNIN", "VERIFY_AND_CHANGE_EMAIL"}
)
# Codes one address may be sent for one request type in an hour, as the Amazon part counts them.
# Six digits take many tries, so without this a caller could ask again and again.
MAX_CODES_PER_HOUR = 5


def config_email_enabled(config: dict[str, Any]) -> bool:
    """Whether sign-in with an email and a password is on. It is on unless the project's
    `signIn.email.enabled` is set to false."""
    sign_in = config.get("signIn")
    email = sign_in.get("email") if isinstance(sign_in, dict) else None
    if not isinstance(email, dict):
        return True
    return email.get("enabled", True) is True


async def user_by_email(
    session: AsyncSession, project: str, email: str
) -> CloudIdentityUser | None:
    return (
        await session.execute(
            select(CloudIdentityUser).where(
                CloudIdentityUser.project == project, CloudIdentityUser.email == email
            )
        )
    ).scalar_one_or_none()


async def user_by_id(
    session: AsyncSession, project: str, local_id: str
) -> CloudIdentityUser | None:
    return await session.get(CloudIdentityUser, (project, local_id))


async def user_of_token(call: Call, project: str, token: str) -> CloudIdentityUser:
    """The account of an ID token. A session that began before the account's `valid_since` ends."""
    claims = await tokens.verified_claims(call, project, token)
    user = await user_by_id(call.session, project, str(claims.get("sub", "")))
    if user is None or user.disabled:
        raise v.refusal("USER_NOT_FOUND", "The account of this token is gone or disabled.")
    if user.valid_since and int(claims.get("iat", 0)) < user.valid_since:
        raise v.refusal("TOKEN_EXPIRED", "The session was ended. Sign in again.")
    return user


async def factors_json(session: AsyncSession, project: str, local_id: str) -> list[dict[str, Any]]:
    """The finished second factors of an account, as the sign-in answer lists them."""
    rows = (
        await session.execute(
            select(CloudIdentityFactor).where(
                CloudIdentityFactor.project == project,
                CloudIdentityFactor.local_id == local_id,
                CloudIdentityFactor.enrolled_at.is_not(None),
            )
        )
    ).scalars()
    return [
        {
            "mfaEnrollmentId": row.enrollment_id,
            "displayName": row.display_name or "",
            "enrolledAt": v.millis(row.enrolled_at),
        }
        for row in rows
    ]


def code_hash(code: str) -> str:
    return tokens.hash_of(code)


async def new_code(
    call: Call,
    project: str,
    email: str,
    request_type: str,
    local_id: str | None = None,
    new_email: str | None = None,
) -> str:
    """Makes a code that lasts the configured time. Only its hash is written. It is returned
    once."""
    code = secrets.token_urlsafe(32)
    minutes = IdentityGoogleSettings().identity_google_code_minutes
    call.session.add(
        CloudIdentityCode(
            code_hash=code_hash(code),
            project=project,
            email=email,
            local_id=local_id,
            request_type=request_type,
            new_email=new_email,
            created_at=call.now,
            expires_at=call.now + timedelta(minutes=minutes),
        )
    )
    await call.session.flush()
    return code


async def consume_code(
    call: Call, project: str, code: str | None, kinds: frozenset[str], use: bool
) -> CloudIdentityCode:
    """The code's row, when it is of one of `kinds`, unused and in time. With `use`, it is marked
    used in this transaction."""
    if not code or len(code) > 256:
        raise v.refusal("INVALID_OOB_CODE", "The action code is invalid.")
    row = await call.session.get(CloudIdentityCode, code_hash(code), with_for_update=True)
    if row is None or row.project != project or row.request_type not in kinds:
        raise v.refusal("INVALID_OOB_CODE", "The action code is invalid.")
    if row.used_at is not None:
        raise v.refusal("INVALID_OOB_CODE", "The action code has been used already.")
    if row.expires_at <= call.now:
        raise v.refusal("EXPIRED_OOB_CODE", "The action code has expired. Ask for a new one.")
    if use:
        row.used_at = call.now
    return row


def _ensure_email_free(row: CloudIdentityUser | None, email: str) -> None:
    if row is not None:
        raise v.refusal("EMAIL_EXISTS", f"The email {email} is already in use.")


async def add_once(session: AsyncSession, row: object) -> bool:
    """Adds a new row in its own savepoint. False when another writer added one first, so the
    caller reads that row instead of failing the whole call with a server error."""
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        return False
    return True


async def user_of_code(
    session: AsyncSession, project: str, row: CloudIdentityCode
) -> CloudIdentityUser:
    """The account a code was made for, found by its id. The code's address may belong to another
    account now, and that account must not be changed with the code."""
    user = await user_by_id(session, project, row.local_id) if row.local_id else None
    if user is None or (user.email is not None and user.email != row.email):
        raise v.refusal("INVALID_OOB_CODE", "The action code is invalid.")
    return user


async def change_email(
    session: AsyncSession, project: str, user: CloudIdentityUser, email: str
) -> None:
    """Gives the account a new address, unless another account holds it."""
    other = await user_by_email(session, project, email)
    if other is not None and other.local_id != user.local_id:
        raise v.refusal("EMAIL_EXISTS", f"The email {email} is already in use.")
    user.email = email


async def lookup_self(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    user = await user_of_token(call, ctx.project.project, v.text_of(ctx.body, "idToken") or "")
    factors = await factors_json(call.session, ctx.project.project, user.local_id)
    return {
        "kind": "identitytoolkit#GetAccountInfoResponse",
        "users": [v.user_json(user, factors)],
    }


async def update_self(call: Call, ctx: Ctx) -> dict[str, Any] | Refused:
    assert ctx.project is not None
    project = ctx.project.project
    body = ctx.body
    code = v.text_of(body, "oobCode")
    if code is not None:
        return await _apply_code(call, project, code)
    user = await user_of_token(call, project, v.text_of(body, "idToken") or "")
    if body.get("deleteProvider"):
        raise v.refusal("OPERATION_NOT_ALLOWED", "Removing a sign-in method is not built here.")
    email = v.email_of(v.text_of(body, "email"))
    if email is not None and email != user.email:
        _ensure_email_free(await user_by_email(call.session, project, email), email)
        user.email = email
        user.email_verified = False
    if v.flag_of(body, "emailVerified") is not None:
        raise v.refusal(
            "OPERATION_NOT_ALLOWED", "An app's client cannot mark an email as verified."
        )
    password = v.text_of(body, "password")
    if password is not None:
        await _set_password(call, user, v.password_of(password))
    name = v.text_of(body, "displayName")
    if name is not None:
        user.display_name = name
    photo = v.text_of(body, "photoUrl")
    if photo is not None:
        user.photo_url = photo
    _delete_fields(user, body.get("deleteAttribute") or [])
    return await _answer_update(call, ctx, user, v.flag_of(body, "returnSecureToken") is not False)


def _delete_fields(user: CloudIdentityUser, names: list[Any]) -> None:
    fields = {"DISPLAY_NAME": "display_name", "PHOTO_URL": "photo_url"}
    for name in names:
        if name not in fields:
            raise v.refusal("INVALID_ARGUMENT", "deleteAttribute takes DISPLAY_NAME or PHOTO_URL.")
        setattr(user, fields[name], None)


async def _set_password(call: Call, user: CloudIdentityUser, password: str) -> None:
    user.password_hash = await asyncio.to_thread(passwords.hash, password)
    user.password_updated_at = call.now
    # Sessions made before this moment end: the next refresh of any of them is refused.
    user.valid_since = int(call.now.timestamp())


async def _answer_update(
    call: Call, ctx: Ctx, user: CloudIdentityUser, with_tokens: bool
) -> dict[str, Any]:
    assert ctx.project is not None
    if with_tokens:
        answer = await tokens.session_for(call, ctx.project.project, user, "password")
        answer["kind"] = "identitytoolkit#SetAccountInfoResponse"
        return answer
    return {
        "kind": "identitytoolkit#SetAccountInfoResponse",
        "localId": user.local_id,
        "email": user.email,
        "displayName": user.display_name or "",
        "emailVerified": bool(user.email_verified),
    }


async def _apply_code(call: Call, project: str, code: str) -> dict[str, Any]:
    kinds = frozenset({"VERIFY_EMAIL", "VERIFY_AND_CHANGE_EMAIL"})
    row = await consume_code(call, project, code, kinds, use=True)
    user = await user_of_code(call.session, project, row)
    if row.request_type == "VERIFY_AND_CHANGE_EMAIL" and row.new_email:
        await change_email(call.session, project, user, row.new_email)
    user.email_verified = True
    return {
        "kind": "identitytoolkit#SetAccountInfoResponse",
        "localId": user.local_id,
        "email": user.email,
        "emailVerified": True,
    }


async def delete_self(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    project = ctx.project.project
    user = await user_of_token(call, project, v.text_of(ctx.body, "idToken") or "")
    await remove_user(call.session, project, user.local_id)
    return {"kind": "identitytoolkit#DeleteAccountResponse"}


async def remove_user(session: AsyncSession, project: str, local_id: str) -> None:
    """Removes an account with its sessions, second factors and codes. A code made for its address
    must not reach an account that takes the address later."""
    await session.execute(
        delete(CloudIdentityRefresh).where(
            CloudIdentityRefresh.project == project, CloudIdentityRefresh.local_id == local_id
        )
    )
    await session.execute(
        delete(CloudIdentityFactor).where(
            CloudIdentityFactor.project == project, CloudIdentityFactor.local_id == local_id
        )
    )
    user = await user_by_id(session, project, local_id)
    assert user is not None  # every caller has found the account first
    same = [CloudIdentityCode.local_id == local_id]
    if user.email:
        same.append(CloudIdentityCode.email == user.email)
    await session.execute(
        delete(CloudIdentityCode).where(CloudIdentityCode.project == project, or_(*same))
    )
    await session.delete(user)


async def send_code(call: Call, ctx: Ctx) -> dict[str, Any]:
    """Sends the code by mail, when mail is on. The code is kept only if the mail goes."""
    assert ctx.project is not None
    project = ctx.project.project
    kind = v.text_of(ctx.body, "requestType")
    if kind not in REQUEST_TYPES:
        raise v.refusal("INVALID_REQ_TYPE", "requestType is not one this server sends.")
    email, local_id, new_email = await code_target(call, ctx, kind)
    await _refuse_if_asked_too_often(call, project, email, kind)
    code = await new_code(call, project, email, kind, local_id, new_email)
    link = mail.link_for(call.settings, kind, code, ctx.project.api_key)
    await mail.send(call.settings, new_email or email, kind, link)
    return {"kind": "identitytoolkit#GetOobConfirmationCodeResponse", "email": email}


async def _refuse_if_asked_too_often(call: Call, project: str, email: str, kind: str) -> None:
    """Refuses before a code is made, once the address has had its codes for the hour."""
    asked = await call.session.scalar(
        select(func.count())
        .select_from(CloudIdentityCode)
        .where(CloudIdentityCode.project == project, CloudIdentityCode.email == email)
        .where(CloudIdentityCode.request_type == kind)
        .where(CloudIdentityCode.created_at >= call.now - timedelta(hours=1))
    )
    if (asked or 0) >= MAX_CODES_PER_HOUR:
        raise v.refusal(
            "TOO_MANY_ATTEMPTS_TRY_LATER", "Too many codes were asked for this address. Try later."
        )


async def code_target(call: Call, ctx: Ctx, kind: str) -> tuple[str, str | None, str | None]:
    """The email, the account and the new email a code is made for, as its request type needs."""
    assert ctx.project is not None
    project = ctx.project.project
    if kind == "VERIFY_EMAIL" or kind == "VERIFY_AND_CHANGE_EMAIL":
        user = await user_of_token(call, project, v.text_of(ctx.body, "idToken") or "")
        if kind == "VERIFY_EMAIL":
            if not user.email:
                raise v.refusal("MISSING_EMAIL", "This account has no email to verify.")
            return user.email, user.local_id, None
        new_email = v.email_of(v.text_of(ctx.body, "newEmail"))
        if new_email is None:
            raise v.refusal("MISSING_NEW_EMAIL", "Send the new email address.")
        _ensure_email_free(await user_by_email(call.session, project, new_email), new_email)
        return user.email or new_email, user.local_id, new_email
    email = v.email_of(v.text_of(ctx.body, "email"))
    if email is None:
        raise v.refusal("MISSING_EMAIL", "Send the email address.")
    user = await user_by_email(call.session, project, email)
    if kind == "PASSWORD_RESET" and user is None:
        raise v.refusal("EMAIL_NOT_FOUND", "There is no user record for this email.")
    return email, user.local_id if user else None, None


async def reset_password(call: Call, ctx: Ctx) -> dict[str, Any] | Refused:
    """With a new password, sets it and ends the old sessions. Without one, checks the code."""
    assert ctx.project is not None
    project = ctx.project.project
    new_password = v.text_of(ctx.body, "newPassword")
    kinds = frozenset({"PASSWORD_RESET", "VERIFY_AND_CHANGE_EMAIL"})
    if new_password is None:
        row = await consume_code(call, project, v.text_of(ctx.body, "oobCode"), kinds, use=False)
        return {
            "kind": "identitytoolkit#ResetPasswordResponse",
            "email": row.email,
            "requestType": row.request_type,
        }
    password = v.password_of(new_password)
    row = await consume_code(call, project, v.text_of(ctx.body, "oobCode"), kinds, use=True)
    user = await user_of_code(call.session, project, row)
    await _set_password(call, user, password)
    user.email_verified = True
    if row.request_type == "VERIFY_AND_CHANGE_EMAIL" and row.new_email:
        await change_email(call.session, project, user, row.new_email)
    return {
        "kind": "identitytoolkit#ResetPasswordResponse",
        "email": user.email,
        "requestType": row.request_type,
    }


async def create_auth_uri(call: Call, ctx: Ctx) -> dict[str, Any]:
    """The sign-in methods of an email. Always empty here, so that the answer does not show whether
    an account exists; the cloud's own answer for an unknown email is the same."""
    del call
    assert ctx.project is not None
    identifier = v.text_of(ctx.body, "identifier")
    if identifier is None:
        raise v.refusal("MISSING_IDENTIFIER", "Send the email address as identifier.")
    return {
        "kind": "identitytoolkit#CreateAuthUriResponse",
        "registered": False,
        "allProviders": [],
        "sessionId": secrets.token_urlsafe(16),
    }
