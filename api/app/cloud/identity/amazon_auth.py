"""Sign-in of Amazon Cognito on this machine: the password flows, the challenges that follow them
(a new password, a code from the authenticator app, setting one up), refresh tokens, sign-out,
and the password reset by code.

A wrong password is counted in its own transaction (keep_failure), and five in a row lock the
user for a while. A user the pool does not know is answered as Cognito's LEGACY or ENABLED setting
of the client says. The password is checked with the app's own hasher, so a hash made by the app
signs in here too.
"""

import asyncio
import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import case, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import UNKNOWN_HASH, passwords
from app.cloud import tokens as session_tokens
from app.cloud.auth import server_secret
from app.cloud.call import Refused
from app.cloud.identity import amazon_codes as codes
from app.cloud.identity import amazon_mfa as mfa
from app.cloud.identity import amazon_refused as refused_by
from app.cloud.identity.amazon_clients import (
    client_and_pool,
    secret_hash_ok,
    secret_of,
)
from app.cloud.identity.amazon_common import (
    Ask,
    Params,
    check_password,
    issuer,
    keep_failure,
    mapping,
    optional,
    pool_of,
    required,
    user_of,
)
from app.cloud.identity.amazon_pools import pool_for
from app.cloud.identity.amazon_tokens import PoolKey, TokenRefused, peek, sign, verify
from app.cloud.identity.amazon_users import CONFIRMED, FORCE_CHANGE, UNCONFIRMED
from app.cloud.identity.settings_amazon import amazon_settings
from app.cloud.identity.tables_amazon import (
    CognitoClient,
    CognitoPool,
    CognitoSession,
    CognitoUser,
)

SESSION_CLOUD = "identity-amazon-session"
ACCESS_SECONDS = 3600
INCORRECT = "Incorrect username or password."
# The flows and the client setting each needs. Admin flows are for AdminInitiateAuth only.
PASSWORD_FLOWS = {
    "USER_PASSWORD_AUTH": "ALLOW_USER_PASSWORD_AUTH",
    "ADMIN_USER_PASSWORD_AUTH": "ALLOW_ADMIN_USER_PASSWORD_AUTH",
    "ADMIN_NO_SRP_AUTH": "ADMIN_NO_SRP_AUTH",
}
ADMIN_FLOWS = frozenset({"ADMIN_USER_PASSWORD_AUTH", "ADMIN_NO_SRP_AUTH"})
REFRESH_FLOWS = frozenset({"REFRESH_TOKEN_AUTH", "REFRESH_TOKEN"})
NEW_PASSWORD = "NEW_PASSWORD_REQUIRED"
TOTP = "SOFTWARE_TOKEN_MFA"
MFA_SETUP = "MFA_SETUP"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def key_of(pool: CognitoPool) -> PoolKey:
    return PoolKey(pool.signing_key, pool.public_key, pool.key_id)


def _issued(
    ask: Ask, pool: CognitoPool, client: CognitoClient, user: CognitoUser, refresh: bool
) -> dict[str, Any]:
    """Access and ID tokens signed with the pool's key, and a refresh token when asked for."""
    now = ask.now
    secret = server_secret(ask.call.settings)
    key = key_of(pool)
    iss = issuer(ask.call.settings.cloud_region, pool.id)
    issued = int(now.timestamp())
    base = {"iss": iss, "iat": issued, "exp": issued + ACCESS_SECONDS, "auth_time": issued}
    access = base | {
        "sub": user.sub,
        "client_id": client.id,
        "token_use": "access",
        "scope": "aws.cognito.signin.user.admin",
        "username": user.username,
        "jti": str(uuid.uuid4()),
    }
    identity = (
        dict(user.attributes)
        | base
        | {
            "sub": user.sub,
            "aud": client.id,
            "token_use": "id",
            "cognito:username": user.username,
        }
    )
    out: dict[str, Any] = {
        "AccessToken": sign(secret, key, access),
        "IdToken": sign(secret, key, identity),
        "ExpiresIn": ACCESS_SECONDS,
        "TokenType": "Bearer",
    }
    if refresh:
        token = secrets.token_urlsafe(48)
        lifetime = timedelta(days=amazon_settings().identity_amazon_refresh_days)
        ask.session.add(
            CognitoSession(
                id=str(uuid.uuid4()),
                pool_id=pool.id,
                client_id=client.id,
                sub=user.sub,
                digest=_digest(token),
                expires_at=now + lifetime,
                revoked=False,
                created_at=now,
            )
        )
        out["RefreshToken"] = token
    return out


