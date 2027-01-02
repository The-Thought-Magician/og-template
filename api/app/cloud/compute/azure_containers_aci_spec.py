"""What a container group may be on this machine, checked before anything reaches the driver.

A container group is one container here. Azure runs several containers of one group on one network,
and the
driver gives each container its own network, so a group with more containers is refused. Public
addresses,
restarts, managed identities and logins are not built, and each one is refused with the cloud's code
and a
plain sentence. Nothing is accepted and then ignored.
"""

from typing import Any

from app.cloud.call import Refused
from app.cloud.compute.azure_containers_arm import (
    DOCKER_SAFE,
    LOCATION,
    check,
    drop_read_only,
    only_keys,
    plain_int,
    plain_number,
    plain_string,
    tags_of,
)
from app.cloud.compute.azure_containers_run import Plan
from app.cloud.compute.settings_azure_containers import AzureContainersSettings
from app.cloud.containers import ContainerError, ContainerSpec
from app.cloud.containers.settings_containers import ContainerSettings
from app.cloud.containers.spec import check_spec

GROUP_READ_ONLY = frozenset({"id", "name", "type", "systemData"})
GROUP_KEYS = frozenset({"location", "tags", "properties"})
PROPERTY_READ_ONLY = frozenset({"provisioningState", "instanceView", "isCreatedFromStandbyPool"})
PROPERTY_KEYS = (
    frozenset({"containers", "restartPolicy", "ipAddress", "osType", "volumes", "sku"})
    | PROPERTY_READ_ONLY
)
EMPTY_LISTS = frozenset({"imageRegistryCredentials", "secretReferences"})
CONTAINER_KEYS = frozenset({"name", "properties"})
CONTAINER_PROPERTY_KEYS = frozenset(
    {
        "image",
        "command",
        "ports",
        "environmentVariables",
        "resources",
        "volumeMounts",
        "instanceView",
    }
)
NOT_BUILT_PROPERTY_KEYS = frozenset(
    {"livenessProbe", "readinessProbe", "securityContext", "configMap"}
)
IP_KEYS = frozenset({"ports", "type", "ip", "fqdn"})
PORT_KEYS = frozenset({"protocol", "port"})
ENV_KEYS = frozenset({"name", "value", "secureValue"})
RESOURCE_KEYS = frozenset({"requests", "limits"})
AMOUNT_KEYS = frozenset({"cpu", "memoryInGB"})
MOUNT_KEYS = frozenset({"name", "mountPath", "readOnly"})
VOLUME_KEYS = frozenset({"name", "emptyDir"})
MAX_CPU = 64.0
MAX_MEMORY_GB = 256.0
SECURE = "secure"


def _refuse(code: str, message: str, status: int = 400) -> Refused:
    return Refused(code, message, status)


def clean_group(
    body: dict[str, Any], settings: AzureContainersSettings
) -> tuple[dict[str, Any], dict[str, str]]:
    """Checks the shape of a group and returns it without read-only fields and with secret values
    taken out.

    Secret values (secure variables) are returned in a separate map. In the cleaned body each one is
    left as
    `{"name": ..., "secure": true}`, so it is stored without its value.
    """
    only_keys(body, GROUP_KEYS | GROUP_READ_ONLY, "A container group")
    body = drop_read_only(body, GROUP_READ_ONLY)
    location = plain_string(body.get("location"), "The location", 64)
    check(LOCATION, location, "location")
    props = body.get("properties")
    if not isinstance(props, dict):
        raise _refuse("InvalidRequestContent", "A container group needs a properties object.")
    only_keys(props, PROPERTY_KEYS | EMPTY_LISTS, "The properties of a container group")
    _refuse_listed(props)
    props = drop_read_only(props, PROPERTY_READ_ONLY)
    _check_group_fixed(props)
    containers = props.get("containers")
    if not isinstance(containers, list) or len(containers) != 1:
        raise _refuse(
            "InvalidRequestContent",
            "A container group here has exactly one container: several containers on one network "
            "are not built on this machine.",
        )
    container, secrets = _clean_container(containers[0], settings)
    clean_props = {**props, "containers": [container]}
    clean = {"location": location, "tags": tags_of(body.get("tags")), "properties": clean_props}
    return clean, secrets


def _refuse_listed(props: dict[str, Any]) -> None:
    for key in EMPTY_LISTS:
        if props.get(key):
            raise _refuse(
                "InvalidRequestContent",
                f"{key} is not built on this machine: the images are public ones.",
            )


