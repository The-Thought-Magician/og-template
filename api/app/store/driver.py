"""What the store asks of the shared container driver in app/cloud/containers/.

The store uses the driver's own spec, types and calls, so the real driver is passed in as it is.
Names follow the driver's rule: a call that makes something takes the short name, and a call that
acts on an existing container takes its full Docker name, which is the short name with the
driver's prefix (see plan.ref).
"""

from typing import Any, Protocol

from app.cloud.containers.driver import NO_VOLUME, NOT_FOUND, Started
from app.cloud.containers.errors import ContainerError
from app.cloud.containers.spec import ContainerSpec
from app.store.refusal import Refused

OFF = "Containers are off on this machine. Set CLOUD_RUN_CONTAINERS=true where Docker runs."


class Driver(Protocol):
    async def run(self, spec: ContainerSpec) -> Started: ...

    async def stop(self, ref: str, grace_s: int = 10) -> None: ...

    async def start(self, ref: str) -> None: ...

    async def remove(self, ref: str) -> None: ...

    async def inspect(self, ref: str) -> dict[str, Any]: ...

    async def image_pull(self, ref: str) -> None: ...

    async def volume_create(self, name: str, size_mb: int) -> None: ...

    async def volume_remove(self, name: str) -> None: ...

    async def network_create(self, name: str) -> None: ...

    async def network_remove(self, name: str) -> None: ...

    async def write_file(self, volume: str, path: str, content: str) -> None: ...


class OffDriver:
    """Used while containers are off. Every call is refused with the same plain sentence."""

    async def run(self, spec: ContainerSpec) -> Started:
        raise Refused(OFF, status=503)

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        raise Refused(OFF, status=503)

    async def start(self, ref: str) -> None:
        raise Refused(OFF, status=503)

    async def remove(self, ref: str) -> None:
        raise Refused(OFF, status=503)

    async def inspect(self, ref: str) -> dict[str, Any]:
        raise Refused(OFF, status=503)

    async def image_pull(self, ref: str) -> None:
        raise Refused(OFF, status=503)

    async def volume_create(self, name: str, size_mb: int) -> None:
        raise Refused(OFF, status=503)

    async def volume_remove(self, name: str) -> None:
        raise Refused(OFF, status=503)

    async def network_create(self, name: str) -> None:
        raise Refused(OFF, status=503)

    async def network_remove(self, name: str) -> None:
        raise Refused(OFF, status=503)

    async def write_file(self, volume: str, path: str, content: str) -> None:
        raise Refused(OFF, status=503)


async def remove_if_there(driver: Driver, ref: str) -> None:
    """Removes a container that may already be gone. The driver refuses a missing one, and that is
    not a failure here."""
    try:
        await driver.remove(ref)
    except ContainerError as error:
        if str(error) != NOT_FOUND:
            raise


async def volume_remove_if_there(driver: Driver, name: str) -> None:
    """Removes a volume that may already be gone. A volume that is not there is not a failure
    here."""
    try:
        await driver.volume_remove(name)
    except ContainerError as error:
        if str(error) != NO_VOLUME:
            raise
