"""Listing the tags of an image in a registry. A platform file has `connect(http) -> Registry`.

A registry may give its tags in pages. Only the first page is read, up to 100 tags.
"""

from typing import Protocol

from app.platforms import PlatformError


class Registry(Protocol):
    async def tags(self, repository: str) -> list[str]: ...


def names(platform: str, found: object, key: str) -> list[str]:
    """The `key` of each entry of a list, or the entries themselves when `key` is empty."""
    try:
        assert isinstance(found, list)
        values = [entry[key] if key else entry for entry in found]
        assert all(isinstance(value, str) for value in values)
    except (AssertionError, KeyError, TypeError):
        raise PlatformError(platform, code="unexpected_answer") from None
    return values
