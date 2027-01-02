"""Glue between the Azure container and machine calls and the shared container driver.

One driver is built per process, on first use, and it does not touch the Docker socket until a call
needs it.
The live state of a container is read from the driver each time it is asked for; it is never stored.
"""

from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any

from app.cloud.call import Refused
from app.cloud.containers import (
    ContainerDriver,
    ContainerError,
    ContainerRefused,
    ContainerSettings,
    ContainerSpec,
    Started,
)
from app.cloud.containers.client import OFF
from app.cloud.containers.driver import NO_VOLUME, NOT_FOUND

ABSENT = "Absent"
RUNNING = "Running"
STOPPED = "Stopped"
UNKNOWN = "Unknown"

_driver: ContainerDriver | None = None


@dataclass(frozen=True)
class Plan:
    """What the driver is asked to run: the spec, and the volumes that the spec mounts, with their
    sizes."""

    spec: ContainerSpec
    volumes: dict[str, int]


def driver() -> ContainerDriver:
    """Built on first use. Building it opens no connection."""
    global _driver
    if _driver is None:
        _driver = ContainerDriver(ContainerSettings())
    return _driver


def use_driver(value: ContainerDriver | None) -> None:
    """For tests: puts a fake driver in place, and None takes it out again."""
    global _driver
    _driver = value


async def driver_call(action: Awaitable[Any]) -> Any:
    """Runs one driver call, and turns its errors into the cloud's refusal. Containers off is a
    refusal too."""
    try:
        return await action
    except ContainerRefused as error:
        raise Refused("InvalidRequestContent", error.message, 400) from None
    except ContainerError as error:
        raise Refused("OperationNotAllowed", error.message, 409) from None


def containers_on() -> bool:
    return driver().settings.cloud_run_containers


async def live_state(name: str) -> str:
    """Running, Stopped or Absent, read now. With containers off nothing is read, and the answer is
    Unknown."""
    if not containers_on():
        return UNKNOWN
    try:
        info = await driver().inspect(name)
    except ContainerError as error:
        if error.message == NOT_FOUND:
            return ABSENT
        raise Refused("OperationNotAllowed", error.message, 409) from None
    return RUNNING if info["running"] else STOPPED


async def start(spec: ContainerSpec, volumes: dict[str, int]) -> Started:
    """Makes the volumes that the spec mounts, then runs the container. A volume is kept when it
    exists."""
    for short, size_mb in volumes.items():
        await driver_call(driver().volume_create(short, size_mb))
    return await driver_call(driver().run(spec))


async def stop(name: str) -> None:
    if await live_state(name) == RUNNING:
        await driver_call(driver().stop(name))


async def remove(name: str, volumes: list[str]) -> None:
    """Removes the container if it is there, then its volumes. A volume that is already gone is not
    an error."""
    if await live_state(name) != ABSENT:
        await driver_call(driver().remove(name))
    for short in volumes:
        try:
            await driver().volume_remove(short)
        except ContainerError as error:
            if error.message != NO_VOLUME:
                raise Refused("OperationNotAllowed", error.message, 409) from None


def require_containers() -> None:
    """Every call that runs a container is refused first when containers are off, with the driver's
    own sentence."""
    if not containers_on():
        raise Refused("OperationNotAllowed", OFF, 409)


def driver_name(name: str) -> str:
    """The name the driver gives a container: our prefix, then the resource's name."""
    return driver().settings.container_name_prefix + name


async def bring_up(plan: Plan) -> str:
    """Runs the planned container when it is absent, starts it when it is stopped, and leaves a
    running one alone.

    Returns the driver name of the container.
    """
    require_containers()
    ref = driver_name(plan.spec.name)
    state = await live_state(ref)
    if state == ABSENT:
        await start(plan.spec, plan.volumes)
    elif state == STOPPED:
        await driver_call(driver().start(ref))
    return ref
