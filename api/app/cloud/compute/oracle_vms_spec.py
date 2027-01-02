"""OCI Compute instances: the shapes, the rules of a launch body, and the driver's spec of one
instance.

Only flexible shapes are built: an instance takes the OCPUs and memory it asks for, within this
machine's limits.
One OCPU is one CPU of the box here. An instance has no network card and no public address; a subnet
is kept as
a reference only, and every call that needs an address or a volume is refused by name.
"""

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from app.cloud.call import Refused
from app.cloud.compute.settings_oracle_vms import OracleVmsSettings
from app.cloud.containers import ContainerError, ContainerSettings, ContainerSpec
from app.cloud.containers.spec import MACHINE_COMMAND, check_spec
from app.cloud.topics import oracle_shape as sh

PREFIX = "/20160918"
# Flexible shapes this machine builds, with their limits. The limits are read from the public shape
# pages and are
# not checked against the live list (see the docs).
SHAPES: dict[str, dict[str, Any]] = {
    "VM.Standard.E4.Flex": {
        "processor": "AMD EPYC",
        "min_ocpus": 1,
        "max_ocpus": 64,
        "min_mem": 1,
        "max_mem": 64,
    },
    "VM.Standard.E5.Flex": {
        "processor": "AMD EPYC",
        "min_ocpus": 1,
        "max_ocpus": 94,
        "min_mem": 1,
        "max_mem": 64,
    },
}
# The keys of a launch body this machine builds. Any other key is refused by name, never accepted
# and ignored.
LAUNCH_KEYS = frozenset(
    {
        "availabilityDomain",
        "compartmentId",
        "displayName",
        "shape",
        "shapeConfig",
        "imageId",
        "sourceDetails",
        "createVnicDetails",
        "hostnameLabel",
        "metadata",
        "freeformTags",
        "definedTags",
        "faultDomain",
    }
)
LATER_KEYS = {
    "availabilityConfig": "Availability settings",
    "ipxeScript": "iPXE boot",
    "launchOptions": "Launch options",
    "instanceOptions": "Instance options",
    "platformConfig": "Platform configuration",
    "agentConfig": "Oracle Cloud Agent settings",
    "preemptibleInstanceConfig": "Preemptible instances",
    "dedicatedVmHostId": "Dedicated VM hosts",
    "capacityReservationId": "Capacity reservations",
    "clusterPlacementGroupId": "Cluster placement groups",
    "computeClusterId": "Compute clusters",
    "extendedMetadata": "Extended metadata",
    "securityAttributes": "Security attributes",
    "launchVolumeAttachments": "Volume attachments at launch",
    "isPvEncryptionInTransitEnabled": "In-transit encryption",
    "placementConstraintDetails": "Placement constraints",
    "isAiEnterpriseEnabled": "AI enterprise settings",
    "instanceConfigurationId": "Instance configurations",
    "licensingConfigs": "Licensing configurations",
}
VNIC_KEYS = frozenset({"subnetId", "displayName", "hostnameLabel", "assignPublicIp"})
MAX_TAGS_BYTES = 16 * 1024
MAX_METADATA_BYTES = 32 * 1024
MAX_BOOT_GB = 1024
MAX_HOSTNAME = 63


@dataclass(frozen=True)
class Launch:
    """A checked launch body, ready to store, with the shape's CPU and memory and the local
    image."""

    config: dict[str, Any]
    image: str
    cpus: int
    memory_mb: int
    disk_mb: int


def refuse_later(what: str) -> Refused:
    return sh.unsupported(what)


def image_map(settings: OracleVmsSettings) -> dict[str, str]:
    """The configured images. A value that is not a JSON object of text to text is no images at
    all."""
    if not settings.oracle_vms_images.strip():
        return {}
    try:
        loaded: object = json.loads(settings.oracle_vms_images)
    except ValueError:
        return {}
    if not isinstance(loaded, dict):
        return {}
    return {str(key): str(value) for key, value in loaded.items() if isinstance(value, str)}


def image_of(image_id: str, settings: OracleVmsSettings) -> str:
    """The local image of an image OCID. An image that is not configured is refused, as the cloud
    refuses an unknown one."""
    local = image_map(settings).get(image_id)
    if local is None:
        raise sh.invalid("The image is not on this machine: it has no local image to run.")
    return local


def _shape_of(body: dict[str, Any], settings: OracleVmsSettings) -> tuple[int, int]:
    """The OCPUs and the memory in MB of a flexible shape, checked against its limits."""
    shape = body.get("shape")
    if not isinstance(shape, str) or shape not in SHAPES:
        raise sh.invalid(
            "Only the flexible shapes of this machine are built: "
            "VM.Standard.E4.Flex or VM.Standard.E5.Flex."
        )
    limits = SHAPES[shape]
    config = body.get("shapeConfig")
    if not isinstance(config, dict) or set(config) - {"ocpus", "memoryInGBs"}:
        raise sh.invalid(
            "A flexible shape needs shapeConfig with ocpus and memoryInGBs, and nothing else."
        )
    ocpus = sh.number_of(
        config.get("ocpus"), "ocpus", 1, min(limits["max_ocpus"], settings.oracle_vms_max_ocpus)
    )
    gb = sh.number_of(
        config.get("memoryInGBs"), "memoryInGBs", limits["min_mem"], limits["max_mem"]
    )
    return ocpus, gb * 1024


