"""What the owner's commands share: the chosen platform, --yes, and errors safe to print."""

import asyncio
import sys
from collections.abc import Awaitable, Callable

import httpx

from app.platforms import PlatformError, connect, hide_addresses
from app.secrets import SecretError


class Refused(Exception):
    """Why nothing was done. The text is safe to show."""


def platform[S](feature: str, chosen: str | None, http: httpx.AsyncClient, kind: type[S]) -> S:
    if not chosen:
        name = f"{feature.upper()}_PROVIDER"
        raise Refused(f"Set {name} to a file name in app/platforms/{feature}/.")
    return connect(feature, chosen, http, kind)


def approved(yes: bool) -> bool:
    if not yes:
        print("Nothing was changed. Add --yes to apply.")
    return yes


async def guard(work: Awaitable[None]) -> int:
    """The exit code of a command."""
    try:
        await work
    except (Refused, SecretError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    except PlatformError as error:
        status = f": HTTP {error.http_status}" if error.http_status else ""
        code = f" {error.code}" if error.code else ""
        print(f"{error.platform} failed{status}{code}", file=sys.stderr)
        return 1
    return 0


def start(run: Callable[[list[str], httpx.AsyncClient], Awaitable[int]]) -> None:
    async def with_client() -> int:
        async with httpx.AsyncClient(timeout=30) as http:
            return await run(sys.argv[1:], http)

    hide_addresses()
    sys.exit(asyncio.run(with_client()))
