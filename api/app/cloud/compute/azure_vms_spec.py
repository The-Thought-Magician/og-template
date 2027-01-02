"""What a virtual machine may be on this machine, checked before anything reaches the driver.

A machine here is one container with the CPU and memory of its VM size, and its disk as the writable
layer.
Up to four empty data disks are volumes of the container driver, one per LUN, and are removed with
the machine.
It has no network card, no login, no attached disk and no public address: each of those is refused
with the
cloud's code and a plain sentence, so nothing is accepted and then ignored.
"""

import json
from dataclasses import dataclass
from typing import Any

from app.cloud.call import Refused
from app.cloud.compute.azure_containers_arm import (
    DOCKER_SAFE,
    LOCATION,
    check,
    drop_read_only,
    only_keys,
    plain_int,
    plain_string,
    tags_of,
)
from app.cloud.compute.azure_containers_run import Plan
from app.cloud.compute.settings_azure_containers import AzureContainersSettings
from app.cloud.containers import ContainerError, ContainerSpec
from app.cloud.containers.settings_containers import ContainerSettings
from app.cloud.containers.spec import MACHINE_COMMAND, check_spec

# Size name -> (vCPUs, memory in MB). Taken from Azure's size list for these names; marked not
# confirmed in the docs.
SIZES: dict[str, tuple[int, int]] = {
    "Standard_B1s": (1, 1024),
    "Standard_B1ms": (1, 2048),
    "Standard_B2s": (2, 4096),
    "Standard_B2ms": (2, 8192),
    "Standard_F2s_v2": (2, 4096),
    "Standard_F4s_v2": (4, 8192),
    "Standard_D2s_v3": (2, 8192),
    "Standard_D4s_v3": (4, 16384),
    "Standard_D2s_v5": (2, 8192),
    "Standard_D4s_v5": (4, 16384),
}
READ_ONLY = frozenset({"id", "name", "type", "systemData"})
TOP_KEYS = frozenset({"location", "tags", "properties"})
PROPERTY_READ_ONLY = frozenset(
    {"provisioningState", "instanceView", "vmId", "timeCreated", "resources"}
)
PROPERTY_KEYS = frozenset(
    {"hardwareProfile", "storageProfile", "osProfile", "networkProfile", "priority"}
)
HARDWARE_KEYS = frozenset({"vmSize"})
STORAGE_KEYS = frozenset({"imageReference", "osDisk", "dataDisks"})
IMAGE_KEYS = frozenset({"publisher", "offer", "sku", "version"})
OS_DISK_KEYS = frozenset({"createOption", "diskSizeGB", "osType"})
OS_PROFILE_KEYS = frozenset({"computerName", "adminUsername"})
NETWORK_KEYS = frozenset({"networkInterfaces"})
MAX_DISK_GB = 1024
# Four data disks, the most one container mounts. Each disk is a volume named after the machine and
# its LUN.
MAX_DATA_DISKS = 4
MAX_LUN = 63
DATA_DISK_KEYS = frozenset({"name", "lun", "createOption", "diskSizeGB"})
# A volume name is the machine's name and "-lunN", at most 40 characters in all.
MAX_NAME_WITH_DISKS = 34


@dataclass(frozen=True)
class Machine:
    """A cleaned machine: its body without read-only fields, and the values the driver needs."""

    body: dict[str, Any]
    size: str
    image: str


def _refuse(code: str, message: str, status: int = 400) -> Refused:
    return Refused(code, message, status)


def image_map(settings: AzureContainersSettings) -> dict[str, str]:
    """The marketplace images this machine can run, from CLOUD_AZURE_VMS_IMAGES. A broken setting is
    refused."""
    if not settings.cloud_azure_vms_images.strip():
        return {}
    try:
        value = json.loads(settings.cloud_azure_vms_images)
    except ValueError:
        raise _refuse(
            "ServiceUnavailable", "CLOUD_AZURE_VMS_IMAGES is not valid JSON.", 503
        ) from None
    if not isinstance(value, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items()
    ):
        raise _refuse(
            "ServiceUnavailable",
            "CLOUD_AZURE_VMS_IMAGES must map text names to text image names.",
            503,
        )
    return value