def _text_map(raw: Any, what: str, limit: int) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(json.dumps(raw)) > limit:
        raise sh.invalid(f"{what} is an object of at most {limit} bytes.")
    return dict(raw)


def _metadata(raw: Any) -> dict[str, str]:
    values = _text_map(raw, "Metadata", MAX_METADATA_BYTES)
    if not all(isinstance(value, str) for value in values.values()):
        raise sh.invalid("Each metadata value is text.")
    return values


def _vnic(raw: Any) -> dict[str, Any]:
    """The subnet of the box, kept as a reference. Public addresses and network security groups are
    not built."""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or set(raw) - VNIC_KEYS:
        raise sh.invalid(
            "The VNIC details take only subnetId, displayName, hostnameLabel and assignPublicIp."
        )
    if raw.get("assignPublicIp") is True:
        raise refuse_later("Public IP addresses")
    host = raw.get("hostnameLabel", "")
    if not isinstance(host, str) or len(host) > MAX_HOSTNAME:
        raise sh.invalid("The hostname label is text of at most 63 characters.")
    return {key: raw[key] for key in ("subnetId", "displayName", "hostnameLabel") if key in raw}


def _boot_mb(source: Any, settings: OracleVmsSettings) -> int:
    if source is None:
        return settings.oracle_vms_disk_mb
    if not isinstance(source, dict) or set(source) - {
        "sourceType",
        "imageId",
        "bootVolumeSizeInGBs",
    }:
        raise sh.invalid(
            "The source details take sourceType, imageId and bootVolumeSizeInGBs only."
        )
    if source.get("sourceType", "image") != "image":
        raise refuse_later("Boot volumes other than an image")
    size = source.get("bootVolumeSizeInGBs")
    if size is None:
        return settings.oracle_vms_disk_mb
    gb = sh.number_of(size, "bootVolumeSizeInGBs", 1, MAX_BOOT_GB)
    return min(gb * 1024, settings.oracle_vms_disk_mb)


def clean_launch(body: dict[str, Any], settings: OracleVmsSettings) -> Launch:
    """Checks a launch body. Compartment, name and image are required; every key is either built or
    refused."""
    for key in body:
        if key in LATER_KEYS:
            raise refuse_later(LATER_KEYS[key])
        if key not in LAUNCH_KEYS:
            raise sh.invalid(f'The field "{str(key)[:40]}" is not built on this machine.')
    compartment = sh.text_of(body, "compartmentId", required=True)
    name = sh.text_of(body, "displayName", required=True)
    if not compartment or not name or len(name) > 255:
        raise sh.invalid(
            "An instance needs a compartment and a display name of at most 255 characters."
        )
    image_id = sh.text_of(body, "imageId", required=True) or ""
    ocpus, memory_mb = _shape_of(body, settings)
    source = body.get("sourceDetails")
    if (
        source is not None
        and isinstance(source, dict)
        and source.get("imageId") not in (None, image_id)
    ):
        raise sh.invalid("The image of the source details is not the image of the instance.")
    config = {
        "shape": body["shape"],
        "shapeConfig": {"ocpus": ocpus, "memoryInGBs": memory_mb // 1024},
        "vnic": _vnic(body.get("createVnicDetails")),
        "hostnameLabel": sh.text_of(body, "hostnameLabel") or "",
        "metadata": _metadata(body.get("metadata")),
        "faultDomain": sh.text_of(body, "faultDomain") or "",
        "bootVolumeMb": _boot_mb(source, settings),
    }
    return Launch(
        config=config,
        image=image_of(image_id, settings),
        cpus=ocpus,
        memory_mb=memory_mb,
        disk_mb=config["bootVolumeMb"],
    )


def clean_tags(body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The freeform and defined tags of a body, with the size of each kept to the cloud's limit
    here."""
    freeform = _text_map(body.get("freeformTags"), "Freeform tags", MAX_TAGS_BYTES)
    defined = _text_map(body.get("definedTags"), "Defined tags", MAX_TAGS_BYTES)
    return freeform, defined


def driver_name(instance_id: str) -> str:
    """A short, fixed docker name from the instance's id, so no text of the cloud reaches Docker."""
    return "oci-" + hashlib.sha256(instance_id.encode()).hexdigest()[:24]


def spec_of(name: str, launch: Launch, limits: ContainerSettings) -> ContainerSpec:
    """The driver's spec of one instance: its OCPUs and memory, its boot disk and its local image.
    No ports, no mounts."""
    spec = ContainerSpec(
        name=name,
        image=launch.image,
        memory_mb=launch.memory_mb,
        cpus=float(launch.cpus),
        pids=256,
        disk_mb=launch.disk_mb,
        command=MACHINE_COMMAND,
    )
    try:
        check_spec(spec, limits)
    except ContainerError as error:
        raise sh.invalid(error.message) from None
    return spec


def shape_json(name: str) -> dict[str, Any]:
    info = SHAPES[name]
    return {
        "shape": name,
        "processorDescription": info["processor"],
        "isFlexible": True,
        "ocpuOptions": {"min": info["min_ocpus"], "max": info["max_ocpus"]},
        "memoryOptions": {"minInGBs": info["min_mem"], "maxInGBs": info["max_mem"]},
        "networkingBandwidthInGbps": 0,
        "maxVnicAttachments": 0,
    }
