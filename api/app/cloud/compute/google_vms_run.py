"""The container driver's part of a Compute Engine instance: making, starting, stopping and removing
its box, and
reading whether it runs. A driver refusal becomes the cloud's refusal with one plain sentence; the
driver's own
checks decide what a box may be.
"""

from app.cloud.call import Refused
from app.cloud.compute.amazon_containers_common import current_driver
from app.cloud.containers import ContainerError, ContainerSpec
from app.cloud.containers.driver import NO_VOLUME, NOT_FOUND
from app.cloud.topics import google_values as v

NO_BOX = "Machines are off on this machine: set CLOUD_RUN_CONTAINERS=true to start one."
RUNNING = "RUNNING"
STOPPED = "STOPPED"
ABSENT = "ABSENT"


def require_box() -> None:
    """Every call that makes, starts or stops a box needs the driver's switch on."""
    if not current_driver().settings.cloud_run_containers:
        raise v.precondition(NO_BOX)


async def make(spec: ContainerSpec, volumes: dict[str, int]) -> None:
    """Makes the extra disks' volumes, then makes and starts the box. A volume that exists keeps its
    data.

    A driver failure is a refusal, so the row is not kept. The volumes stay: they hold no data yet,
    and a delete removes them.
    """
    try:
        for short, size_mb in volumes.items():
            await current_driver().volume_create(short, size_mb)
        await current_driver().run(spec)
    except ContainerError as error:
        raise v.precondition(error.message) from None


async def remove_volume(short: str) -> None:
    """Removes one extra disk's volume. A volume that was never made has nothing to remove."""
    try:
        await current_driver().volume_remove(short)
    except ContainerError as error:
        if error.message != NO_VOLUME:
            raise Refused("FAILED_PRECONDITION", error.message, 400) from None


def _full(ref: str) -> str:
    """The box's name as the driver makes it: the prefix of this server, then the short name the row
    keeps."""
    return current_driver().settings.container_name_prefix + ref


async def start(ref: str) -> None:
    try:
        await current_driver().start(_full(ref))
    except ContainerError as error:
        raise v.precondition(error.message) from None


async def stop(ref: str, grace_s: int) -> None:
    try:
        await current_driver().stop(_full(ref), grace_s)
    except ContainerError as error:
        raise v.precondition(error.message) from None


async def remove(ref: str) -> None:
    """Removes the box if it exists. A box that was never made has nothing to remove."""
    try:
        await current_driver().remove(_full(ref))
    except ContainerError as error:
        if error.message != NOT_FOUND:
            raise Refused("FAILED_PRECONDITION", error.message, 400) from None


async def state(ref: str) -> str | None:
    """RUNNING, STOPPED or ABSENT, read now. None when the driver is switched off, so nothing is
    read."""
    box = current_driver()
    if not box.settings.cloud_run_containers:
        return None
    try:
        info = await box.inspect(_full(ref))
    except ContainerError as error:
        if error.message == NOT_FOUND:
            return ABSENT
        raise v.precondition(error.message) from None
    return RUNNING if info["running"] else STOPPED


async def logs(ref: str, tail: int) -> str:
    """The box's output, which is what the serial port of a machine shows here."""
    try:
        return await current_driver().logs(_full(ref), tail)
    except ContainerError as error:
        if error.message == NOT_FOUND:
            return ""
        raise v.precondition(error.message) from None