def clean_machine(body: dict[str, Any], settings: AzureContainersSettings) -> Machine:
    """Checks a machine's body. Returns it without read-only fields, with its size and its local
    image."""
    only_keys(body, TOP_KEYS | READ_ONLY, "A virtual machine")
    body = drop_read_only(body, READ_ONLY)
    location = plain_string(body.get("location"), "The location", 64)
    check(LOCATION, location, "location")
    props = body.get("properties")
    if not isinstance(props, dict):
        raise _refuse("InvalidRequestContent", "A virtual machine needs a properties object.")
    only_keys(props, PROPERTY_KEYS | PROPERTY_READ_ONLY, "The properties of a virtual machine")
    props = drop_read_only(props, PROPERTY_READ_ONLY)
    if props.get("priority", "Regular") != "Regular":
        raise _refuse("InvalidRequestContent", "Only Regular priority is built on this machine.")
    size = _size(props.get("hardwareProfile"))
    image = _image(props.get("storageProfile"), settings)
    _os_profile(props.get("osProfile"))
    _network(props.get("networkProfile"))
    clean_props = {
        key: value
        for key, value in props.items()
        if key not in ("hardwareProfile", "storageProfile", "osProfile", "networkProfile")
    }
    clean_props["hardwareProfile"] = {"vmSize": size}
    clean_props["storageProfile"] = _clean_storage(props.get("storageProfile"))
    clean_props["osProfile"] = props.get("osProfile") or {}
    clean_props["networkProfile"] = {"networkInterfaces": []}
    clean = {"location": location, "tags": tags_of(body.get("tags")), "properties": clean_props}
    return Machine(body=clean, size=size, image=image)


def _size(hardware: Any) -> str:
    if not isinstance(hardware, dict):
        raise _refuse("InvalidRequestContent", "The hardware profile with a vmSize is needed.")
    only_keys(hardware, HARDWARE_KEYS, "The hardware profile")
    size = plain_string(hardware.get("vmSize"), "The VM size", 64)
    if size not in SIZES:
        raise _refuse(
            "InvalidParameter",
            f"The VM size {size} is not built on this machine: use one of "
            f"{', '.join(sorted(SIZES))}.",
        )
    return size


def _image(storage: Any, settings: AzureContainersSettings) -> str:
    if not isinstance(storage, dict):
        raise _refuse(
            "InvalidRequestContent", "The storage profile with an image reference is needed."
        )
    only_keys(storage, STORAGE_KEYS, "The storage profile")
    reference = storage.get("imageReference")
    if not isinstance(reference, dict):
        raise _refuse(
            "InvalidRequestContent", "The image reference needs a publisher, an offer and a sku."
        )
    only_keys(reference, IMAGE_KEYS, "The image reference")
    key = "/".join(
        plain_string(reference.get(part), f"The image {part}", 128)
        for part in ("publisher", "offer", "sku")
    )
    local = image_map(settings).get(key)
    if local is None:
        raise _refuse(
            "InvalidParameter",
            f"No local image is set for {key} on this machine: set CLOUD_AZURE_VMS_IMAGES to run "
            f"it.",
        )
    return local


def _clean_storage(storage: Any) -> dict[str, Any]:
    storage = storage or {}
    reference = storage.get("imageReference")
    disk = storage.get("osDisk")
    if not isinstance(disk, dict):
        raise _refuse(
            "InvalidRequestContent", "The OS disk is needed, with createOption FromImage."
        )
    only_keys(disk, OS_DISK_KEYS, "The OS disk")
    if disk.get("createOption") != "FromImage":
        raise _refuse(
            "InvalidRequestContent", "Only createOption FromImage is built on this machine."
        )
    if disk.get("osType", "Linux") != "Linux":
        raise _refuse("InvalidRequestContent", "Only Linux machines are built on this machine.")
    if "diskSizeGB" in disk:
        plain_int(disk["diskSizeGB"], "The disk size in GB", 1, MAX_DISK_GB)
    return {
        "imageReference": reference,
        "osDisk": disk,
        "dataDisks": _data_disks(storage.get("dataDisks")),
    }


