"""Sign-in: the $cbs link, where a client puts a token for one entity, and the token checks.

A token is a SAS token made from a key's name and secret for one audience, or one of our Entra
tokens for the Service Bus audience. Either one grants the entities its audience names that the
key's name prefix allows, until the token ends. Nothing else opens an entity.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, quote_plus

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud import tokens
from app.cloud.auth import box, server_secret
from app.cloud.bus.codec import Message
from app.cloud.bus.nodes import Timed
from app.cloud.bus.replies import reply_to
from app.config import Settings
from app.models import CloudKey

CBS_ADDRESS = "$cbs"
SAS_TYPE = "servicebus.windows.net:sastoken"
JWT_TYPE = "jwt"
SAS_PREFIX = "SharedAccessSignature "
SERVICE_BUS_AUDIENCE = "https://servicebus.azure.net"
# Service Bus keys are stored as Azure keys: the key's name is the row's id.
KEY_CLOUD = "azure"
TOKEN_CLOUD = "azure"


class TokenRefused(Exception):
    """A token that is refused. The status and the words go back to the client."""

    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status = status
        self.text = text


@dataclass(eq=False)
class Grant:
    """What one accepted token allows: the entity it was put for, the name prefix of its key,
    and when it ends. An empty entity means the whole namespace."""

    entity: str
    prefix: str | None
    expires: datetime


@dataclass(eq=False)
class Identity:
    """The sign-in of one connection. $cbs adds its grants, and each attach is checked here."""

    grants: list[Grant] = field(default_factory=list)

    def grant_for(self, address: str, now: datetime) -> Grant | None:
        for grant in self.grants:
            if grant.expires <= now or not _covers(grant.entity, address):
                continue
            if grant.prefix is not None and address.startswith(grant.prefix):
                return grant
        return None

    def add(self, grant: Grant, now: datetime) -> None:
        # A new token for an entity replaces the old one, and ended tokens are dropped.
        kept = [g for g in self.grants if g.expires > now and g.entity != grant.entity]
        self.grants = [*kept, grant]


def _covers(entity: str, address: str) -> bool:
    """Whether a token for `entity` covers the address: the entity itself, or a child of it."""
    return not entity or address == entity or address.startswith(entity + "/")


def anonymous() -> Identity:
    """The sign-in of a connection that has no token yet. It can only put a token."""
    return Identity()


def entity_of(audience: str) -> str:
    """The entity path of an audience such as sb://namespace/queue. Empty for the namespace."""
    scheme, separator, rest = audience.partition("://")
    if scheme != "sb" or not separator:
        raise TokenRefused(400, "The audience is not a Service Bus address.")
    return rest.partition("/")[2]


async def put_token(
    session: AsyncSession,
    settings: Settings,
    identity: Identity,
    token: str,
    audience: str,
    token_type: str,
    now: datetime,
) -> Grant:
    """Checks a token and, when it is good, adds its grant to the connection's identity."""
    # The official SDK sends a connection string's SAS token with the type "jwt" (its pyamqp path
    # drops the SAS type), so a SAS token is checked as one whatever type it came with.
    if token_type == SAS_TYPE or token.startswith(SAS_PREFIX):
        grant = await _sas_grant(session, settings, token, audience, now)
    elif token_type == JWT_TYPE:
        grant = await _entra_grant(session, settings, token, audience, now)
    else:
        raise TokenRefused(400, "The token type is not known.")
    identity.add(grant, now)
    return grant


async def plain_identity(
    session: AsyncSession, settings: Settings, response: bytes | None, now: datetime
) -> Identity:
    """PLAIN sign-in: the user is a key's name and the password is a SAS token for the namespace
    or for one entity. The token's own audience is what the sign-in covers. Nothing is stored."""
    parts = (response or b"").split(b"\0")
    if len(parts) != 3 or parts[0]:
        raise TokenRefused(401, "The PLAIN response is not a user and a password.")
    try:
        user, password = parts[1].decode(), parts[2].decode()
    except UnicodeDecodeError:
        raise TokenRefused(401, "The PLAIN response is not text.") from None
    fields = _sas_fields(password)
    if fields.get("skn") != user:
        raise TokenRefused(401, "The user is not the key of the password.")
    grant = await _sas_grant(session, settings, password, fields.get("sr", ""), now)
    identity = Identity()
    identity.add(grant, now)
    return identity


