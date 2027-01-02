"""Cognito app clients: their settings, secrets and the flows they may use.

An app client is made inside a user pool. Its settings are kept as Cognito names them. A flow
or a feature this machine does not run (SRP, custom challenges, OAuth grants for the hosted
pages, refresh rotation, Pinpoint analytics, Secrets Manager) is refused when it is given. A
client secret is kept encrypted, because the sign-in checks the SECRET_HASH of each call.
"""

import base64
import hashlib
import hmac
import secrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import box, server_secret
from app.cloud.call import Call, Refused
from app.cloud.identity import amazon_refused as refused_by
from app.cloud.identity.amazon_common import (
    MAX_PAGE,
    Ask,
    Params,
    client_of,
    epoch,
    flag,
    invalid,
    new_client_id,
    not_found,
    optional,
    page_in,
    page_out,
    pool_of,
    required,
    whole,
)
from app.cloud.identity.amazon_pools import _settings_of, pool_for
from app.cloud.identity.tables_amazon import CognitoClient, CognitoPool

CLIENT_SETTINGS = frozenset(
    {
        "ClientName",
        "RefreshTokenValidity",
        "AccessTokenValidity",
        "IdTokenValidity",
        "TokenValidityUnits",
        "ReadAttributes",
        "WriteAttributes",
        "ExplicitAuthFlows",
        "SupportedIdentityProviders",
        "CallbackURLs",
        "LogoutURLs",
        "DefaultRedirectURI",
        "AllowedOAuthFlows",
        "AllowedOAuthScopes",
        "AllowedOAuthFlowsUserPoolClient",
        "AnalyticsConfiguration",
        "PreventUserExistenceErrors",
        "EnableTokenRevocation",
        "EnablePropagateAdditionalUserContextData",
        "AuthSessionValidity",
        "RefreshTokenRotation",
        "PublishSecretsInAWSSecretsManager",
    }
)
# The flows this machine runs. SRP and the custom flows need code or a protocol not built here.
FLOWS = frozenset(
    {
        "ALLOW_USER_PASSWORD_AUTH",
        "ALLOW_ADMIN_USER_PASSWORD_AUTH",
        "ALLOW_REFRESH_TOKEN_AUTH",
        "ADMIN_NO_SRP_AUTH",
        "USER_PASSWORD_AUTH",
    }
)


def _client_out(client: CognitoClient, pool_id: str, secret: str | None) -> dict[str, Any]:
    out: dict[str, Any] = dict(client.config)
    out["ClientType"] = "REGULAR"
    out |= {
        "UserPoolId": pool_id,
        "ClientName": client.name,
        "ClientId": client.id,
        "CreationDate": epoch(client.created_at),
        "LastModifiedDate": epoch(client.updated_at),
    }
    if secret is not None:
        out["ClientSecret"] = secret
    return out


def _client_config(body: Params, allowed: frozenset[str]) -> Params:
    config = _settings_of(body, allowed)
    flows = config.get("ExplicitAuthFlows", [])
    for flow in flows:
        if flow == "ALLOW_USER_SRP_AUTH" or flow == "USER_SRP_AUTH":
            raise refused_by.srp_refusal()
        if flow not in FLOWS:
            raise invalid(f"{flow} is not a sign-in flow this machine runs.")
    providers = config.get("SupportedIdentityProviders", [])
    if providers not in ([], ["COGNITO"]):
        raise refused_by.feature(refused_by.OUTSIDE)
    if config.get("AnalyticsConfiguration"):
        raise refused_by.feature(refused_by.ANALYTICS)
    if config.get("PublishSecretsInAWSSecretsManager"):
        raise refused_by.feature(refused_by.SECRETS_MANAGER)
    rotation = config.get("RefreshTokenRotation") or {}
    if rotation.get("Feature") == "ENABLED":
        raise refused_by.feature(refused_by.ROTATION)
    if config.get("AllowedOAuthFlows") or config.get("AllowedOAuthScopes"):
        raise refused_by.feature(refused_by.HOSTED)
    return config


