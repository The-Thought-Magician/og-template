"""Putting a commit or an image live. A platform file has `connect(http) -> Deployer`.

A platform that can go back to an earlier deploy also has `rollback`, which makes it a
`Rollbacker`. A platform that can say what a deploy would do also has `plan`.
"""

from dataclasses import dataclass
from typing import ClassVar, Literal, Protocol, runtime_checkable

from app.platforms import State


@dataclass(frozen=True)
class Deployment:
    # What the platform needs to find this deploy again.
    id: str
    state: State


class Deployer(Protocol):
    # What `start` is given: a commit, or the name of a built image.
    takes: ClassVar[Literal["commit", "image"]]

    async def start(self, ref: str) -> Deployment: ...

    async def state(self, id: str) -> Deployment: ...


@runtime_checkable
class Rollbacker(Protocol):
    async def rollback(self, id: str) -> Deployment:
        """Make the deploy `id` the live one again."""
        ...


@runtime_checkable
class Planner(Protocol):
    async def plan(self, ref: str) -> list[str]:
        """Lines that say what `start` would do. Raises Refused when it would not."""
        ...


@runtime_checkable
class OneWay(Protocol):
    """Refuses a change to the data that cannot be undone, unless `one_way` is set."""

    one_way: bool
