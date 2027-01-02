"""What a create or an update of a container instance asks, checked into a plan.

Each thing this machine cannot do is refused with the cloud's error and one plain sentence. It is
never accepted and left out: a network, a DNS setting or a restart policy that the box cannot keep
would be a lie. A container is one Docker container, so an instance holds exactly one of them.
"""

from dataclasses import dataclass, field
from typing import Any

from app.cloud.call import Refused
from app.cloud.compute.settings_oracle_containers import OracleContainersSettings
from app.cloud.containers import ContainerSettings, ContainerSpec
from app.cloud.containers.spec import DEFAULT_USER
from app.cloud.topics.oracle_shape import dict_of, int_field, invalid, number_of, tags_of, text_of

# The one shape this machine offers. It is a local name, not one of the cloud's shapes.
SHAPE = "CI.Standard.Local.Flex"
NAME_MAX = 255
MAX_VOLUMES = 4
MIN_OCPUS = 0.5
MIN_GB = 0.5
MAX_GRACE_S = 120
# Processes one container may run. Inside the driver's own limit, which is 512 by default.
PIDS = 256
RESTART_POLICIES = frozenset({"ALWAYS", "NEVER", "ON_FAILURE"})


def unbuilt(what: str) -> Refused:
    return invalid(f"{what} is not built on this machine.")


@dataclass(frozen=True)
class Plan:
    """One checked create. The dicts are stored as they are here, in the cloud's names."""

    display_name: str
    compartment_id: str
    availability_domain: str
    shape: str
    # Shape config, graceful timeout, restart policy, security context and the run-as user.
    config: dict[str, Any]
    container: dict[str, Any]
    volumes: list[dict[str, Any]]
    freeform_tags: dict[str, Any] = field(default_factory=dict)
    defined_tags: dict[str, Any] = field(default_factory=dict)


