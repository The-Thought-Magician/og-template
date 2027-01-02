"""Calls that act for one user: the user's own access token, or an admin's signed call for one user.

A user's token says who is calling; amazon_auth.access_user checks it against the pool's key.
The authenticator app can also be set up from a Session, which the MFA_SETUP challenge hands out,
so that a user who must set it up can do so before any token exists.
"""

import asyncio
from typing import Any

from sqlalchemy import delete, select

from app.auth import passwords
from app.cloud import tokens as session_tokens
from app.cloud.auth import server_secret
from app.cloud.call import Refused
from app.cloud.identity import amazon_codes as codes
from app.cloud.identity import amazon_mfa as mfa
from app.cloud.identity import amazon_refused as refused_by
from app.cloud.identity.amazon_auth import (
    INCORRECT,
    MFA_SETUP,
    SESSION_CLOUD,
    access_user,
    count_wrong,
)
from app.cloud.identity.amazon_common import (
    Ask,
    Params,
    attributes,
    check_password,
    invalid,
    optional,
    required,
    strings,
    user_of,
)
from app.cloud.identity.amazon_pools import pool_for
from app.cloud.identity.amazon_users import PROTECTED, SELF_PROTECTED, merged, user_out
from app.cloud.identity.tables_amazon import CognitoPool, CognitoSession, CognitoUser

# Setting an MFA kind this machine does not run is refused, as the pool settings are.
MFA_KINDS = {
    "SMSMfaSettings": refused_by.sms_refusal,
    "EmailMfaSettings": lambda: refused_by.feature(refused_by.EMAIL_OTP),
    "WebAuthnMfaSettings": lambda: refused_by.feature(refused_by.WEBAUTHN),
}


async def _mine(ask: Ask) -> tuple[CognitoPool, CognitoUser]:
    """The user of the access token in the call."""
    pool, user, _ = await access_user(ask, required(ask.params, "AccessToken"))
    return pool, user


async def get_user(ask: Ask) -> dict[str, Any]:
    _, user = await _mine(ask)
    # GetUser names its attribute list UserAttributes; UserType, in the list calls, says Attributes.
    out = user_out(user)
    out["UserAttributes"] = out.pop("Attributes")
    return out


async def delete_user(ask: Ask) -> dict[str, Any]:
    pool, user = await _mine(ask)
    await ask.session.execute(
        delete(CognitoSession).where(
            CognitoSession.pool_id == pool.id, CognitoSession.sub == user.sub
        )
    )
    await ask.session.delete(user)
    return {}


async def update_user_attributes(ask: Ask) -> dict[str, Any]:
    pool, user = await _mine(ask)
    changes = attributes(ask.params, "UserAttributes")
    if any(name in SELF_PROTECTED for name in changes):
        raise invalid("The attribute is set by the server and cannot be given.")
    before = user.attributes.get("email")
    user.attributes = merged(user.attributes, changes)
    user.updated_at = ask.now
    address = user.attributes.get("email")
    if "email" not in changes or address == before or not isinstance(address, str):
        return {"CodeDeliveryDetailsList": []}
    details = await codes.send(
        ask.call, pool, user.sub, address, codes.EMAIL_CHANGE, "Confirm your new email"
    )
    return {"CodeDeliveryDetailsList": [details]}


async def delete_user_attributes(ask: Ask) -> dict[str, Any]:
    _, user = await _mine(ask)
    names = strings(ask.params, "UserAttributeNames")
    if any(name in PROTECTED for name in names):
        raise invalid("The attribute sub cannot be removed.")
    user.attributes = {k: v for k, v in user.attributes.items() if k not in names}
    user.updated_at = ask.now
    return {}


async def get_user_attribute_verification_code(ask: Ask) -> dict[str, Any]:
    pool, user = await _mine(ask)
    name = required(ask.params, "AttributeName")
    if name != "email":
        raise refused_by.feature("Only the email attribute can be verified on this machine.")
    address = user.attributes.get("email")
    if not isinstance(address, str) or not address:
        raise invalid("The user has no email to send a code to.")
    details = await codes.send(
        ask.call, pool, user.sub, address, codes.EMAIL_CHANGE, "Your verification code"
    )
    return {"CodeDeliveryDetails": details}