def _session_token(
    ask: Ask, pool: CognitoPool, client: CognitoClient, user: CognitoUser, step: str
) -> str:
    """The Session a challenge hands out: signed by this server, for one step, and short-lived."""
    claims = {"pool": pool.id, "client": client.id, "sub": user.sub, "challenge": step}
    return session_tokens.issue(server_secret(ask.call.settings), SESSION_CLOUD, claims, ask.now)


def _open_session(
    ask: Ask, token: str | None, step: str, pool: CognitoPool, client: CognitoClient
) -> str:
    """Checks a Session for this step, pool and client. Returns the user's id (sub)."""
    if not token:
        raise Refused("InvalidParameterException", "Session is required for this challenge.", 400)
    try:
        secret = server_secret(ask.call.settings)
        claims = session_tokens.check(secret, token, SESSION_CLOUD, ask.now)
    except session_tokens.TokenError:
        raise Refused(
            "NotAuthorizedException", "Your session has expired or is not valid."
        ) from None
    if claims.get("challenge") != step or claims.get("pool") != pool.id:
        raise Refused("NotAuthorizedException", "The session is for another challenge.")
    if claims.get("client") != client.id:
        raise Refused("NotAuthorizedException", "The session is for another client.")
    # Only this server signs a Session, and it always names the user's sub.
    return str(claims.get("sub"))


async def _user_by_sub(
    session: AsyncSession, pool: CognitoPool, sub: str, lock: bool = False
) -> CognitoUser:
    """The user with this sub. `lock` takes a transaction lock on the user's key, not on the row:
    a wrong try is counted from a second transaction, which must not wait on this one. Two calls
    then cannot both take the same TOTP step, because the second reads the step after the first
    has committed."""
    if lock:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"identity-amazon-user:{pool.id}:{sub}"},
        )
    user = await session.scalar(
        select(CognitoUser).where(CognitoUser.pool_id == pool.id, CognitoUser.sub == sub)
    )
    if user is None:
        raise Refused("UserNotFoundException", "User does not exist.", 400)
    return user


def _challenge(name: str, session: str, params: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "ChallengeName": name,
        "Session": session,
        "ChallengeParameters": params or {"USER_ID_FOR_SRP": ""},
    }


def _locked(user: CognitoUser, now: datetime) -> bool:
    return user.locked_until is not None and user.locked_until > now


async def count_wrong(ask: Ask, user_id: int) -> None:
    """Counts a wrong try and locks the user when it reaches the limit. Its own transaction."""
    settings = amazon_settings()
    reach = CognitoUser.failed_tries + 1 >= settings.identity_amazon_lock_tries
    lock_until = ask.now + timedelta(minutes=settings.identity_amazon_lock_minutes)

    async def count(session: AsyncSession) -> None:
        await session.execute(
            update(CognitoUser)
            .where(CognitoUser.id == user_id)
            .values(
                failed_tries=CognitoUser.failed_tries + 1,
                locked_until=case((reach, lock_until), else_=CognitoUser.locked_until),
            )
        )

    await keep_failure(ask.call, count)


def _clear_tries(user: CognitoUser) -> None:
    if user.failed_tries or user.locked_until is not None:
        user.failed_tries = 0
        user.locked_until = None


def _active(user: CognitoUser) -> None:
    """A disabled user finishes no sign-in, even one whose challenge was begun before the
    disable."""
    if not user.enabled:
        raise Refused("NotAuthorizedException", "User is disabled.")


async def _password_sign_in(
    ask: Ask, client: CognitoClient, pool: CognitoPool, auth: Params, admin: bool
) -> dict[str, Any]:
    username = required(auth, "USERNAME")
    password = required(auth, "PASSWORD")
    secret_hash_ok(ask.call, client, username, optional(auth, "SECRET_HASH"))
    user = await user_of(ask.session, pool, username)
    hiding = client.config.get("PreventUserExistenceErrors") == "ENABLED"
    if user is None:
        # The same hashing work as for a real user, so the time does not tell the two apart.
        await asyncio.to_thread(passwords.verify, password, UNKNOWN_HASH)
        if hiding:
            raise Refused("NotAuthorizedException", INCORRECT)
        raise Refused("UserNotFoundException", "User does not exist.", 400)
    if _locked(user, ask.now):
        raise Refused("NotAuthorizedException", INCORRECT)
    stored = user.password_hash
    if stored is None or not await asyncio.to_thread(passwords.verify, password, stored):
        await count_wrong(ask, user.id)
        raise Refused("NotAuthorizedException", INCORRECT)
    if not user.enabled:
        raise Refused("NotAuthorizedException", "User is disabled.")
    if user.status == UNCONFIRMED:
        raise Refused("UserNotConfirmedException", "User is not confirmed.")
    _clear_tries(user)
    return await _after_password(ask, client, pool, user)