def _check_group_fixed(props: dict[str, Any]) -> None:
    """The fixed choices of this machine. Each other value is refused with the reason, not passed
    on."""
    if props.get("osType") != "Linux":
        raise _refuse(
            "InvalidRequestContent",
            "Only Linux containers are built on this machine: send osType Linux.",
        )
    if props.get("restartPolicy") != "Never":
        raise _refuse(
            "InvalidRequestContent",
            "Restarting is not built on this machine: send restartPolicy Never, so a container "
            "runs once until stopped.",
        )
    if props.get("sku", "Standard") != "Standard":
        raise _refuse("InvalidRequestContent", "Only the Standard SKU is built on this machine.")
    if "volumes" in props:
        _check_volumes(props["volumes"])
    ip = props.get("ipAddress")
    if ip is not None:
        _check_ip(ip)


def _check_volumes(volumes: Any) -> None:
    if not isinstance(volumes, list) or len(volumes) > 4:
        raise _refuse("InvalidRequestContent", "Volumes are a list of at most 4 items.")
    for volume in volumes:
        if not isinstance(volume, dict):
            raise _refuse("InvalidRequestContent", "Each volume is an object.")
        only_keys(volume, VOLUME_KEYS, "A volume")
        if volume.get("emptyDir") != {}:
            raise _refuse(
                "InvalidRequestContent",
                "Only an empty volume (emptyDir: {}) is built on this machine: Azure File shares "
                "and secrets are not.",
            )
        check(DOCKER_SAFE, plain_string(volume.get("name"), "A volume name", 40), "volume name")


def _check_ip(ip: Any) -> None:
    if not isinstance(ip, dict):
        raise _refuse("InvalidRequestContent", "The address of a group is an object.")
    only_keys(ip, IP_KEYS, "An address")
    if ip.get("type") != "Private":
        raise _refuse(
            "InvalidRequestContent",
            "A public address is not built on this machine: send type Private, and the ports stay "
            "on 127.0.0.1.",
        )
    for port in ip.get("ports") or []:
        if not isinstance(port, dict):
            raise _refuse("InvalidRequestContent", "Each port of the address is an object.")
        only_keys(port, PORT_KEYS, "A port")
        plain_int(port.get("port"), "A port number", 1, 65535)
        if port.get("protocol", "TCP") != "TCP":
            raise _refuse("InvalidRequestContent", "Only TCP ports are built on this machine.")


def container_ports(clean: dict[str, Any]) -> list[int]:
    """The container ports that need a host port on 127.0.0.1, in the order the group lists them."""
    ip = clean["properties"].get("ipAddress") or {}
    return [int(port["port"]) for port in ip.get("ports") or []]


def _clean_container(
    container: Any, settings: AzureContainersSettings
) -> tuple[dict[str, Any], dict[str, str]]:
    if not isinstance(container, dict):
        raise _refuse("InvalidRequestContent", "The container is an object.")
    only_keys(container, CONTAINER_KEYS, "The container")
    props = container.get("properties")
    if not isinstance(props, dict):
        raise _refuse("InvalidRequestContent", "The container needs a properties object.")
    only_keys(props, CONTAINER_PROPERTY_KEYS | NOT_BUILT_PROPERTY_KEYS, "The container")
    for key in NOT_BUILT_PROPERTY_KEYS:
        if key in props:
            raise _refuse("InvalidRequestContent", f"{key} is not built on this machine.")
    name = plain_string(container.get("name"), "The container name", 63)
    check(DOCKER_SAFE, name, "container name")
    props = drop_read_only(props, frozenset({"instanceView"}))
    _check_resources(props.get("resources"))
    env, secrets = _clean_env(props.get("environmentVariables") or [], settings)
    _check_mounts(props.get("volumeMounts") or [])
    clean = {"name": name, "properties": {**props, "environmentVariables": env}}
    return clean, secrets


def _check_resources(resources: Any) -> None:
    if not isinstance(resources, dict) or not isinstance(resources.get("requests"), dict):
        raise _refuse(
            "InvalidRequestContent",
            "The container needs resources with requests for cpu and memoryInGB.",
        )
    only_keys(resources, RESOURCE_KEYS, "The resources")
    requests = resources["requests"]
    only_keys(requests, AMOUNT_KEYS, "The requests")
    _amounts(requests)
    limits = resources.get("limits")
    if limits is not None:
        only_keys(limits, AMOUNT_KEYS, "The limits")
        _amounts(limits)
        if limits != requests:
            raise _refuse(
                "InvalidRequestContent",
                "Limits are not built on this machine: send the same values as the requests.",
            )


def _amounts(amounts: dict[str, Any]) -> None:
    plain_number(amounts.get("cpu"), "The cpu", 0.05, MAX_CPU)
    plain_number(amounts.get("memoryInGB"), "The memory in GB", 0.015625, MAX_MEMORY_GB)


