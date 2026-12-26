"""Starting a CI run and reading where it stands. A platform file has `connect(http) -> Ci`."""

from dataclasses import dataclass
from typing import Protocol

from app.platforms import State


@dataclass(frozen=True)
class Run:
    # What the platform needs to find this run again.
    id: str
    state: State


class Ci(Protocol):
    async def start(self, branch: str) -> Run: ...

    async def state(self, id: str) -> Run: ...
