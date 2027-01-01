"""Encrypted values, row locks, page tokens and removal for the secrets service.

Every change to a secret locks its row first, so two requests at once cannot both win.
"""

import hashlib
import json
from datetime import datetime
from typing import Any

from cryptography.fernet import InvalidToken
from sqlalchemy import DateTime, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import box
from app.models import CloudSecret, CloudSecretVersion

# Sits between the context and the value. No context contains it.
SEPARATOR = b"\x00"


class PageError(ValueError):
    """A next token that is not one this server gave for this list."""


def seal(server_secret: str, value: bytes, secret_id: int, version_id: int) -> bytes:
    """The value is bound to its secret and version, so a row copied elsewhere does not open."""
    context = f"secret {secret_id} version {version_id}".encode()
    return box(server_secret).encrypt(context + SEPARATOR + value)


def open_value(server_secret: str, sealed: bytes, secret_id: int, version_id: int) -> bytes:
    """Raises ValueError, without the value, if it was sealed for another row or key."""
    context = f"secret {secret_id} version {version_id}".encode()
    try:
        plain = box(server_secret).decrypt(sealed)
    except InvalidToken:
        raise ValueError("This value cannot be opened with this CLOUD_SECRET.") from None
    given, separator, value = plain.partition(SEPARATOR)
    if not separator or given != context:
        raise ValueError("This value belongs to another secret or version.")
    return value


def digest(*parts: object) -> str:
    """Tells one list from another, so a next token from one list is refused by another."""
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def seal_page(server_secret: str, cloud: str, filter_digest: str, position: dict[str, Any]) -> str:
    plain = json.dumps({"c": cloud, "f": filter_digest, "p": position}, sort_keys=True)
    return box(server_secret).encrypt(plain.encode()).decode()


def open_page(server_secret: str, token: str, cloud: str, filter_digest: str) -> dict[str, Any]:
    try:
        data: object = json.loads(box(server_secret).decrypt(token.encode()))
    except (InvalidToken, ValueError):
        raise PageError("The next token is not valid.") from None
    if not isinstance(data, dict) or data.get("c") != cloud or data.get("f") != filter_digest:
        raise PageError("The next token is not for this list.")
    position = data.get("p")
    if not isinstance(position, dict):
        raise PageError("The next token is not valid.")
    return position


async def lock(session: AsyncSession, cloud: str, scope: str, name: str) -> CloudSecret | None:
    """Holds the row until the transaction ends. Every change starts here."""
    return await session.scalar(
        select(CloudSecret)
        .where(CloudSecret.cloud == cloud, CloudSecret.scope == scope, CloudSecret.name == name)
        .with_for_update()
    )


def removed(secret: CloudSecret, now: datetime) -> bool:
    """A secret whose time to go has come is gone, even before the loop removes it."""
    return secret.purge_at is not None and secret.purge_at <= now


async def purge(session: AsyncSession, now: datetime) -> None:
    """Run by the background loop. Removes the secrets whose time to go has come, with their
    versions. Versions are removed with their secret by the database. A version with a delayed
    destroy (settings.scheduled_destroy_time) loses its value when that time has come."""
    await session.execute(delete(CloudSecret).where(CloudSecret.purge_at <= now))
    due = CloudSecretVersion.settings["scheduled_destroy_time"].astext.cast(DateTime(timezone=True))
    await session.execute(
        update(CloudSecretVersion)
        .where(CloudSecretVersion.settings.has_key("scheduled_destroy_time"), due <= now)
        .values(value=None)
    )
