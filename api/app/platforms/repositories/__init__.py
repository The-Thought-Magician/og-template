"""Reading the latest commit of a branch. A platform file has `connect(http) -> Repository`."""

from typing import Protocol


class Repository(Protocol):
    async def latest_commit(self, branch: str) -> str: ...