def _data_disks(raw: Any) -> list[dict[str, Any]]:
    """Empty data disks only: each one is a driver volume, so attach and copy are refused by
    name."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_DATA_DISKS:
        raise _refuse(
            "InvalidRequestContent",
            f"A machine takes {MAX_DATA_DISKS} data disks at most on this machine.",
        )
    luns: set[int] = set()
    for disk in raw:
        if not isinstance(disk, dict):
            raise _refuse("InvalidRequestContent", "A data disk is an object.")
        only_keys(disk, DATA_DISK_KEYS, "A data disk")
        if disk.get("createOption") != "Empty":
            raise _refuse(
                "InvalidRequestContent",
                "Only Empty data disks are built on this machine: attach and copy are not.",
            )
        lun = plain_int(disk.get("lun"), "The LUN of a data disk", 0, MAX_LUN)
        if lun in luns:
            raise _refuse("InvalidRequestContent", "Two data disks cannot use the same LUN.")
        luns.add(lun)
        if "diskSizeGB" not in disk:
            raise _refuse("InvalidRequestContent", "A data disk needs diskSizeGB.")
        plain_int(disk["diskSizeGB"], "The data disk size in GB", 1, MAX_DISK_GB)
        if "name" in disk:
            plain_string(disk["name"], "The data disk name", 80)
    return list(raw)


def _os_profile(profile: Any) -> None:
    if profile is None:
        return
    if not isinstance(profile, dict):
        raise _refuse("InvalidRequestContent", "The OS profile is an object.")
    only_keys(profile, OS_PROFILE_KEYS, "The OS profile")
    if "computerName" in profile:
        plain_string(profile["computerName"], "The computer name", 64)
    if "adminUsername" in profile:
        plain_string(profile["adminUsername"], "The admin user name", 32)


def _network(profile: Any) -> None:
    if profile is None:
        return
    if not isinstance(profile, dict):
        raise _refuse("InvalidRequestContent", "The network profile is an object.")
    only_keys(profile, NETWORK_KEYS, "The network profile")
    if profile.get("networkInterfaces"):
        raise _refuse(
            "InvalidRequestContent",
            "Network cards are not built on this machine: a machine has no network card here.",
        )


def data_volumes(name: str, body: dict[str, Any]) -> tuple[dict[str, int], dict[str, str]]:
    """Each data disk is a driver volume named after the machine and its LUN. Returns sizes in MB,
    and mount paths."""
    volumes: dict[str, int] = {}
    mounts: dict[str, str] = {}
    for disk in body["properties"]["storageProfile"].get("dataDisks") or []:
        short = f"{name}-lun{disk['lun']}"
        volumes[short] = disk["diskSizeGB"] * 1024
        mounts[short] = f"/datadisks/lun{disk['lun']}"
    return volumes, mounts


def volume_names(name: str, body: dict[str, Any]) -> list[str]:
    """The driver volumes a stored machine body has, so a delete or a replace knows which to
    remove."""
    return list(data_volumes(name, body)[0])


def plan_machine(
    name: str, machine: Machine, settings: AzureContainersSettings, limits: ContainerSettings
) -> Plan:
    """The driver's spec for one machine: its size's CPU and memory, its disk, its local image and
    its data disks."""
    check(DOCKER_SAFE, name, "virtual machine name")
    volumes, mounts = data_volumes(name, machine.body)
    if volumes and len(name) > MAX_NAME_WITH_DISKS:
        raise _refuse(
            "InvalidRequestContent",
            f"A machine with data disks takes a name of {MAX_NAME_WITH_DISKS} characters at most.",
        )
    cpus, memory_mb = SIZES[machine.size]
    disk = machine.body["properties"]["storageProfile"]["osDisk"].get("diskSizeGB")
    disk_mb = disk * 1024 if disk else settings.cloud_azure_containers_disk_mb
    spec = ContainerSpec(
        name=name,
        image=machine.image,
        memory_mb=memory_mb,
        cpus=float(cpus),
        pids=settings.cloud_azure_containers_pids,
        disk_mb=disk_mb,
        mounts=mounts,
        command=MACHINE_COMMAND,
    )
    try:
        check_spec(spec, limits)
    except ContainerError as error:
        raise _refuse("InvalidRequestContent", error.message) from None
    return Plan(spec=spec, volumes=volumes)


def machine_from_row(body: dict[str, Any], settings: AzureContainersSettings) -> Machine:
    """A stored machine again, for a start or a restart. Its size and local image come from its
    stored body."""
    props = body["properties"]
    return Machine(
        body=body,
        size=props["hardwareProfile"]["vmSize"],
        image=_image(props["storageProfile"], settings),
    )