async def verify_user_attribute(ask: Ask) -> dict[str, Any]:
    pool, user = await _mine(ask)
    name = required(ask.params, "AttributeName")
    if name != "email":
        raise refused_by.feature("Only the email attribute can be verified on this machine.")
    await codes.check(ask.call, pool.id, user.sub, codes.EMAIL_CHANGE, required(ask.params, "Code"))
    user.attributes = user.attributes | {"email_verified": "true"}
    user.updated_at = ask.now
    return {}


async def change_password(ask: Ask) -> dict[str, Any]:
    pool, user = await _mine(ask)
    proposed = required(ask.params, "ProposedPassword")
    previous = required(ask.params, "PreviousPassword")
    # The same lock and count as sign-in: an access token must not guess the old password freely.
    locked = user.locked_until is not None and user.locked_until > ask.now
    if locked or user.password_hash is None or not await _verify(user.password_hash, previous):
        if not locked:
            await count_wrong(ask, user.id)
        raise Refused("NotAuthorizedException", INCORRECT)
    check_password(pool.config.get("Policies", {}).get("PasswordPolicy", {}), proposed)
    user.password_hash = passwords.hash(proposed)
    user.failed_tries = 0
    user.locked_until = None
    user.updated_at = ask.now
    return {}


async def _verify(hashed: str, password: str) -> bool:
    return await asyncio.to_thread(passwords.verify, password, hashed)


async def _session_user(ask: Ask, session: str) -> tuple[CognitoPool, CognitoUser]:
    """The user a set-up Session names. Only the MFA_SETUP challenge hands one out."""
    try:
        claims = session_tokens.check(
            server_secret(ask.call.settings), session, SESSION_CLOUD, ask.now
        )
    except session_tokens.TokenError:
        raise Refused(
            "NotAuthorizedException", "Your session has expired or is not valid."
        ) from None
    if claims.get("challenge") != MFA_SETUP:
        raise Refused("NotAuthorizedException", "The session is not for setting up a token.")
    pool = await pool_for_id(ask, str(claims.get("pool")))
    user = await user_of_sub(ask, pool, str(claims.get("sub")))
    # A Session only sets up a first token. Once one is on, a Session must not replace it, or a
    # holder of an old Session could swap the authenticator and skip the code.
    if user.mfa_on:
        raise Refused("NotAuthorizedException", "The authenticator is already set up.")
    return pool, user


async def pool_for_id(ask: Ask, pool_id: str) -> CognitoPool:
    pool = await ask.session.get(CognitoPool, pool_id)
    if pool is None:
        raise Refused("NotAuthorizedException", "Your session has expired or is not valid.")
    return pool


async def user_of_sub(ask: Ask, pool: CognitoPool, sub: str) -> CognitoUser:
    user = await ask.session.scalar(
        select(CognitoUser).where(CognitoUser.pool_id == pool.id, CognitoUser.sub == sub)
    )
    if user is None:
        raise Refused("NotAuthorizedException", "Your session has expired or is not valid.")
    return user


async def associate_software_token(ask: Ask) -> dict[str, Any]:
    session = optional(ask.params, "Session")
    if session is not None:
        _, user = await _session_user(ask, session)
        out = await mfa.associate(ask, user)
        return out | {"Session": session}
    _, user = await _mine(ask)
    return await mfa.associate(ask, user)


async def verify_software_token(ask: Ask) -> dict[str, Any]:
    if ask.params.get("FriendlyDeviceName") is not None:
        raise refused_by.feature("Device names are not kept on this machine.")
    code = required(ask.params, "UserCode")
    session = optional(ask.params, "Session")
    if session is not None:
        _, user = await _session_user(ask, session)
        out = await mfa.verify(ask, user, code)
        return out | {"Session": session}
    _, user = await _mine(ask)
    return await mfa.verify(ask, user, code)


def _apply_preference(ask: Ask, user: CognitoUser, params: Params) -> None:
    for name, refusal in MFA_KINDS.items():
        if params.get(name) is not None:
            raise refusal()
    software = params.get("SoftwareTokenMfaSettings")
    if software is not None:
        if not isinstance(software, dict):
            raise invalid("SoftwareTokenMfaSettings must be a structure.")
        mfa.set_preference(ask, user, software)


async def set_user_mfa_preference(ask: Ask) -> dict[str, Any]:
    _, user = await _mine(ask)
    _apply_preference(ask, user, ask.params)
    return {}


async def admin_set_user_mfa_preference(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    user = await user_of(ask.session, pool, required(ask.params, "Username"))
    if user is None:
        raise Refused("UserNotFoundException", "User does not exist.", 400)
    _apply_preference(ask, user, ask.params)
    return {}
