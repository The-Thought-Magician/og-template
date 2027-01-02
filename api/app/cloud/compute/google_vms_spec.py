"""Compute Engine instances: the machine types, the zones, the rules of a request body, and the
driver's spec of
one instance. A machine is one container with the CPU and memory of its machine type; it has no
network card of
its own and no IP address, so the network calls that need one are refused here.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from app.cloud.call import Refused
from app.cloud.compute.settings_google_vms import GoogleVmsSettings
from app.cloud.containers import ContainerError, ContainerSettings, ContainerSpec
from app.cloud.containers.spec import MACHINE_COMMAND, check_spec
from app.cloud.topics import google_values as v

PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
ZONE = re.compile(r"[a-z]{2,}(-[a-z0-9]+)+")
INSTANCE_NAME = re.compile(r"[a-z]([-a-z0-9]{0,61}[a-z0-9])?")
LABEL_KEY = re.compile(r"[a-z][-_a-z0-9]{0,62}")
LABEL_VALUE = re.compile(r"[-_a-z0-9]{0,63}")
# Processes allowed in one machine's box: a fixed number, not a setting, so every box has the same
# limit.
PIDS = 256
MAX_DISK_GB = 1024


def int64_of(value: Any) -> Any:
    """Google's JSON sends a 64-bit number as a string, such as "10"; it is read as the number."""
    if isinstance(value, str) and value.isdecimal() and value.isascii():
        return int(value)
    return value


MAX_METADATA_BYTES = 256 * 1024
MAX_LABELS = 64
MAX_TAGS = 64
MAX_NICS = 8
BASE = "https://www.googleapis.com/compute/v1"

# Machine types this machine builds: name -> (CPU, memory in MB). The CPU of a shared-core type is a
# fraction.
# The values come from Google's machine family pages and are not checked against the live list (see
# the docs).
MACHINE_TYPES: dict[str, tuple[float, int]] = {
    "e2-micro": (0.25, 1024),
    "e2-small": (0.5, 2048),
    "e2-medium": (1.0, 4096),
    "e2-standard-2": (2.0, 8192),
    "e2-standard-4": (4.0, 16384),
    "e2-standard-8": (8.0, 32768),
    "n1-standard-1": (1.0, 3840),
    "n1-standard-2": (2.0, 7680),
    "n2-standard-2": (2.0, 8192),
    "n2-standard-4": (4.0, 16384),
}
# Top-level keys of an instance body that this machine builds. Every other key is refused, never
# ignored.
TOP_KEYS = frozenset(
    {
        "name",
        "machineType",
        "description",
        "labels",
        "metadata",
        "tags",
        "disks",
        "networkInterfaces",
        "deletionProtection",
    }
)
DISK_KEYS = frozenset({"boot", "autoDelete", "type", "mode", "initializeParams"})
INIT_KEYS = frozenset({"sourceImage", "diskSizeGb", "diskType"})
# An extra disk is a new empty disk made with the instance: a driver volume, named after the box and
# its place.
MAX_EXTRA_DISKS = 4
EXTRA_KEYS = frozenset({"boot", "autoDelete", "initializeParams"})
EXTRA_INIT_KEYS = frozenset({"diskSizeGb"})
NIC_KEYS = frozenset({"network", "subnetwork", "accessConfigs"})
# Keys the cloud returns and never takes from a caller: they are dropped when a body is read back.
READ_ONLY = frozenset(
    {"kind", "id", "creationTimestamp", "selfLink", "status", "zone", "cpuPlatform", "fingerprint"}
)
# Calls this machine does not build, named so that the refusal says what was asked.
LATER_KEYS = {
    "scheduling": "Scheduling",
    "serviceAccounts": "Service accounts",
    "shieldedInstanceConfig": "Shielded VM settings",
    "advancedMachineFeatures": "Advanced machine features",
    "displayDevice": "The display device",
    "guestAccelerators": "Guest accelerators",
    "reservationAffinity": "Reservation affinity",
    "resourcePolicies": "Resource policies",
    "confidentialInstanceConfig": "Confidential computing",
    "canIpForward": "IP forwarding",
    "networkPerformanceConfig": "Network performance settings",
    "sourceMachineImage": "Machine images",
    "sourceInstanceTemplate": "Instance templates",
}


@dataclass(frozen=True)
class Clean:
    """A checked instance body, ready to store, with the machine type's size and the image's local
    name."""

    body: dict[str, Any]
    machine_type: str
    image: str
    disk_mb: int


def refuse_later(what: str) -> Refused:
    return v.later(f"{what} is not built on this machine.")


def zones_of(settings: GoogleVmsSettings) -> list[str]:
    return [zone.strip() for zone in settings.google_vms_zones.split(",") if zone.strip()]


def last_part(value: str) -> str:
    """The last path part of a URL or a short name: a machine type or an image, as the cloud writes
    it."""
    return value.rstrip("/").rsplit("/", 1)[-1]


