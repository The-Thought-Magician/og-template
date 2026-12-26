"""Checks that watch an address from outside. A platform file has `connect(http) -> Monitor`.

Only the first page a platform gives is listed.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from app.platforms import PlatformError


@dataclass(frozen=True)
class Check:
    id: str
    url: str
    name: str
    # None when the platform's list does not say, or says neither.
    up: bool | None


class Monitor(Protocol):
    async def create(self, url: str, name: str) -> str:
        """Watch the address and return the id of the new check."""
        ...

    async def checks(self) -> list[Check]: ...

    async def remove(self, id: str) -> None: ...


def entries(platform: str, found: object, read: Callable[[Any], Check]) -> list[Check]:
    """Read each entry of a platform's list. Another shape is a PlatformError."""
    try:
        assert isinstance(found, list)
        return [read(entry) for entry in found]
    except (AssertionError, KeyError, TypeError):
        raise PlatformError(platform, code="unexpected_answer") from None
