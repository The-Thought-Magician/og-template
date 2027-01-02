"""Making the keys of Table Storage and of Cosmos DB for NoSQL.

A Table key is the storage account's own key, the one the queue service uses, so the same account
key signs both. Turning tables on writes a `tables` setting on that key, whose text is the table
name prefix ("" is every name). A Cosmos key is a master key of its own, kept under the name
`cosmos-<name>`, with a `databases` setting for the database prefix. Both keys are encrypted with
CLOUD_SECRET, and the text of a new key is returned once, to be copied.

The command-line options that call these are `--tables PREFIX` and `--cosmos PREFIX`,
as `app/cloud/commands.py` defines them.
"""

import base64
import re
import secrets

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import box, server_secret
from app.cloud.data import azure_auth, azure_cosmos_auth
from app.config import Settings
from app.models import CloudKey

COSMOS_NAME = re.compile(r"[a-z0-9][a-z0-9-]{2,42}[a-z0-9]")
KEY_BYTES = 64


async def _add(session: AsyncSession, key: CloudKey) -> None:
    """Adds a new key. Two requests may make the same key at once; the second is refused in a
    sentence."""
    try:
        async with session.begin_nested():
            session.add(key)
            await session.flush()
    except IntegrityError:
        raise ValueError(
            "A key with that name was just made by another request. Try again."
        ) from None


async def make_tables(
    session: AsyncSession, settings: Settings, account: str, prefix: str | None
) -> str | None:
    """Switches tables on for an account. Returns the key text only when the key is new."""
    key = await session.get(CloudKey, account)
    if key is None:
        raw = secrets.token_bytes(KEY_BYTES)
        await _add(
            session,
            CloudKey(
                id=account,
                cloud=azure_auth.KIND,
                secret=box(server_secret(settings)).encrypt(raw),
                queue_prefix=None,
                settings={"tables": prefix or ""},
            ),
        )
        return base64.b64encode(raw).decode()
    if key.cloud != azure_auth.KIND:
        raise ValueError("That account name belongs to another kind of key.")
    key.settings = {**(key.settings or {}), "tables": prefix or ""}
    return None


async def make_cosmos(
    session: AsyncSession, settings: Settings, name: str, prefix: str | None
) -> str:
    """Makes a Cosmos master key and returns its text, base64, to be copied once."""
    if not COSMOS_NAME.fullmatch(name):
        raise ValueError("A Cosmos account name is 4 to 44 letters, digits or dashes.")
    # A second make with the same name would break the key's unique id; say so in a sentence.
    if await session.get(CloudKey, f"cosmos-{name}") is not None:
        raise ValueError("A Cosmos key with that account name already exists.")
    raw = secrets.token_bytes(KEY_BYTES)
    await _add(
        session,
        CloudKey(
            id=f"cosmos-{name}",
            cloud=azure_cosmos_auth.KIND,
            secret=box(server_secret(settings)).encrypt(raw),
            settings={"databases": prefix or ""},
        ),
    )
    return base64.b64encode(raw).decode()
