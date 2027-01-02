"""The container driver's part of an OCI Compute instance: making, starting, stopping, removing its
box, and reading
whether it runs. A driver refusal becomes Oracle's refusal with one plain sentence; the driver's own
checks decide
what a box may be.
"""

from app.cloud.call import Refused
from app.cloud.compute.amazon_containers_common import current_driver
from app.cloud.containers import ContainerError, ContainerSpec
from app.cloud.containers.driver import NOT_FOUND

NO_BOX = "Instances are off on this machine: set CLOUD_RUN_CONTAINERS=true to start one."
RUNNING = "RUNNING"
STOPPED = "STOPPED"
ABSENT = "ABSENT"


def require_box() -> None:
    """Every call that makes, starts or stops a box needs the driver's switch on."""
    if not current_driver().settings.cloud_run_containers:
        raise Refused("InvalidParameter", NO_BOX, 400)


def _full(ref: str) -> str:
    """The box's name as the driver makes it: the prefix of this server, then the short name the row
    keeps."""
    return current_driver().settings.container_name_prefix + ref


def _refuse(error: ContainerError) -> Refused:
    return Refused("IncorrectState", error.message, 409)


async def make(spec: ContainerSpec) -> None:
    try:
        await current_driver().run(spec)
    except ContainerError as error:
        raise _refuse(error) from None


async def start(ref: str) -> None:
    try:
        await current_driver().start(_full(ref))
    except ContainerError as error:
        raise _refuse(error) from None


async def stop(ref: str, grace_s: int) -> None:
    try:
        await current_driver().stop(_full(ref), grace_s)
    except ContainerError as error:
        raise _refuse(error) from None


async def remove(ref: str) -> None:
    """Removes the box if it exists. A box that was never made has nothing to remove."""
    try:
        await current_driver().remove(_full(ref))
    except ContainerError as error:
        if error.message != NOT_FOUND:
            raise _refuse(error) from None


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
        raise _refuse(error) from None
    return RUNNING if info["running"] else STOPPED
