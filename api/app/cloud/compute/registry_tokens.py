"""Tokens of the registry data plane: who may pull and push which repositories.

A client gets a token from a cloud's own call (Amazon's GetAuthorizationToken, for one) and sends it
as the password of
HTTP Basic, or as a Bearer token. Only the sha256 of the token is stored, and it expires. A key's
prefix limits the names.
A Google access token, as `gcloud` gives to `docker login`, is checked by the Google sign-in instead
of this table.
"""

import base64
import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.compute.registry_errors import Fault
from app.cloud.compute.tables_registry import RegistryToken

PULL, PUSH = "pull", "push"
ACTIONS = frozenset({PULL, PUSH})


@dataclass(frozen=True)
class Grant:
    """What one caller may do: the key it came from, its cloud, its name prefix, and its actions."""

    key_id: str
    cloud: str
    prefix: str
    actions: frozenset[str]


def allows(grant: Grant, name: str, action: str) -> bool:
    """A name is allowed when it starts with the key's prefix and the action is one the token
    has."""
    return bool(grant.prefix) and name.startswith(grant.prefix) and action in grant.actions


def need(grant: Grant, name: str, action: str) -> None:
    """Raises the denial for a name the caller may not use, in the same words for every name it may
    not use."""
    if not allows(grant, name, action):
        raise Fault("denied", "This key may not use that repository.", 403)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def issue(
    session: AsyncSession,
    *,
    key_id: str,
    cloud: str,
    prefix: str | None,
    now: datetime,
    hours: int,
    actions: frozenset[str] = ACTIONS,
) -> tuple[str, datetime]:
    """Makes a token and returns it once, with its expiry. A key with no prefix gets no token."""
    if not prefix:
        raise Fault(
            "denied", "This key has no repository prefix, so it cannot log in to a registry.", 403
        )
    expires = now + timedelta(hours=hours)
    await session.execute(delete(RegistryToken).where(RegistryToken.expires_at < now))
    token = secrets.token_urlsafe(32)
    session.add(
        RegistryToken(
            token_hash=_hash(token),
            key_id=key_id,
            cloud=cloud,
            prefix=prefix,
            actions=",".join(sorted(actions)),
            expires_at=expires,
        )
    )
    await session.flush()
    return token, expires


def password_of(headers: Mapping[str, str]) -> str | None:
    """The token of the request: the password of Basic, or the Bearer token."""
    scheme, _, value = headers.get("authorization", "").partition(" ")
    value = value.strip()
    if scheme.lower() == "bearer" and value:
        return value
    if scheme.lower() == "basic" and value:
        try:
            decoded = base64.b64decode(value, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
        _, _, password = decoded.partition(":")
        return password or None
    return None


async def find(session: AsyncSession, headers: Mapping[str, str], now: datetime) -> Grant | None:
    """The grant of the request's token, or None when there is no token or it is not one of ours or
    has expired."""
    token = password_of(headers)
    if token is None:
        return None
    row = await session.scalar(
        select(RegistryToken).where(RegistryToken.token_hash == _hash(token))
    )
    if row is None or row.expires_at <= now:
        return None
    return Grant(row.key_id, row.cloud, row.prefix, frozenset(row.actions.split(",")))
