"""Second factors of an account: an authenticator app that shows a time-based code (RFC 6238, with
HMAC-SHA-1, six digits, thirty seconds). Text messages are not built.

The secret is made here, encrypted with the server's key, and shown once to the app. A code works
once: the last step that a code used is kept, and a code of that step or earlier is refused.
"""

import base64
import hashlib
import hmac
import secrets
import struct
from datetime import timedelta
from typing import Any

from sqlalchemy import select

from app.cloud import tokens as cloud_tokens
from app.cloud.auth import box, server_secret
from app.cloud.call import Call, Refused
from app.cloud.identity import google_accounts as accounts
from app.cloud.identity import google_lockout as lockout
from app.cloud.identity import google_tokens as tokens
from app.cloud.identity import google_values as v
from app.cloud.identity.google_projects import Ctx
from app.cloud.identity.tables_google import CloudIdentityFactor, CloudIdentityUser

PENDING_CLOUD = "google-identity-mfa"
STEP_SECONDS = 30
DIGITS = 6
# One step either side, for a clock that is a little out.
WINDOW = 1
MAX_FACTORS = 10
ENROLL_MINUTES = 15
NOT_BUILT = "Text messages are not built here: use an authenticator app."


def code_at(secret: bytes, step: int) -> str:
    """The six digit code of one thirty second step, as RFC 4226 and RFC 6238 give it."""
    digest = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = int.from_bytes(digest[offset : offset + 4], "big") & 0x7FFFFFFF
    return str(value % 10**DIGITS).zfill(DIGITS)


def matching_step(secret: bytes, code: str, now_step: int, last_step: int) -> int | None:
    """The step that the code is for, if it is in the window and has not been used. The tries
    run from the step after `last_step`, so a used code does not work again."""
    # ASCII only: compare_digest refuses other digits as text.
    if len(code) != DIGITS or not code.isascii() or not code.isdigit():
        return None
    for step in range(now_step - WINDOW, now_step + WINDOW + 1):
        if step > last_step and hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def _step(call: Call) -> int:
    return int(call.now.timestamp()) // STEP_SECONDS


def _secret_of(call: Call, factor: CloudIdentityFactor) -> bytes:
    return box(server_secret(call.settings)).decrypt(factor.secret)


async def _user(call: Call, ctx: Ctx) -> CloudIdentityUser:
    assert ctx.project is not None
    return await accounts.user_of_token(
        call, ctx.project.project, v.text_of(ctx.body, "idToken") or ""
    )


async def _factors(call: Call, project: str, local_id: str) -> list[CloudIdentityFactor]:
    rows = await call.session.execute(
        select(CloudIdentityFactor).where(
            CloudIdentityFactor.project == project, CloudIdentityFactor.local_id == local_id
        )
    )
    return list(rows.scalars())