def _sas_fields(token: str) -> dict[str, str]:
    if not token.startswith(SAS_PREFIX):
        raise TokenRefused(401, "The token is not a SAS token.")
    parsed = parse_qs(token[len(SAS_PREFIX) :], keep_blank_values=True)
    return {name: values[0] for name, values in parsed.items()}


async def _sas_grant(
    session: AsyncSession, settings: Settings, token: str, audience: str, now: datetime
) -> Grant:
    fields = _sas_fields(token)
    if fields.get("sr") != audience:
        raise TokenRefused(401, "The token is for another audience.")
    expires = _unix_time(fields.get("se", ""))
    if expires <= now:
        raise TokenRefused(401, "The token has expired.")
    key = await session.get(CloudKey, fields.get("skn", ""))
    if key is None or key.cloud != KEY_CLOUD or key.secret is None:
        raise TokenRefused(401, "The key is not known.")
    _verify_sas(box(server_secret(settings)).decrypt(key.secret), fields)
    return Grant(entity_of(audience), key.queue_prefix, expires)


def _verify_sas(key_text: bytes, fields: dict[str, str]) -> None:
    """Checks the signature the way Azure's clients make it: HMAC-SHA256 over the quoted audience
    and the expiry, keyed with the UTF-8 bytes of the key text as it is held, not decoded."""
    text = quote_plus(fields["sr"]) + "\n" + fields["se"]
    digest = hmac.new(key_text, text.encode(), hashlib.sha256).digest()
    expected = base64.b64encode(digest).decode()
    if not hmac.compare_digest(expected.encode(), fields.get("sig", "").encode()):
        raise TokenRefused(401, "The signature is not right.")


def _unix_time(text: str) -> datetime:
    try:
        return datetime.fromtimestamp(int(text), UTC)
    except (ValueError, OverflowError, OSError):
        raise TokenRefused(401, "The token expiry is not a time.") from None


async def _entra_grant(
    session: AsyncSession, settings: Settings, token: str, audience: str, now: datetime
) -> Grant:
    try:
        claims: dict[str, Any] = tokens.check(server_secret(settings), token, TOKEN_CLOUD, now)
    except tokens.TokenError as error:
        raise TokenRefused(401, str(error)) from None
    if claims.get("aud") != SERVICE_BUS_AUDIENCE:
        raise TokenRefused(401, "The token is for another resource.")
    key_id = claims.get("key")
    key = await session.get(CloudKey, key_id) if isinstance(key_id, str) else None
    if key is None or key.cloud != KEY_CLOUD:
        raise TokenRefused(401, "The key this token was given to is gone.")
    expires = datetime.fromtimestamp(int(claims["exp"]), UTC)
    return Grant(entity_of(audience), key.queue_prefix, expires)


class CbsNode(Timed):
    """The $cbs link: answers put-token requests and nothing else."""

    requests = True

    def __init__(
        self,
        identity: Identity,
        sessions: async_sessionmaker[AsyncSession],
        settings: Settings,
    ) -> None:
        super().__init__()
        self._identity = identity
        self._sessions = sessions
        self._settings = settings

    async def request(self, message: Message) -> Message:
        app = message.application
        if app.get("operation") != "put-token":
            return reply_to(message, 400, "The operation is not known.")
        token = message.value
        if not isinstance(token, str):
            return reply_to(message, 400, "The token is not text.")
        try:
            async with self._sessions.begin() as session:
                await put_token(
                    session,
                    self._settings,
                    self._identity,
                    token,
                    str(app.get("name", "")),
                    str(app.get("type", "")),
                    datetime.now(UTC),
                )
        except TokenRefused as refused:
            return reply_to(message, refused.status, refused.text)
        return reply_to(message, 202, "Accepted.")


__all__ = [
    "CBS_ADDRESS",
    "CbsNode",
    "Grant",
    "Identity",
    "TokenRefused",
    "anonymous",
    "entity_of",
    "plain_identity",
    "put_token",
]
