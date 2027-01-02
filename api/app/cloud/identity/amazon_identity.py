"""Cognito identity pools: their settings and roles, the identities in them, and their tokens.

An identity pool is made with an admin's signed call, and a key sees only its own pools. A caller
with no login gets an identity only where the pool allows unauthenticated identities. A login is
checked only for a Cognito user pool: its ID token is checked with that pool's key, and the client
must be one the identity pool lists. Other providers (Google, SAML, OIDC, developer logins) are
refused with a plain sentence. GetCredentialsForIdentity is refused in amazon_refused.py, because
this machine cannot issue AWS credentials.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import false, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller, server_secret
from app.cloud.call import Refused
from app.cloud.identity import amazon_refused as refused_by
from app.cloud.identity.amazon_auth import access_user
from app.cloud.identity.amazon_common import (
    MAX_PAGE,
    Ask,
    Params,
    epoch,
    flag,
    invalid,
    lock_pool_count,
    mapping,
    new_identity_id,
    optional,
    owned,
    page_in,
    page_out,
    required,
    strings,
    whole,
)
from app.cloud.identity.amazon_pools import _signed
from app.cloud.identity.amazon_tokens import PoolKey, new_key, sign
from app.cloud.identity.settings_amazon import amazon_settings
from app.cloud.identity.tables_amazon import CognitoIdentity, CognitoIdentityPool

ISSUER = "https://cognito-identity.amazonaws.com"
OPEN_ID_SECONDS = 600
MAX_DELETE = 60
UNAUTHENTICATED_OFF = "Unauthenticated access is disabled for this identity pool."
COGNITO_PREFIX = "cognito-idp."
SETTINGS = frozenset(
    {
        "IdentityPoolName",
        "AllowUnauthenticatedIdentities",
        "AllowClassicFlow",
        "SupportedLoginProviders",
        "DeveloperProviderName",
        "OpenIdConnectProviderARNs",
        "CognitoIdentityProviders",
        "SamlProviderARNs",
        "IdentityPoolTags",
    }
)


def _key(pool: CognitoIdentityPool) -> PoolKey:
    return PoolKey(pool.signing_key, pool.public_key, pool.key_id)


def _check_settings(settings: Params) -> dict[str, Any]:
    """The pool's settings as Cognito names them, with what this machine cannot run refused."""
    unknown = sorted(set(settings) - SETTINGS)
    if unknown:
        raise invalid(f"{unknown[0]} is not a setting of an identity pool.")
    if settings.get("DeveloperProviderName"):
        raise refused_by.feature(refused_by.DEVELOPER)
    if settings.get("OpenIdConnectProviderARNs") or settings.get("SamlProviderARNs"):
        raise refused_by.feature(refused_by.OUTSIDE)
    if settings.get("SupportedLoginProviders"):
        raise refused_by.feature(refused_by.OUTSIDE)
    out: dict[str, Any] = {}
    for key in ("AllowUnauthenticatedIdentities", "AllowClassicFlow"):
        if key in settings:
            out[key] = flag(settings, key)
    out["SupportedLoginProviders"] = mapping(settings, "SupportedLoginProviders")
    out["CognitoIdentityProviders"] = _cognito_providers(settings)
    out["IdentityPoolTags"] = mapping(settings, "IdentityPoolTags")
    return out


def _cognito_providers(settings: Params) -> list[dict[str, Any]]:
    """Each user pool and client the identity pool accepts logins from."""
    out: list[dict[str, Any]] = []
    listed = settings.get("CognitoIdentityProviders", [])
    if not isinstance(listed, list):
        raise invalid("CognitoIdentityProviders must be a list.")
    for item in listed:
        if not isinstance(item, dict):
            raise invalid("CognitoIdentityProviders must be a list of provider structures.")
        name, client = item.get("ProviderName"), item.get("ClientId")
        if not isinstance(name, str) or not isinstance(client, str):
            raise invalid("Each Cognito provider needs a ProviderName and a ClientId.")
        out.append({"ProviderName": name, "ClientId": client, "ServerSideTokenCheck": False})
    return out


def _pool_out(pool: CognitoIdentityPool) -> dict[str, Any]:
    out: dict[str, Any] = {"IdentityPoolId": pool.id, "IdentityPoolName": pool.name}
    out |= {
        "AllowUnauthenticatedIdentities": False,
        "AllowClassicFlow": False,
        "SupportedLoginProviders": {},
        "OpenIdConnectProviderARNs": [],
        "SamlProviderARNs": [],
        "IdentityPoolTags": {},
    }
    out |= pool.config
    return out


