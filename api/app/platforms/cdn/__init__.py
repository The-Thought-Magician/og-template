"""Removing addresses from a cache. A platform file has `connect(http) -> Purger`."""

from collections.abc import Sequence
from typing import Protocol

import httpx


class Purger(Protocol):
    async def purge(self, urls: Sequence[str]) -> None:
        """Each address is a full https address. Raises PlatformError when not accepted."""
        ...


def path_of(url: str) -> str:
    """The path and query, for a CDN that is told one distribution and then paths."""
    return httpx.URL(url).raw_path.decode()
