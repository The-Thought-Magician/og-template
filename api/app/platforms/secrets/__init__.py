"""Reading secrets. A platform file has PLATFORM and `connect(http) -> Secrets`.

Writing secrets is not part of this: they are put there with the platform's own tools.
"""

from typing import Protocol


class Secrets(Protocol):
    async def read(self, name: str) -> str:
        """The value of one secret. Raises PlatformError."""
        ...

    async def names(self) -> list[str]:
        """The names that can be read. Raises PlatformError."""
        ...