def _identity_pool_owned(ask: Ask, pool: CognitoIdentityPool) -> None:
    owned(ask.caller, pool.owner_key, pool.name, f"Identity pool {pool.id}")


async def _pool_of(ask: Ask, pool_id: str) -> CognitoIdentityPool:
    pool = await ask.session.get(CognitoIdentityPool, pool_id)
    if pool is None:
        raise Refused("ResourceNotFoundException", f"Identity pool {pool_id} does not exist.", 400)
    return pool


async def _owned_pool(ask: Ask, pool_id: str) -> CognitoIdentityPool:
    pool = await _pool_of(ask, pool_id)
    _identity_pool_owned(ask, pool)
    return pool


async def create_identity_pool(ask: Ask) -> dict[str, Any]:
    caller: Caller = _signed(ask)
    name = required(ask.params, "IdentityPoolName")
    if not caller.may_use_identity(name):
        raise invalid("This key may not make an identity pool with that name.")
    if "AllowUnauthenticatedIdentities" not in ask.params:
        raise invalid("AllowUnauthenticatedIdentities is required.")
    settings = ask.call.settings
    await lock_pool_count(ask.session, caller.key_id, "identity-pools")
    made = await ask.session.scalar(
        select(func.count())
        .select_from(CognitoIdentityPool)
        .where(CognitoIdentityPool.owner_key == caller.key_id)
    )
    if (made or 0) >= amazon_settings().identity_amazon_pool_limit:
        raise Refused(
            "LimitExceededException", "This key has made as many identity pools as it may."
        )
    config = _check_settings(ask.params)
    key = new_key(server_secret(settings))
    pool = CognitoIdentityPool(
        id=new_identity_id(settings.cloud_region),
        name=name,
        owner_key=caller.key_id,
        config=config,
        roles={},
        role_mappings={},
        key_id=key.key_id,
        signing_key=key.sealed,
        public_key=key.public_pem,
        created_at=ask.now,
        updated_at=ask.now,
    )
    ask.session.add(pool)
    await ask.session.flush()
    return _pool_out(pool)


async def describe_identity_pool(ask: Ask) -> dict[str, Any]:
    pool = await _owned_pool(ask, required(ask.params, "IdentityPoolId"))
    return _pool_out(pool)


async def update_identity_pool(ask: Ask) -> dict[str, Any]:
    pool = await _owned_pool(ask, required(ask.params, "IdentityPoolId"))
    name = required(ask.params, "IdentityPoolName")
    if not _signed(ask).may_use_identity(name):
        raise invalid("This key may not name an identity pool that way.")
    if "AllowUnauthenticatedIdentities" not in ask.params:
        raise invalid("AllowUnauthenticatedIdentities is required.")
    body = {k: v for k, v in ask.params.items() if k != "IdentityPoolId"}
    config = _check_settings(body)
    pool.name = name
    pool.config = pool.config | config
    pool.updated_at = ask.now
    return _pool_out(pool)


async def delete_identity_pool(ask: Ask) -> dict[str, Any]:
    pool = await _owned_pool(ask, required(ask.params, "IdentityPoolId"))
    await ask.session.delete(pool)
    return {}


async def list_identity_pools(ask: Ask) -> dict[str, Any]:
    caller = _signed(ask)
    limit = whole(ask.params, "MaxResults", 1, MAX_PAGE)
    if limit is None:
        raise invalid("MaxResults is required.")
    offset = page_in(ask.call, ask.params.get("NextToken"), "identity-pools")
    # The name prefix is a SQL condition, so the page and its next token count only what the key
    # sees.
    rows = await ask.session.scalars(
        select(CognitoIdentityPool)
        .where(CognitoIdentityPool.owner_key == caller.key_id)
        .where(_under_prefix(caller, CognitoIdentityPool.name))
        .order_by(CognitoIdentityPool.id)
        .offset(offset)
        .limit(limit + 1)
    )
    found = list(rows)
    out: dict[str, Any] = {
        "IdentityPools": [
            {"IdentityPoolId": p.id, "IdentityPoolName": p.name} for p in found[:limit]
        ]
    }
    if len(found) > limit:
        out["NextToken"] = page_out(ask.call, "identity-pools", offset + limit)
    return out