async def _after_password(
    ask: Ask, client: CognitoClient, pool: CognitoPool, user: CognitoUser
) -> dict[str, Any]:
    """What the sign-in asks for next: a new password, a code, a set-up, or the tokens."""
    if user.status == FORCE_CHANGE:
        token = _session_token(ask, pool, client, user, NEW_PASSWORD)
        params = {"USER_ID_FOR_SRP": user.username, "requiredAttributes": "[]"}
        return _challenge(NEW_PASSWORD, token, params)
    if user.mfa_on:
        token = _session_token(ask, pool, client, user, TOTP)
        return _challenge(TOTP, token, {"USER_ID_FOR_SRP": user.username})
    if pool.config.get("MfaConfiguration") == "ON":
        token = _session_token(ask, pool, client, user, MFA_SETUP)
        return _challenge(MFA_SETUP, token)
    return {"AuthenticationResult": _issued(ask, pool, client, user, refresh=True)}


async def _refresh(
    ask: Ask, client: CognitoClient, pool: CognitoPool, token: str
) -> dict[str, Any]:
    row = await ask.session.scalar(
        select(CognitoSession).where(CognitoSession.digest == _digest(token))
    )
    if (
        row is None
        or row.revoked
        or row.expires_at <= ask.now
        or row.pool_id != pool.id
        or row.client_id != client.id
    ):
        raise Refused("NotAuthorizedException", "Refresh Token has been revoked")
    user = await _user_by_sub(ask.session, pool, row.sub)
    if not user.enabled:
        raise Refused("NotAuthorizedException", "User is disabled.")
    return {"AuthenticationResult": _issued(ask, pool, client, user, refresh=False)}


def _check_flow(flow: str, explicit: list[str], admin: bool) -> None:
    if flow in REFRESH_FLOWS:
        if "ALLOW_REFRESH_TOKEN_AUTH" not in explicit:
            raise Refused(
                "InvalidParameterException", "Refresh sign-in is not enabled for this client.", 400
            )
        return
    if flow in ADMIN_FLOWS and not admin:
        raise Refused("InvalidParameterException", f"{flow} is sent with AdminInitiateAuth.", 400)
    if flow in PASSWORD_FLOWS:
        if PASSWORD_FLOWS[flow] not in explicit:
            raise Refused(
                "InvalidParameterException",
                f"Initiation of auth flow {flow} is not enabled for this client.",
                400,
            )
        return
    if flow in ("USER_SRP_AUTH", "USER_AUTH", "CUSTOM_AUTH"):
        raise refused_by.feature(refused_by.reason(flow))
    raise Refused("InvalidParameterException", f"{flow} is not an auth flow.", 400)


async def _initiate(
    ask: Ask, client: CognitoClient, pool: CognitoPool, admin: bool
) -> dict[str, Any]:
    flow = required(ask.params, "AuthFlow")
    auth = mapping(ask.params, "AuthParameters")
    _check_flow(flow, client.config.get("ExplicitAuthFlows", []), admin)
    if flow in REFRESH_FLOWS:
        return await _refresh(ask, client, pool, required(auth, "REFRESH_TOKEN"))
    return await _password_sign_in(ask, client, pool, auth, admin)


async def initiate_auth(ask: Ask) -> dict[str, Any]:
    client, pool = await client_and_pool(ask.session, required(ask.params, "ClientId"))
    return await _initiate(ask, client, pool, admin=False)