def machine_type_of(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise v.bad("The machine type is required.")
    name = last_part(value)
    if name not in MACHINE_TYPES:
        raise v.bad(f"The machine type {name} is not built on this machine.")
    return name


def driver_name(project: str, zone: str, name: str) -> str:
    """A short, fixed docker name: a hash of the cloud's full name, so no text of the cloud reaches
    Docker."""
    return "gce-" + hashlib.sha256(f"{project}/{zone}/{name}".encode()).hexdigest()[:24]


def image_map(settings: GoogleVmsSettings) -> dict[str, str]:
    """The configured images. A value that is not a JSON object of text to text is no images at
    all."""
    if not settings.google_vms_images.strip():
        return {}
    try:
        loaded: object = json.loads(settings.google_vms_images)
    except ValueError:
        return {}
    if not isinstance(loaded, dict):
        return {}
    return {str(key): str(value) for key, value in loaded.items() if isinstance(value, str)}


def image_of(source: Any, settings: GoogleVmsSettings) -> str:
    """The local image of a boot disk's source image. A name that is not configured is refused."""
    if not isinstance(source, str) or not source:
        raise v.bad("The boot disk needs a source image.")
    images = image_map(settings)
    name = last_part(source)
    candidates = [name, f"family/{name}"] if "/family/" in source else [name]
    for key in candidates:
        if key in images:
            return images[key]
    raise v.bad(f"The image {name} is not on this machine: it has no local image to run.")


def _disks(raw: Any, settings: GoogleVmsSettings) -> tuple[list[dict[str, Any]], str, int]:
    if not isinstance(raw, list) or not raw or not isinstance(raw[0], dict):
        raise v.bad(
            "An instance needs its boot disk first: send the disks as a list, boot disk first."
        )
    if len(raw) - 1 > MAX_EXTRA_DISKS:
        raise v.bad(f"An instance takes {MAX_EXTRA_DISKS} extra disks at most on this machine.")
    disk = raw[0]
    if set(disk) - DISK_KEYS or disk.get("boot") is False:
        raise v.bad("Only one boot disk, with an initialized image, is built on this machine.")
    init = disk.get("initializeParams")
    if not isinstance(init, dict) or set(init) - INIT_KEYS:
        raise v.bad("The boot disk takes only sourceImage, diskSizeGb and diskType.")
    size = init.get("diskSizeGb")
    if size is None:
        disk_mb = settings.google_vms_disk_mb
    else:
        gb = v.whole(int64_of(size), "The disk size", 1, MAX_DISK_GB, 10)
        disk_mb = min(gb * 1024, settings.google_vms_disk_mb)
    image = image_of(init.get("sourceImage"), settings)
    for number, extra in enumerate(raw[1:], start=1):
        _extra_disk(extra, number)
    return list(raw), image, disk_mb


def _extra_disk(disk: Any, number: int) -> None:
    """An extra disk is empty and is deleted with its instance. Attaching an existing disk is
    refused by name."""
    if not isinstance(disk, dict) or set(disk) - EXTRA_KEYS or disk.get("boot", False) is not False:
        raise v.bad(f"Extra disk {number} takes boot false, autoDelete and initializeParams only.")
    if "autoDelete" in disk and disk["autoDelete"] is not True:
        raise v.bad(
            "An extra disk is deleted with its instance here: autoDelete false is not built on "
            "this machine."
        )
    init = disk.get("initializeParams")
    if not isinstance(init, dict) or set(init) != EXTRA_INIT_KEYS:
        raise v.bad(
            "An extra disk takes initializeParams with diskSizeGb only: an image or a disk type is "
            "not built here."
        )
    size = int64_of(init["diskSizeGb"])
    if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= MAX_DISK_GB:
        raise v.bad(f"The extra disk size must be a whole number from 1 to {MAX_DISK_GB}.")


def volume_sizes(box: str, body: dict[str, Any]) -> dict[str, int]:
    """One driver volume per extra disk, named after the box, with its size in MB. The boot disk is
    not a volume."""
    return {
        f"{box}-d{number}": int(disk["initializeParams"]["diskSizeGb"]) * 1024
        for number, disk in enumerate(body["disks"][1:], start=1)
    }


def volume_mounts(volumes: dict[str, int]) -> dict[str, str]:
    """Where each extra disk's volume is mounted in the box, in the order the disks were sent."""
    return {short: f"/mnt/disks/d{number}" for number, short in enumerate(volumes, start=1)}


def _nics(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or len(raw) > MAX_NICS:
        raise v.bad(f"An instance has at most {MAX_NICS} network interfaces here.")
    out = []
    for nic in raw:
        if not isinstance(nic, dict) or set(nic) - NIC_KEYS:
            raise v.bad("A network interface takes only network, subnetwork and accessConfigs.")
        if nic.get("accessConfigs"):
            raise refuse_later("An external IP address")
        out.append({key: str(nic[key])[:512] for key in ("network", "subnetwork") if key in nic})
    return out


def labels_of(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > MAX_LABELS:
        raise v.bad(f"Labels are an object of at most {MAX_LABELS} entries.")
    for key, value in raw.items():
        if (
            not LABEL_KEY.fullmatch(str(key))
            or not isinstance(value, str)
            or not LABEL_VALUE.fullmatch(value)
        ):
            raise v.bad(
                "A label key starts with a lower-case letter; keys and values are lower-case "
                "letters, digits, dashes or underscores."
            )
    return dict(raw)


def metadata_of(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    items = raw.get("items", []) if isinstance(raw, dict) else None
    if not isinstance(items, list) or set(raw) - {"items", "fingerprint", "kind"}:
        raise v.bad("Metadata is an object with a list of items.")
    out: dict[str, str] = {}
    for item in items:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("key"), str)
            or not isinstance(item.get("value"), str)
        ):
            raise v.bad("A metadata item has a key and a value, both text.")
        out[item["key"]] = item["value"]
    if len(json.dumps(out)) > MAX_METADATA_BYTES:
        raise v.bad("The metadata is larger than the cloud allows.")
    return out


def tags_of(raw: Any) -> list[str]:
    if raw is None:
        return []
    items = raw.get("items", []) if isinstance(raw, dict) else None
    if (
        not isinstance(items, list)
        or len(items) > MAX_TAGS
        or not all(isinstance(t, str) for t in items)
    ):
        raise v.bad(f"Network tags are a list of at most {MAX_TAGS} names.")
    return list(items)


def _flag(value: Any, what: str) -> bool:
    """A true or false field. Text such as "false" is refused, since any text is true in Python."""
    if not isinstance(value, bool):
        raise v.bad(f"{what} is true or false.")
    return value


def clean_instance(body: dict[str, Any], zone: str, settings: GoogleVmsSettings) -> Clean:
    """Checks a body for an insert or an update of the whole instance. Unknown keys are refused by
    name."""
    for key in body:
        if key in READ_ONLY:
            continue
        if key in LATER_KEYS:
            raise refuse_later(LATER_KEYS[key])
        if key not in TOP_KEYS:
            raise v.bad(f'The field "{str(key)[:40]}" is not built on this machine.')
    name = body.get("name")
    if not isinstance(name, str) or not INSTANCE_NAME.fullmatch(name):
        raise v.bad(
            "The instance name is 1 to 63 lower-case letters, digits or dashes, starting with a "
            "letter."
        )
    machine_type = machine_type_of(body.get("machineType"))
    disks, image, disk_mb = _disks(body.get("disks"), settings)
    nics = _nics(body.get("networkInterfaces", []))
    clean = {
        "name": name,
        "machineType": f"zones/{zone}/machineTypes/{machine_type}",
        "description": str(body.get("description", ""))[:2048],
        "labels": labels_of(body.get("labels")),
        "metadata": metadata_of(body.get("metadata")),
        "tags": tags_of(body.get("tags")),
        "disks": disks,
        "networkInterfaces": nics,
        "deletionProtection": _flag(body.get("deletionProtection", False), "deletionProtection"),
    }
    return Clean(body=clean, machine_type=machine_type, image=image, disk_mb=disk_mb)


def spec_of(
    project: str,
    zone: str,
    name: str,
    clean: Clean,
    limits: ContainerSettings,
    settings: GoogleVmsSettings,
) -> ContainerSpec:
    """The driver's spec of one machine: its machine type's CPU and memory, its disk, its local
    image and its extra disks."""
    cpus, memory_mb = MACHINE_TYPES[clean.machine_type]
    box = driver_name(project, zone, name)
    spec = ContainerSpec(
        name=box,
        image=clean.image,
        memory_mb=memory_mb,
        cpus=cpus,
        pids=PIDS,
        disk_mb=clean.disk_mb,
        mounts=volume_mounts(volume_sizes(box, clean.body)),
        command=MACHINE_COMMAND,
    )
    try:
        check_spec(spec, limits)
    except ContainerError as error:
        raise v.bad(error.message) from None
    return spec


def machine_type_json(name: str, zone: str, project: str) -> dict[str, Any]:
    cpus, memory_mb = MACHINE_TYPES[name]
    return {
        "kind": "compute#machineType",
        "name": name,
        "zone": zone,
        "guestCpus": max(1, int(cpus)),
        "memoryMb": memory_mb,
        "imageSpaceGb": 0,
        "isSharedCpu": cpus < 1,
        "selfLink": f"{BASE}/projects/{project}/zones/{zone}/machineTypes/{name}",
    }


def clean_from_row(body: dict[str, Any], machine_type: str, settings: GoogleVmsSettings) -> Clean:
    """A stored body again, for a start that makes the box anew. Its image and disk are read from
    the body."""
    disk = body["disks"][0]["initializeParams"]
    size = disk.get("diskSizeGb")
    # The same rule as `_disks`, so a box made again has the disk its first box had.
    disk_mb = (
        settings.google_vms_disk_mb
        if size is None
        else min(int(size) * 1024, settings.google_vms_disk_mb)
    )
    return Clean(
        body=body,
        machine_type=machine_type,
        image=image_of(disk.get("sourceImage", ""), settings),
        disk_mb=disk_mb,
    )