def _under_prefix(caller: Caller, column: Any) -> Any:
    if caller.identity_prefix is None:
        return false()
    return column.startswith(caller.identity_prefix, autoescape=True)


def _logins_of(params: Params) -> dict[str, str]:
    return mapping(params, "Logins")


async def _cognito_login(ask: Ask, pool: CognitoIdentityPool, logins: dict[str, str]) -> str | None:
    """The user id (sub) of the one login given, when it is a Cognito user pool this pool takes."""
    if not logins:
        return None
    if len(logins) > 1:
        raise refused_by.feature("Only one login at a time is checked on this machine.")
    ((provider, token),) = logins.items()
    if not provider.startswith(COGNITO_PREFIX) or "/" not in provider:
        raise refused_by.feature(refused_by.OUTSIDE)
    listed = pool.config.get("CognitoIdentityProviders", [])
    accepted = [p for p in listed if p["ProviderName"] == provider]
    if not accepted:
        raise Refused("NotAuthorizedException", "This identity pool does not accept that login.")
    pool_id = provider.rsplit("/", 1)[1]
    user_pool, user, claims = await access_user(ask, token, use="id")
    if user_pool.id != pool_id or claims.get("aud") not in {p["ClientId"] for p in accepted}:
        raise Refused("NotAuthorizedException", "The login token is not for this identity pool.")
    return user.sub


async def _identity_for(
    session: AsyncSession,
    pool: CognitoIdentityPool,
    provider: str | None,
    sub: str | None,
    now: datetime,
) -> CognitoIdentity:
    """The identity of a login, made when it is not there yet."""
    if provider is not None and sub is not None:
        # One login, one identity: the lock makes two calls for the same login wait for each other.
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"identity-amazon-login:{pool.id}:{provider}:{sub}"},
        )
        found = await session.scalar(
            select(CognitoIdentity).where(
                CognitoIdentity.pool_id == pool.id,
                CognitoIdentity.logins[provider].astext == sub,
            )
        )
        if found is not None:
            return found
    identity = CognitoIdentity(
        id=new_identity_id(pool.id.split(":", 1)[0]),
        pool_id=pool.id,
        logins={} if provider is None or sub is None else {provider: sub},
        created_at=now,
        updated_at=now,
    )
    session.add(identity)
    await session.flush()
    return identity


async def get_id(ask: Ask) -> dict[str, Any]:
    pool = await _pool_of(ask, required(ask.params, "IdentityPoolId"))
    account = optional(ask.params, "AccountId")
    if account is not None and account != ask.call.settings.cloud_account_id:
        raise invalid("AccountId is not the account of this machine.")
    logins = _logins_of(ask.params)
    sub = await _cognito_login(ask, pool, logins)
    if sub is None and not pool.config.get("AllowUnauthenticatedIdentities"):
        raise Refused("NotAuthorizedException", UNAUTHENTICATED_OFF)
    provider = next(iter(logins), None)
    identity = await _identity_for(ask.session, pool, provider, sub, ask.now)
    return {"IdentityId": identity.id}


async def _identity_of(ask: Ask, identity_id: str) -> CognitoIdentity:
    identity = await ask.session.get(CognitoIdentity, identity_id)
    if identity is None:
        raise Refused("ResourceNotFoundException", f"Identity {identity_id} does not exist.", 400)
    return identity


def _open_id_token(ask: Ask, pool: CognitoIdentityPool, identity: CognitoIdentity, amr: str) -> str:
    issued = int(ask.now.timestamp())
    claims = {
        "iss": ISSUER,
        "sub": identity.id,
        "aud": pool.id,
        "iat": issued,
        "exp": issued + OPEN_ID_SECONDS,
        "amr": [amr],
    }
    return sign(server_secret(ask.call.settings), _key(pool), claims)


async def get_open_id_token(ask: Ask) -> dict[str, Any]:
    identity = await _identity_of(ask, required(ask.params, "IdentityId"))
    pool = await _pool_of(ask, identity.pool_id)
    logins = _logins_of(ask.params)
    sub = await _cognito_login(ask, pool, logins)
    provider = next(iter(logins), None)
    if sub is not None:
        if provider is None or identity.logins.get(provider) != sub:
            raise Refused("NotAuthorizedException", "The logins do not match this identity.")
        amr = "authenticated"
    else:
        if identity.logins:
            raise Refused("NotAuthorizedException", "The logins do not match this identity.")
        if not pool.config.get("AllowUnauthenticatedIdentities"):
            raise Refused("NotAuthorizedException", UNAUTHENTICATED_OFF)
        amr = "unauthenticated"
    token = _open_id_token(ask, pool, identity, amr)
    return {"IdentityId": identity.id, "Token": token}