def _number(value: object, name: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise invalid(f"{name} must be a number.")
    if not low <= value <= high:
        raise invalid(f"{name} must be from {low:g} to {high:g}.")
    return float(value)


def _refuse_present(body: dict[str, Any], name: str, what: str) -> None:
    if body.get(name) not in (None, "", [], {}):
        raise unbuilt(what)


def _check_top(body: dict[str, Any]) -> None:
    """The parts of an instance that need a network, a DNS, a pull log-in or a fault domain."""
    _refuse_present(body, "vnics", "Virtual network cards")
    _refuse_present(body, "dnsConfig", "Custom DNS settings")
    _refuse_present(body, "imagePullSecrets", "Image pull secrets (log-ins to a registry)")
    _refuse_present(body, "faultDomain", "Fault domains")
    check_instance_security(dict_of(body, "securityContext"))


def shape_config(raw: object, driver: ContainerSettings) -> tuple[float, float]:
    """The ocpus and memory of the instance, within what one container may take on this machine."""
    config = raw if isinstance(raw, dict) else {}
    max_gb = driver.container_max_memory_mb / 1024
    ocpus = _number(config.get("ocpus"), "ocpus", MIN_OCPUS, driver.container_max_cpus)
    if config.get("memoryInGBs") is None:
        return ocpus, min(2.0 * ocpus, max_gb)
    return ocpus, _number(config["memoryInGBs"], "memoryInGBs", MIN_GB, max_gb)


def check_instance_security(raw: dict[str, Any]) -> None:
    """The instance's own security context: only the Linux kind with no file group is kept."""
    kind = raw.get("securityContextType")
    if kind is None:
        return
    if kind != "LINUX":
        raise unbuilt(f"The security context {kind}")
    _refuse_present(raw, "fsGroup", "A file group for the volumes")
    _refuse_present(raw, "fsGroupChangePolicy", "A file group change policy")


def check_container_security(raw: dict[str, Any]) -> tuple[int, int] | None:
    """The run-as user and group of the container, or None for the default user.

    Only the user and group are kept; a read-only root, capabilities and the root check are refused.
    """
    kind = raw.get("securityContextType")
    if kind is None:
        return None
    if kind != "LINUX":
        raise unbuilt(f"The security context {kind}")
    if raw.get("isNonRootUserCheckEnabled") or raw.get("isRootFileSystemReadonly"):
        raise unbuilt("The non-root user check and the read-only root file system")
    caps = dict_of(raw, "capabilities")
    if caps.get("addCapabilities") or caps.get("dropCapabilities"):
        raise unbuilt("Linux capabilities")
    if raw.get("runAsUser") is None:
        return None
    uid = number_of(raw["runAsUser"], "runAsUser", 0, 2**31 - 1)
    gid = number_of(raw.get("runAsGroup", uid), "runAsGroup", 0, 2**31 - 1)
    return uid, gid


def _restart(value: object) -> str:
    if value is None:
        return "NEVER"
    if not isinstance(value, str) or value not in RESTART_POLICIES:
        raise invalid("containerRestartPolicy must be ALWAYS, NEVER or ON_FAILURE.")
    if value != "NEVER":
        raise unbuilt(f"The restart policy {value}")
    return value


def _volumes(raw: object) -> list[dict[str, Any]]:
    """Only empty folder volumes are built. Each is made as a Docker volume of its own."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_VOLUMES:
        raise invalid(f"volumes must be a list of up to {MAX_VOLUMES} items.")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise invalid("Each volume must be an object.")
        kind = item.get("volumeType")
        if kind != "EMPTYDIR":
            raise unbuilt(f"A volume of type {kind}")
        backing = item.get("backingStore", "EMPTYDIR")
        if backing != "EMPTYDIR":
            raise unbuilt(f"A volume backed by {backing}")
        name = text_of(item, "name", required=True) or ""
        if len(name) > NAME_MAX:
            raise invalid("A volume name is too long.")
        if any(v["name"] == name for v in out):
            raise invalid("Two volumes have the same name.")
        out.append({"name": name, "volumeType": kind, "backingStore": backing})
    return out


def _mounts(items: object, volume_names: set[str]) -> list[dict[str, Any]]:
    if items is None:
        return []
    if not isinstance(items, list):
        raise invalid("volumeMounts must be a list.")
    mounts: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            raise invalid("Each volume mount must be an object.")
        if item.get("subPath") or item.get("partition") is not None:
            raise unbuilt("A sub path or partition of a volume")
        if item.get("isReadOnly"):
            raise unbuilt("A read only mount")
        mount = text_of(item, "mountPath", required=True) or ""
        volume = text_of(item, "volumeName", required=True) or ""
        if volume not in volume_names:
            raise invalid(f"The volume {volume} is not in this instance.")
        mounts.append({"mountPath": mount, "volumeName": volume})
    return mounts


def _limits(raw: object, ocpus: float, memory: float) -> dict[str, float]:
    config = raw if isinstance(raw, dict) else {}
    cpus = ocpus
    if config.get("vcpusLimit") is not None:
        cpus = _number(config["vcpusLimit"], "vcpusLimit", 0.05, ocpus)
    gigabytes = memory
    if config.get("memoryLimitInGBs") is not None:
        gigabytes = _number(config["memoryLimitInGBs"], "memoryLimitInGBs", 0.016, memory)
    return {"vcpusLimit": cpus, "memoryLimitInGBs": gigabytes}


def _container(
    raw: object, name: str, ocpus: float, memory: float, volume_names: set[str]
) -> tuple[dict[str, Any], tuple[int, int] | None]:
    """One container's details, as stored, and its run-as user and group if it asks for one."""
    if not isinstance(raw, dict):
        raise invalid("Each container must be an object.")
    _refuse_present(raw, "arguments", "Separate arguments")
    _refuse_present(raw, "workingDirectory", "A working directory")
    _refuse_present(raw, "healthChecks", "Health checks")
    if raw.get("isResourcePrincipalDisabled") is False:
        raise unbuilt("A resource principal")
    env = dict_of(raw, "environmentVariables")
    if not all(isinstance(value, str) for value in env.values()):
        raise invalid("Each environment variable must be a string.")
    command = raw.get("command")
    if command is not None and (
        not isinstance(command, list) or not all(isinstance(c, str) for c in command)
    ):
        raise invalid("command must be a list of strings.")
    security = dict_of(raw, "securityContext")
    freeform, defined = tags_of(raw)
    container = {
        "displayName": text_of(raw, "displayName") or name,
        "imageUrl": text_of(raw, "imageUrl", required=True) or "",
        "command": command or [],
        "environmentVariables": env,
        "volumeMounts": _mounts(raw.get("volumeMounts"), volume_names),
        "resourceConfig": _limits(raw.get("resourceConfig"), ocpus, memory),
        "isResourcePrincipalDisabled": True,
        "securityContext": security,
        "freeformTags": freeform,
        "definedTags": defined,
    }
    return container, check_container_security(security)


def create_plan(
    body: dict[str, Any],
    default_name: str,
    driver: ContainerSettings,
    settings: OracleContainersSettings,
) -> Plan:
    """The plan of a create. `default_name` is the display name used when the call gives none."""
    _check_top(body)
    shape = text_of(body, "shape", required=True) or ""
    if shape != SHAPE:
        raise invalid(f"The shape {shape} is not offered on this machine: use {SHAPE}.")
    ocpus, memory = shape_config(body.get("shapeConfig"), driver)
    containers = body.get("containers")
    if not isinstance(containers, list) or len(containers) != 1:
        raise unbuilt("An instance with other than one container")
    volumes = _volumes(body.get("volumes"))
    name = text_of(body, "displayName") or default_name
    container, uid = _container(containers[0], name, ocpus, memory, {v["name"] for v in volumes})
    freeform, defined = tags_of(body)
    config = {
        "shapeConfig": {"ocpus": ocpus, "memoryInGBs": memory},
        "gracefulShutdownTimeoutInSeconds": int_field(
            body,
            "gracefulShutdownTimeoutInSeconds",
            0,
            MAX_GRACE_S,
            settings.oracle_containers_grace_s,
        ),
        "containerRestartPolicy": _restart(body.get("containerRestartPolicy")),
        "securityContext": dict_of(body, "securityContext"),
        "user": DEFAULT_USER if uid is None else f"{uid[0]}:{uid[1]}",
    }
    return Plan(
        display_name=name,
        compartment_id=text_of(body, "compartmentId", required=True) or "",
        availability_domain=text_of(body, "availabilityDomain") or "",
        shape=shape,
        config=config,
        container=container,
        volumes=volumes,
        freeform_tags=freeform,
        defined_tags=defined,
    )


def update_changes(body: dict[str, Any]) -> dict[str, Any]:
    """The fields an update may change: the display name and the tags. Anything else is refused."""
    name = text_of(body, "displayName")
    if name is not None and (not name or len(name) > NAME_MAX):
        raise invalid("displayName must be from 1 to 255 characters.")
    changes: dict[str, Any] = {}
    if name is not None:
        changes["display_name"] = name
    # A tag set that the call leaves out is kept as it is, as the cloud keeps it.
    if "freeformTags" in body:
        changes["freeform_tags"] = dict_of(body, "freeformTags")
    if "definedTags" in body:
        changes["defined_tags"] = dict_of(body, "definedTags")
    return changes


def spec_for(
    name: str,
    container: dict[str, Any],
    config: dict[str, Any],
    volumes: dict[str, str],
    settings: OracleContainersSettings,
) -> ContainerSpec:
    """The driver's spec of the one container. `volumes` maps each cloud volume name to the short
    name the driver made; the paths are the container's own volume mounts."""
    limits = container["resourceConfig"]
    return ContainerSpec(
        name=name,
        image=container["imageUrl"],
        memory_mb=max(16, round(limits["memoryLimitInGBs"] * 1024)),
        cpus=limits["vcpusLimit"],
        pids=PIDS,
        disk_mb=settings.oracle_containers_disk_mb,
        command=tuple(container.get("command") or ()),
        env=dict(container.get("environmentVariables") or {}),
        mounts={
            volumes[m["volumeName"]]: m["mountPath"] for m in container.get("volumeMounts") or []
        },
        user=config.get("user", DEFAULT_USER),
    )