async def admin_initiate_auth(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    client = await ask.session.get(CognitoClient, required(ask.params, "ClientId"))
    if client is None or client.pool_id != pool.id:
        raise Refused("ResourceNotFoundException", "User pool client does not exist.", 400)
    return await _initiate(ask, client, pool, admin=True)


# Challenges this machine does not answer, by name. The reasons are in amazon_refused.py.
UNANSWERED = frozenset(
    {
        "SMS_MFA",
        "SMS_OTP",
        "EMAIL_OTP",
        "SELECT_MFA_TYPE",
        "SELECT_CHALLENGE",
        "PASSWORD_VERIFIER",
        "PASSWORD_SRP",
        "DEVICE_SRP_AUTH",
        "DEVICE_PASSWORD_VERIFIER",
        "WEB_AUTHN",
        "CUSTOM_CHALLENGE",
    }
)


async def _respond(
    ask: Ask, client: CognitoClient, pool: CognitoPool, name: str, responses: Params
) -> dict[str, Any]:
    if name in UNANSWERED:
        raise refused_by.feature(refused_by.reason(name))
    session = optional(ask.params, "Session")
    if name == NEW_PASSWORD:
        sub = _open_session(ask, session, NEW_PASSWORD, pool, client)
        user = await _user_by_sub(ask.session, pool, str(sub))
        _active(user)
        # A Session for this step lives a while: once the password is set, it must not set one
        # again.
        if user.status != FORCE_CHANGE:
            raise Refused("NotAuthorizedException", "The password is already set; sign in again.")
        secret_hash_ok(ask.call, client, user.username, optional(responses, "SECRET_HASH"))
        new = required(responses, "NEW_PASSWORD")
        check_password(pool.config.get("Policies", {}).get("PasswordPolicy", {}), new)
        user.password_hash = passwords.hash(new)
        user.status = CONFIRMED
        user.updated_at = ask.now
        _clear_tries(user)
        return await _after_password(ask, client, pool, user)
    if name == TOTP:
        sub = _open_session(ask, session, TOTP, pool, client)
        # Locked with the password: a code is not tried while the lock lasts.
        user = await _user_by_sub(ask.session, pool, str(sub), lock=True)
        _active(user)
        if _locked(user, ask.now):
            raise Refused("NotAuthorizedException", INCORRECT)
        code = required(responses, "SOFTWARE_TOKEN_MFA_CODE")
        try:
            step = mfa.check_user_code(ask.call.settings, user, code, ask.now)
        except Refused:
            # A code that is wrong or spent counts as a wrong try.
            await count_wrong(ask, user.id)
            raise Refused("CodeMismatchException", "Invalid code received for user.", 400) from None
        user.mfa_step = step
        user.updated_at = ask.now
        _clear_tries(user)
        return {"AuthenticationResult": _issued(ask, pool, client, user, refresh=True)}
    if name == MFA_SETUP:
        sub = _open_session(ask, session, MFA_SETUP, pool, client)
        user = await _user_by_sub(ask.session, pool, str(sub))
        _active(user)
        if not user.mfa_on:
            raise Refused(
                "InvalidParameterException",
                "Set up the authenticator and check a code first.",
                400,
            )
        return {"AuthenticationResult": _issued(ask, pool, client, user, refresh=True)}
    raise Refused("InvalidParameterException", f"{name} is not a challenge of this machine.", 400)


async def respond_to_auth_challenge(ask: Ask) -> dict[str, Any]:
    client, pool = await client_and_pool(ask.session, required(ask.params, "ClientId"))
    name = required(ask.params, "ChallengeName")
    responses = mapping(ask.params, "ChallengeResponses")
    return await _respond(ask, client, pool, name, responses)


async def admin_respond_to_auth_challenge(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    client = await ask.session.get(CognitoClient, required(ask.params, "ClientId"))
    if client is None or client.pool_id != pool.id:
        raise Refused("ResourceNotFoundException", "User pool client does not exist.", 400)
    name = required(ask.params, "ChallengeName")
    responses = mapping(ask.params, "ChallengeResponses")
    return await _respond(ask, client, pool, name, responses)


async def refresh_tokens(ask: Ask) -> dict[str, Any]:
    """GetTokensFromRefreshToken: new access and ID tokens from a refresh token."""
    client, pool = await client_and_pool(ask.session, required(ask.params, "ClientId"))
    _client_secret(ask, client, optional(ask.params, "ClientSecret"))
    return await _refresh(ask, client, pool, required(ask.params, "RefreshToken"))


def _client_secret(ask: Ask, client: CognitoClient, given: str | None) -> None:
    secret = secret_of(ask.call, client)
    # Bytes, not text: compare_digest refuses text with a character outside ASCII.
    if secret is not None and (
        given is None or not hmac.compare_digest(secret.encode(), given.encode())
    ):
        raise Refused(
            "NotAuthorizedException", f"Unable to verify secret hash for client {client.id}."
        )


async def revoke_token(ask: Ask) -> dict[str, Any]:
    """RevokeToken: answers the same whether or not the token was known, as RFC 7009 asks."""
    client, pool = await client_and_pool(ask.session, required(ask.params, "ClientId"))
    _client_secret(ask, client, optional(ask.params, "ClientSecret"))
    token = optional(ask.params, "Token") or ""
    await ask.session.execute(
        update(CognitoSession)
        .where(
            CognitoSession.digest == _digest(token),
            CognitoSession.pool_id == pool.id,
            CognitoSession.client_id == client.id,
        )
        .values(revoked=True)
    )
    return {}


async def sign_out_everywhere(session: AsyncSession, user: CognitoUser, now: datetime) -> None:
    """Ends every refresh session of the user, and refuses the access tokens issued before now."""
    await session.execute(
        update(CognitoSession)
        .where(CognitoSession.pool_id == user.pool_id, CognitoSession.sub == user.sub)
        .values(revoked=True)
    )
    user.tokens_valid_from = now
    user.updated_at = now


async def admin_user_global_sign_out(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    user = await user_of(ask.session, pool, required(ask.params, "Username"))
    if user is None:
        raise Refused("UserNotFoundException", "User does not exist.", 400)
    await sign_out_everywhere(ask.session, user, ask.now)
    return {}


async def access_user(
    ask: Ask, token: str, use: str = "access"
) -> tuple[CognitoPool, CognitoUser, dict[str, Any]]:
    """The pool, user and claims of one of our tokens, checked against its pool's key and times."""
    try:
        claims = peek(token)
        iss = claims.get("iss")
        if not isinstance(iss, str) or not iss.startswith("https://cognito-idp."):
            raise TokenRefused("The token was not given out by a user pool.")
        pool = await pool_of(ask.session, iss.rsplit("/", 1)[-1])
        claims = verify(key_of(pool), token, ask.now)
    except TokenRefused as error:
        raise Refused("NotAuthorizedException", str(error)) from None
    except Refused:
        raise Refused("NotAuthorizedException", "Invalid token.") from None
    region = ask.call.settings.cloud_region
    if claims.get("token_use") != use or claims.get("iss") != issuer(region, pool.id):
        raise Refused("NotAuthorizedException", "Invalid token.")
    user = await _user_by_sub(ask.session, pool, str(claims.get("sub")))
    issued = claims.get("iat")
    cut = user.tokens_valid_from
    if cut is not None and isinstance(issued, int) and issued < cut.timestamp():
        raise Refused("NotAuthorizedException", "Access Token has been revoked")
    return pool, user, claims


async def global_sign_out(ask: Ask) -> dict[str, Any]:
    _, user, _ = await access_user(ask, required(ask.params, "AccessToken"))
    await sign_out_everywhere(ask.session, user, ask.now)
    return {}


async def forgot_password(ask: Ask) -> dict[str, Any]:
    client, pool = await client_and_pool(ask.session, required(ask.params, "ClientId"))
    username = required(ask.params, "Username")
    secret_hash_ok(ask.call, client, username, optional(ask.params, "SecretHash"))
    user = await user_of(ask.session, pool, username)
    hidden = client.config.get("PreventUserExistenceErrors") == "ENABLED"
    if user is None:
        if hidden:
            return {"CodeDeliveryDetails": codes.blank()}
        raise Refused("UserNotFoundException", "User does not exist.", 400)
    address = user.attributes.get("email")
    if not isinstance(address, str) or not address:
        if hidden:
            return {"CodeDeliveryDetails": codes.blank()}
        raise Refused(
            "InvalidParameterException", "Password reset needs a verified email on the user.", 400
        )
    details = await codes.send_for(
        ask.call, pool, user.sub, address, codes.FORGOT, "Reset your password", hidden
    )
    return {"CodeDeliveryDetails": details}


async def confirm_forgot_password(ask: Ask) -> dict[str, Any]:
    client, pool = await client_and_pool(ask.session, required(ask.params, "ClientId"))
    username = required(ask.params, "Username")
    secret_hash_ok(ask.call, client, username, optional(ask.params, "SecretHash"))
    user = await user_of(ask.session, pool, username)
    if user is None:
        if client.config.get("PreventUserExistenceErrors") == "ENABLED":
            raise Refused("CodeMismatchException", "Invalid verification code provided, try again.")
        raise Refused("UserNotFoundException", "User does not exist.", 400)
    code = required(ask.params, "ConfirmationCode")
    await codes.check(ask.call, pool.id, user.sub, codes.FORGOT, code)
    password = required(ask.params, "Password")
    check_password(pool.config.get("Policies", {}).get("PasswordPolicy", {}), password)
    user.password_hash = passwords.hash(password)
    if user.status == FORCE_CHANGE:
        user.status = CONFIRMED
    _clear_tries(user)
    user.updated_at = ask.now
    return {}
