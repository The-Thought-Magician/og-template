"""Settings written as `secret://name`, so keys need not lie in .env.

SECRETS_PROVIDER names the platform in app/platforms/secrets/. Each name is read once per
process, so a changed secret is picked up at the next start.
"""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import cache

import httpx

from app.platforms import PlatformError, PlatformSettings, connect
from app.platforms.secrets import Secrets

PREFIX = "secret://"
_local = threading.local()


class SecretError(Exception):
    """Why a setting could not be read. Never holds a key or a value."""


class Settings(PlatformSettings):
    secrets_provider: str | None = None


async def _read(name: str) -> str:
    provider = Settings.read().secrets_provider
    if not provider:
        raise ValueError("Set SECRETS_PROVIDER to a file name in app/platforms/secrets/.")
    async with httpx.AsyncClient(timeout=10) as http:
        return await connect("secrets", provider, http, Secrets).read(name)


def _in_thread(name: str) -> str:
    # The thread ends with this read, so the mark is never cleared.
    _local.reading = True
    return asyncio.run(_read(name))


@cache
def value(name: str) -> str:
    """One secret's value. Settings are read without await, also while an event loop runs, so the
    request is made in a thread of its own."""
    if getattr(_local, "reading", False):
        raise ValueError(f"A secrets platform's own setting cannot itself be {PREFIX}.")
    with ThreadPoolExecutor(max_workers=1) as thread:
        return thread.submit(_in_thread, name).result()


def resolve(setting: str, name: str) -> str:
    try:
        return value(name)
    except PlatformError as error:
        status = f" HTTP {error.http_status}" if error.http_status else ""
        code = f" {error.code}" if error.code else ""
        reason = f"{error.platform}{status}{code}"
    except (ValueError, SecretError) as error:
        reason = str(error)
    raise SecretError(f"{setting} could not be read from the secrets platform: {reason}")