async def describe_identity(ask: Ask) -> dict[str, Any]:
    identity = await _identity_of(ask, required(ask.params, "IdentityId"))
    await _owned_pool(ask, identity.pool_id)
    return _identity_out(identity)


def _identity_out(identity: CognitoIdentity) -> dict[str, Any]:
    return {
        "IdentityId": identity.id,
        "Logins": sorted(identity.logins),
        "CreationDate": epoch(identity.created_at),
        "LastModifiedDate": epoch(identity.updated_at),
    }


async def list_identities(ask: Ask) -> dict[str, Any]:
    pool = await _owned_pool(ask, required(ask.params, "IdentityPoolId"))
    limit = whole(ask.params, "MaxResults", 1, MAX_PAGE)
    if limit is None:
        raise invalid("MaxResults is required.")
    offset = page_in(ask.call, ask.params.get("NextToken"), f"identities:{pool.id}")
    rows = await ask.session.scalars(
        select(CognitoIdentity)
        .where(CognitoIdentity.pool_id == pool.id)
        .order_by(CognitoIdentity.id)
        .offset(offset)
        .limit(limit + 1)
    )
    found = list(rows)
    out: dict[str, Any] = {
        "IdentityPoolId": pool.id,
        "Identities": [_identity_out(i) for i in found[:limit]],
    }
    if len(found) > limit:
        out["NextToken"] = page_out(ask.call, f"identities:{pool.id}", offset + limit)
    return out


async def delete_identities(ask: Ask) -> dict[str, Any]:
    ids = strings(ask.params, "IdentityIdsToDelete")
    if not ids:
        raise invalid("IdentityIdsToDelete is required.")
    # Cognito takes at most 60 identities in one call; each one is a lookup here.
    if len(ids) > MAX_DELETE:
        raise invalid(f"IdentityIdsToDelete takes at most {MAX_DELETE} identities.")
    caller = _signed(ask)
    unprocessed: list[dict[str, str]] = []
    for identity_id in ids:
        identity = await ask.session.get(CognitoIdentity, identity_id)
        pool = None
        if identity is not None:
            pool = await ask.session.get(CognitoIdentityPool, identity.pool_id)
        if identity is None or pool is None or not _may_see(caller, pool):
            unprocessed.append({"IdentityId": identity_id, "ErrorCode": "AccessDenied"})
            continue
        await ask.session.delete(identity)
    return {"UnprocessedIdentityIds": unprocessed}


def _may_see(caller: Caller, pool: CognitoIdentityPool) -> bool:
    return caller.key_id == pool.owner_key and caller.may_use_identity(pool.name)


async def unlink_identity(ask: Ask) -> dict[str, Any]:
    identity = await _identity_of(ask, required(ask.params, "IdentityId"))
    pool = await _pool_of(ask, identity.pool_id)
    logins = _logins_of(ask.params)
    sub = await _cognito_login(ask, pool, logins)
    if sub is None or identity.logins.get(next(iter(logins))) != sub:
        raise Refused("NotAuthorizedException", "The logins do not match this identity.")
    for provider in strings(ask.params, "LoginsToRemove"):
        identity.logins = {k: v for k, v in identity.logins.items() if k != provider}
    identity.updated_at = ask.now
    return {}


async def set_identity_pool_roles(ask: Ask) -> dict[str, Any]:
    pool = await _owned_pool(ask, required(ask.params, "IdentityPoolId"))
    roles = mapping(ask.params, "Roles")
    mappings = ask.params.get("RoleMappings", {})
    if not isinstance(mappings, dict):
        raise invalid("RoleMappings must be a map.")
    pool.roles = roles
    pool.role_mappings = mappings
    pool.updated_at = ask.now
    return {}


async def get_identity_pool_roles(ask: Ask) -> dict[str, Any]:
    pool = await _owned_pool(ask, required(ask.params, "IdentityPoolId"))
    return {"IdentityPoolId": pool.id, "Roles": pool.roles, "RoleMappings": pool.role_mappings}