async def create_user_pool_client(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    body = {k: v for k, v in ask.params.items() if k != "UserPoolId"}
    generate = flag(body, "GenerateSecret")
    given = optional(body, "ClientSecret")
    body.pop("GenerateSecret", None)
    body.pop("ClientSecret", None)
    config = _client_config(body, CLIENT_SETTINGS)
    name = required(config, "ClientName")
    config.pop("ClientName")
    secret = given if given is not None else (secrets.token_urlsafe(32) if generate else None)
    if secret is not None and not 24 <= len(secret) <= 64:
        raise invalid("ClientSecret must be 24 to 64 characters.")
    client = CognitoClient(
        id=new_client_id(),
        pool_id=pool.id,
        name=name,
        config=config,
        secret=_seal(ask, secret),
        created_at=ask.now,
        updated_at=ask.now,
    )
    ask.session.add(client)
    await ask.session.flush()
    return {"UserPoolClient": _client_out(client, pool.id, secret)}


def _seal(ask: Ask, secret: str | None) -> bytes | None:
    if secret is None:
        return None
    return box(server_secret(ask.call.settings)).encrypt(secret.encode())


def _open(ask: Ask, sealed: bytes | None) -> str | None:
    if sealed is None:
        return None
    return box(server_secret(ask.call.settings)).decrypt(sealed).decode()


async def describe_user_pool_client(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    client = await client_of(ask.session, pool.id, required(ask.params, "ClientId"))
    return {"UserPoolClient": _client_out(client, pool.id, _open(ask, client.secret))}


async def update_user_pool_client(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    client = await client_of(ask.session, pool.id, required(ask.params, "ClientId"))
    body = {k: v for k, v in ask.params.items() if k not in ("UserPoolId", "ClientId")}
    changes = _client_config(body, CLIENT_SETTINGS)
    if "ClientName" in changes:
        client.name = required(changes, "ClientName")
        changes.pop("ClientName")
    client.config = client.config | changes
    client.updated_at = ask.now
    return {"UserPoolClient": _client_out(client, pool.id, _open(ask, client.secret))}


async def delete_user_pool_client(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    client = await client_of(ask.session, pool.id, required(ask.params, "ClientId"))
    await ask.session.delete(client)
    return {}


async def list_user_pool_clients(ask: Ask) -> dict[str, Any]:
    pool = await pool_for(ask, required(ask.params, "UserPoolId"))
    limit = whole(ask.params, "MaxResults", 1, MAX_PAGE)
    if limit is None:
        raise invalid("MaxResults is required.")
    kind = optional(ask.params, "ClientType")
    if kind not in (None, "REGULAR", "DCR"):
        raise invalid("ClientType must be REGULAR or DCR.")
    offset = page_in(ask.call, ask.params.get("NextToken"), f"clients:{pool.id}")
    if kind == "DCR":
        return {"UserPoolClients": []}
    rows = await ask.session.scalars(
        select(CognitoClient)
        .where(CognitoClient.pool_id == pool.id)
        .order_by(CognitoClient.id)
        .offset(offset)
        .limit(limit + 1)
    )
    found = list(rows)
    out: dict[str, Any] = {
        "UserPoolClients": [
            {"UserPoolId": pool.id, "ClientName": c.name, "ClientId": c.id} for c in found[:limit]
        ]
    }
    if len(found) > limit:
        out["NextToken"] = page_out(ask.call, f"clients:{pool.id}", offset + limit)
    return out


async def client_and_pool(
    session: AsyncSession, client_id: str
) -> tuple[CognitoClient, CognitoPool]:
    """An app client and its pool, for the calls that name only the client."""
    client = await session.get(CognitoClient, client_id)
    if client is None:
        raise not_found(f"User pool client {client_id}")
    return client, await pool_of(session, client.pool_id)


def secret_of(call: Call, client: CognitoClient) -> str | None:
    if client.secret is None:
        return None
    return box(server_secret(call.settings)).decrypt(client.secret).decode()


def secret_hash_ok(call: Call, client: CognitoClient, username: str, given: str | None) -> None:
    """A client with a secret needs SECRET_HASH: base64 of HMAC-SHA256 over the username and
    the client id, keyed with the secret."""
    secret = secret_of(call, client)
    if secret is None:
        return
    expected = hmac.new(secret.encode(), f"{username}{client.id}".encode(), hashlib.sha256).digest()
    # Bytes, not text: compare_digest refuses text with a character outside ASCII.
    sent = given.encode() if given is not None else b""
    if given is None or not hmac.compare_digest(base64.b64encode(expected), sent):
        raise Refused(
            "NotAuthorizedException", f"Unable to verify secret hash for client {client.id}."
        )