async def enroll_start(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    project = ctx.project.project
    user = await _user(call, ctx)
    if ctx.body.get("phoneEnrollmentInfo") is not None:
        raise v.refusal("OPERATION_NOT_ALLOWED", NOT_BUILT)
    if not isinstance(ctx.body.get("totpEnrollmentInfo"), dict):
        raise v.refusal(
            "MISSING_TOTP_ENROLLMENT", "Choose the authenticator app (totpEnrollmentInfo)."
        )
    if len(await _factors(call, project, user.local_id)) >= MAX_FACTORS:
        raise v.refusal("SECOND_FACTOR_LIMIT_EXCEEDED", "This account has too many second factors.")
    secret = secrets.token_bytes(20)
    session = secrets.token_urlsafe(32)
    expires = call.now + timedelta(minutes=ENROLL_MINUTES)
    call.session.add(
        CloudIdentityFactor(
            enrollment_id=secrets.token_urlsafe(15),
            project=project,
            local_id=user.local_id,
            kind="totp",
            secret=box(server_secret(call.settings)).encrypt(secret),
            session_hash=tokens.hash_of(session),
            expires_at=expires,
        )
    )
    await call.session.flush()
    return {
        "kind": "identitytoolkit#StartMfaEnrollmentResponse",
        "totpSessionInfo": {
            "sharedSecretKey": base64.b32encode(secret).decode().rstrip("="),
            "periodSec": STEP_SECONDS,
            "hashingAlgorithm": "HMAC_SHA1",
            "sessionInfo": session,
            "verificationCodeLength": DIGITS,
            "finalizeEnrollmentTime": expires.isoformat(),
        },
    }


async def _pending_factor(
    call: Call, project: str, local_id: str, session: str
) -> CloudIdentityFactor:
    row = (
        await call.session.execute(
            select(CloudIdentityFactor).where(
                CloudIdentityFactor.project == project,
                CloudIdentityFactor.local_id == local_id,
                CloudIdentityFactor.session_hash == tokens.hash_of(session),
                CloudIdentityFactor.enrolled_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise v.refusal("INVALID_SESSION_INFO", "The enrollment session is not valid.")
    if row.expires_at is None or row.expires_at <= call.now:
        raise v.refusal("SESSION_EXPIRED", "The enrollment has expired. Start again.")
    return row


def _verification(body: dict[str, Any], key: str) -> tuple[str, str]:
    info = body.get(key)
    if not isinstance(info, dict):
        raise v.refusal("MISSING_TOTP_VERIFICATION", "Send the code in totpVerificationInfo.")
    session = v.text_of(info, "sessionInfo") or ""
    code = v.text_of(info, "verificationCode") or ""
    return session, code


async def enroll_finish(call: Call, ctx: Ctx) -> dict[str, Any] | Refused:
    assert ctx.project is not None
    project = ctx.project.project
    user = await _user(call, ctx)
    session, code = _verification(ctx.body, "totpVerificationInfo")
    row = await _pending_factor(call, project, user.local_id, session)
    await lockout.guard(call.session, project, user.email or user.local_id, call.now)
    # Read again under the lock: the row was loaded before it, so its last step may be stale.
    await call.session.refresh(row, with_for_update=True)
    step = matching_step(_secret_of(call, row), code, _step(call), row.last_step)
    if step is None:
        await lockout.wrong(call.session, project, user.email or user.local_id, call.now)
        return v.refusal("INVALID_CODE", "The code is not right. Try the newest code.")
    row.enrolled_at = call.now
    row.expires_at = None
    row.session_hash = None
    row.last_step = step
    row.display_name = v.text_of(ctx.body, "displayName")
    await lockout.clear(call.session, project, user.email or user.local_id)
    answer = await tokens.session_for(call, project, user, "password")
    answer["kind"] = "identitytoolkit#FinalizeMfaEnrollmentResponse"
    return answer


async def withdraw(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    project = ctx.project.project
    user = await _user(call, ctx)
    enrollment = v.text_of(ctx.body, "mfaEnrollmentId") or ""
    row = await call.session.get(CloudIdentityFactor, enrollment)
    if row is None or row.project != project or row.local_id != user.local_id:
        row = None
    if row is None or row.enrolled_at is None:
        raise v.refusal("MFA_ENROLLMENT_NOT_FOUND", "No second factor with this id is enrolled.")
    await call.session.delete(row)
    answer = await tokens.session_for(call, project, user, "password")
    answer["kind"] = "identitytoolkit#WithdrawMfaResponse"
    return answer


def _pending(call: Call, project: str, token: str) -> str:
    """The account a pending credential names. Raises Refused when it is not one we gave out."""
    try:
        claims = cloud_tokens.check(server_secret(call.settings), token, PENDING_CLOUD, call.now)
    except cloud_tokens.TokenError:
        raise v.refusal(
            "INVALID_MFA_PENDING_CREDENTIAL", "The sign-in has expired. Sign in again."
        ) from None
    if claims.get("project") != project or not isinstance(claims.get("sub"), str):
        raise v.refusal("INVALID_MFA_PENDING_CREDENTIAL", "The sign-in is not for this project.")
    return str(claims["sub"])


async def _enrolled_factor(
    call: Call, project: str, local_id: str, enrollment: str
) -> CloudIdentityFactor:
    row = await call.session.get(CloudIdentityFactor, enrollment)
    if row is None or row.project != project or row.local_id != local_id or row.enrolled_at is None:
        raise v.refusal("MFA_ENROLLMENT_NOT_FOUND", "No second factor with this id is enrolled.")
    return row


async def sign_in_start(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    project = ctx.project.project
    local_id = _pending(call, project, v.text_of(ctx.body, "mfaPendingCredential") or "")
    await _enrolled_factor(call, project, local_id, v.text_of(ctx.body, "mfaEnrollmentId") or "")
    return {"kind": "identitytoolkit#StartMfaSignInResponse"}


async def sign_in_finish(call: Call, ctx: Ctx) -> dict[str, Any] | Refused:
    assert ctx.project is not None
    project = ctx.project.project
    local_id = _pending(call, project, v.text_of(ctx.body, "mfaPendingCredential") or "")
    row = await _enrolled_factor(
        call, project, local_id, v.text_of(ctx.body, "mfaEnrollmentId") or ""
    )
    _, code = _verification(ctx.body, "totpVerificationInfo")
    user = await accounts.user_by_id(call.session, project, local_id)
    if user is None or user.disabled:
        raise v.refusal("USER_NOT_FOUND", "The account is gone or disabled.")
    key = user.email or user.local_id
    await lockout.guard(call.session, project, key, call.now)
    # Read again under the lock: the row was loaded before it, so its last step may be stale.
    await call.session.refresh(row, with_for_update=True)
    step = matching_step(_secret_of(call, row), code, _step(call), row.last_step)
    if step is None:
        locked = await lockout.wrong(call.session, project, key, call.now)
        return lockout.LOCKED if locked else v.refusal("INVALID_CODE", "The code is not right.")
    row.last_step = step
    await lockout.clear(call.session, project, key)
    user.last_login_at = call.now
    answer = await tokens.session_for(call, project, user, "password")
    answer["kind"] = "identitytoolkit#FinalizeMfaSignInResponse"
    return answer