def _clean_env(
    items: Any, settings: AzureContainersSettings
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    if not isinstance(items, list):
        raise _refuse("InvalidRequestContent", "The environment variables are a list.")
    clean: list[dict[str, Any]] = []
    secrets: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            raise _refuse("InvalidRequestContent", "Each environment variable is an object.")
        only_keys(item, ENV_KEYS, "An environment variable")
        name = plain_string(item.get("name"), "A variable name", 128)
        if "secureValue" in item and "value" in item:
            raise _refuse(
                "InvalidRequestContent", f"The variable {name} has both a value and a secure value."
            )
        if "secureValue" in item:
            secrets[name] = plain_string(item["secureValue"], "A secure value", 4096)
            clean.append({"name": name, SECURE: True})
        else:
            clean.append(
                {
                    "name": name,
                    "value": plain_string(item.get("value", ""), "A variable value", 4096),
                }
            )
    if len(secrets) > settings.cloud_azure_containers_max_secrets:
        raise _refuse(
            "QuotaExceeded",
            f"A group takes {settings.cloud_azure_containers_max_secrets} secure values at most.",
            409,
        )
    return clean, secrets


def _check_mounts(mounts: Any) -> None:
    if not isinstance(mounts, list):
        raise _refuse("InvalidRequestContent", "The volume mounts are a list.")
    for mount in mounts:
        if not isinstance(mount, dict):
            raise _refuse("InvalidRequestContent", "Each volume mount is an object.")
        only_keys(mount, MOUNT_KEYS, "A volume mount")
        if mount.get("readOnly"):
            raise _refuse(
                "InvalidRequestContent", "A read-only volume is not built on this machine."
            )


def plan_group(
    name: str,
    clean: dict[str, Any],
    secrets: dict[str, str],
    host_ports: dict[str, int],
    settings: AzureContainersSettings,
    limits: ContainerSettings,
) -> Plan:
    """Builds the driver's spec from a cleaned group. The driver's own limits (`limits`) check it,
    and their
    refusals come back as the cloud's code."""
    check(DOCKER_SAFE, name, "container group name")
    props = clean["properties"]
    container = props["containers"][0]
    cprops = container["properties"]
    resources = cprops["resources"]
    memory_mb = round(float(resources["requests"]["memoryInGB"]) * 1024)
    env = _env_map(cprops.get("environmentVariables") or [], secrets)
    volumes, mounts = _volumes(name, props, cprops, settings.cloud_azure_containers_disk_mb)
    spec = ContainerSpec(
        name=name,
        image=plain_string(cprops.get("image"), "The image", 254),
        memory_mb=memory_mb,
        cpus=float(resources["requests"]["cpu"]),
        pids=settings.cloud_azure_containers_pids,
        disk_mb=settings.cloud_azure_containers_disk_mb,
        command=tuple(
            plain_string(word, "A command word", 4096) for word in cprops.get("command") or []
        ),
        env=env,
        ports={int(port): host_ports[str(port)] for port in container_ports(clean)},
        mounts=mounts,
    )
    _docker_checked(spec, limits)
    return Plan(spec=spec, volumes=volumes)


def _env_map(items: list[dict[str, Any]], secrets: dict[str, str]) -> dict[str, str]:
    env: dict[str, str] = {}
    for item in items:
        key = item["name"]
        if item.get(SECURE):
            if key not in secrets:
                raise Refused(
                    "InvalidRequestContent", f"The secure value of {key} is missing.", 400
                )
            env[key] = secrets[key]
        else:
            env[key] = item.get("value", "")
    return env


def _volumes(
    name: str, props: dict[str, Any], cprops: dict[str, Any], disk_mb: int
) -> tuple[dict[str, int], dict[str, str]]:
    """Volume names are the group's name and the volume's name, so each one is unique on this
    machine.

    Returns every volume of the group with its size, and the mounts of the container by volume name.
    """
    volumes: dict[str, int] = {}
    for volume in props.get("volumes") or []:
        short = f"{name}-{volume['name']}"
        check(DOCKER_SAFE, short, "volume name with the group name")
        volumes[short] = disk_mb
    mounts: dict[str, str] = {}
    for mount in cprops.get("volumeMounts") or []:
        short = f"{name}-{mount['name']}"
        if short not in volumes:
            raise Refused(
                "InvalidRequestContent", f"The volume {mount['name']} is not in this group.", 400
            )
        mounts[short] = mount["mountPath"]
    return volumes, mounts


def _docker_checked(spec: ContainerSpec, limits: ContainerSettings) -> None:
    try:
        check_spec(spec, limits)
    except ContainerError as error:
        raise Refused("InvalidRequestContent", error.message, 400) from None
