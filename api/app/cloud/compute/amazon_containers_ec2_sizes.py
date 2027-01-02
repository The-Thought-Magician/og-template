"""The sizes and images of this machine's virtual machines.

A virtual machine is one container with the memory and CPU of its size. Its image is a container
image that the owner maps from an AMI id in COMPUTE_VM_IMAGES; an AMI that is not mapped is refused.
"""

from __future__ import annotations

import re
from functools import lru_cache

from app.cloud.call import Refused
from app.cloud.compute.amazon_containers_common import new_hex
from app.cloud.compute.settings_amazon_containers import AmazonContainersSettings

# Memory in MB and vCPUs of each size. Each one is checked against the container limits when it
# starts.
SIZES: dict[str, tuple[int, float]] = {
    "t3.nano": (512, 1.0),
    "t3.micro": (1024, 1.0),
    "t3.small": (2048, 1.0),
    "t3.medium": (4096, 2.0),
}
DEFAULT_SIZE = "t3.micro"
# Instance states and their EC2 codes.
STATES: dict[str, int] = {
    "pending": 0,
    "running": 16,
    "shutting-down": 32,
    "terminated": 48,
    "stopping": 64,
    "stopped": 80,
}
INSTANCE_ID = re.compile(r"i-[0-9a-f]{17}")


def size_of(name: str | None) -> tuple[str, int, float]:
    """(name, memory in MB, vCPUs). A size this machine does not have is refused, without echoing
    the name."""
    chosen = name or DEFAULT_SIZE
    if chosen not in SIZES:
        raise Refused(
            "InvalidParameterValue",
            "This machine has no instance type of that name. Its types are "
            + ", ".join(SIZES)
            + ".",
            400,
        )
    memory, cpus = SIZES[chosen]
    return chosen, memory, cpus


@lru_cache(maxsize=1)
def vm_settings() -> AmazonContainersSettings:
    """The virtual machine settings, read once. Tests clear the cache after they change the
    environment."""
    return AmazonContainersSettings()


def image_of(settings: AmazonContainersSettings, ami: str | None) -> str:
    """The container image of an AMI the owner mapped. An AMI not mapped is refused."""
    if not ami:
        raise Refused("MissingParameter", "ImageId is required.", 400)
    image = settings.vm_images.get(ami)
    if image is None:
        raise Refused(
            "InvalidAMIID.NotFound",
            "This machine has no image for that AMI: map it in COMPUTE_VM_IMAGES first.",
            400,
        )
    return image


def instance_id() -> str:
    return "i-" + new_hex(17)


def reservation_id() -> str:
    return "r-" + new_hex(17)


def is_instance_id(value: str) -> bool:
    return INSTANCE_ID.fullmatch(value) is not None


def state_of(name: str) -> dict[str, object]:
    return {"code": STATES[name], "name": name}
