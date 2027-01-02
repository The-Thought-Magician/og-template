"""Starts and stops the containers of the Cloud Run calls through the shared container driver.

Each container gets the driver's limits, its own network and a port on 127.0.0.1 only. A start that
fails undoes the folders it made, so nothing is left behind. The driver's own errors are turned
into refusals with their sentence, so the client reads one plain line.
"""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass

from app.cloud.call import Refused
from app.cloud.compute.google_containers_names import container_name, volume_name
from app.cloud.compute.google_containers_spec import Container
from app.cloud.compute.settings_google_containers import GoogleContainersSettings
from app.cloud.containers import (
    ContainerDriver,
    ContainerError,
    ContainerRefused,
    ContainerSettings,
    ContainerSpec,
)

OFF = (
    "Containers are off on this machine: set GOOGLE_CONTAINERS_ENABLED=true and "
    "CLOUD_RUN_CONTAINERS=true."
)
NOT_ALLOWED = (
    "This machine may not pull that image: add a prefix of it to GOOGLE_CONTAINERS_IMAGES first."
)
NO_PORT = "No port is free on 127.0.0.1 for another revision: stop or delete an old one first."


@dataclass(frozen=True)
class Running:
    """What a start made, kept in the revision's row so the revision can be stopped later."""

    container_id: str
    # Short names of the folders this revision made, as the driver knows them.
    volumes: tuple[str, ...]
    # The host port on 127.0.0.1, or None for a worker pool.
    port: int | None


@asynccontextmanager
async def open_driver(containers: ContainerSettings) -> AsyncIterator[ContainerDriver]:
    """A driver for one call, closed when the call ends."""
    driver = ContainerDriver(containers)
    try:
        yield driver
    finally:
        await driver.aclose()


@contextmanager
def driver_errors() -> Iterator[None]:
    """The driver's refusals and failures, in the cloud's own shape, with the driver's sentence."""
    try:
        yield
    except ContainerRefused as error:
        raise Refused("FAILED_PRECONDITION", error.message, 400) from None
    except ContainerError as error:
        raise Refused("UNAVAILABLE", error.message, 503) from None


def check_enabled(settings: GoogleContainersSettings, containers: ContainerSettings) -> None:
    """Both switches must be on before anything starts. A call that needs a container is refused
    otherwise."""
    if not (settings.google_containers_enabled and containers.cloud_run_containers):
        raise Refused("FAILED_PRECONDITION", OFF, 400)


def check_image(settings: GoogleContainersSettings, image: str) -> None:
    """Only images under an allowed prefix are pulled. With no prefix set, none is."""
    if not any(image.startswith(prefix) for prefix in settings.google_containers_images):
        raise Refused("FAILED_PRECONDITION", NOT_ALLOWED, 400)


def free_port(used: set[int], containers: ContainerSettings) -> int:
    """The lowest port in the driver's range that no running revision holds."""
    for port in range(containers.container_port_min, containers.container_port_max + 1):
        if port not in used:
            return port
    raise Refused("RESOURCE_EXHAUSTED", NO_PORT, 429)


async def start(
    driver: ContainerDriver,
    settings: GoogleContainersSettings,
    containers: ContainerSettings,
    *,
    kind: str,
    project: str,
    location: str,
    resource_id: str,
    number: int,
    container: Container,
    volumes: dict[str, int],
    used_ports: set[int],
) -> Running:
    """Pulls the image, makes the folders, and runs the container. A failure undoes all of it."""
    check_image(settings, container.image)
    short = container_name(project, location, kind, resource_id, number)
    port = free_port(used_ports, containers) if container.port is not None else None
    made: list[str] = []
    try:
        with driver_errors():
            await driver.image_pull(container.image)
            mounts: dict[str, str] = {}
            for index, (client_name, size) in enumerate(volumes.items()):
                full = volume_name(short, index)
                await driver.volume_create(full, size)
                made.append(full)
                mounts[full] = container.mounts[client_name]
            spec = ContainerSpec(
                name=short,
                image=container.image,
                memory_mb=container.memory_mb,
                cpus=container.cpus,
                pids=settings.google_containers_pids,
                disk_mb=settings.google_containers_disk_mb,
                env=container.env,
                ports={container.port: port}
                if container.port is not None and port is not None
                else {},
                mounts=mounts,
            )
            started = await driver.run(spec)
    except BaseException:
        for full in made:
            with suppress(ContainerError):
                await driver.volume_remove(full)
        raise
    return Running(container_id=started.id, volumes=tuple(made), port=port)


# The answer to a delete comes after the stop, and the official client gives a delete 10 seconds.
# A container that ignores SIGTERM, as a shell started without a terminal does, holds the answer for
# the whole grace period, so it is short here.
STOP_GRACE_S = 3


async def stop(driver: ContainerDriver, container_id: str, volumes: list[str]) -> None:
    """Stops and removes a revision's container, then its folders. A revision with none running only
    loses its folders."""
    with driver_errors():
        if container_id:
            await driver.stop(container_id, grace_s=STOP_GRACE_S)
            await driver.remove(container_id)
        for full in volumes:
            await driver.volume_remove(full)
