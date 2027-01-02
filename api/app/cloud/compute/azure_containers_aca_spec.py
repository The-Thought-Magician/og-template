"""What a Container App may be on this machine, checked before anything reaches the driver.

One app is one container with one replica, on this machine. Several containers or replicas, public
ingress,
revisions that run side by side, scaling rules, volumes that are not empty, registries, Dapr and
identities are
not built here, so each is refused with the cloud's code and a plain sentence.
"""

import re
from typing import Any

from app.cloud.call import Refused
from app.cloud.compute.azure_containers_arm import (
    DOCKER_SAFE,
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

SECRET = "secret"
SECRET_REF = "secretRef"
MEMORY = re.compile(r"(\d+(?:\.\d+)?)(Gi|Mi)")
TOP_KEYS = frozenset({"location", "tags", "properties", "kind"})
TOP_READ_ONLY = frozenset({"id", "name", "type", "systemData"})
PROPERTY_KEYS = frozenset(
    {"environmentId", "managedEnvironmentId", "workloadProfileName", "configuration", "template"}
)
PROPERTY_READ_ONLY = frozenset(
    {
        "provisioningState",
        "runningStatus",
        "latestRevisionName",
        "latestReadyRevisionName",
        "latestRevisionFqdn",
        "customDomainVerificationId",
        "outboundIPAddresses",
        "eventStreamEndpoint",
    }
)
CONFIGURATION_KEYS = frozenset({"secrets", "activeRevisionsMode", "ingress"})
INGRESS_KEYS = frozenset({"external", "targetPort", "transport", "fqdn"})
TEMPLATE_KEYS = frozenset({"revisionSuffix", "containers", "scale", "volumes"})
CONTAINER_KEYS = frozenset({"name", "image", "command", "args", "env", "resources", "volumeMounts"})
ENV_KEYS = frozenset({"name", "value", "secretRef"})
MOUNT_KEYS = frozenset({"volumeName", "mountPath"})
VOLUME_KEYS = frozenset({"name", "storageType"})
SCALE_KEYS = frozenset({"minReplicas", "maxReplicas"})
MAX_CPU = 4.0
SUFFIX = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,56}[a-z0-9])?")


def _refuse(code: str, message: str, status: int = 400) -> Refused:
    return Refused(code, message, status)


def clean_app(
    body: dict[str, Any], settings: AzureContainersSettings
) -> tuple[dict[str, Any], dict[str, str]]:
    """Checks the shape of an app, drops read-only fields, and takes the secret values out.

    Returns the cleaned body, where each secret is `{"name": ...}` and each secret reference is
    kept, and the map
    of secret values by name.
    """
    only_keys(body, TOP_KEYS | TOP_READ_ONLY, "A container app")
    body = drop_read_only(body, TOP_READ_ONLY)
    for key in ("kind", "identity", "extendedLocation", "managedBy"):
        if body.get(key) not in (None, ""):
            raise _refuse("InvalidRequestContent", f"{key} is not built on this machine.")
    props = body.get("properties")
    if not isinstance(props, dict):
        raise _refuse("InvalidRequestContent", "A container app needs a properties object.")
    only_keys(props, PROPERTY_KEYS | PROPERTY_READ_ONLY, "The properties of a container app")
    props = drop_read_only(props, PROPERTY_READ_ONLY)
    if props.get("workloadProfileName") not in (None, "", "Consumption"):
        raise _refuse(
            "InvalidRequestContent",
            "Only the Consumption workload profile is built on this machine.",
        )
    configuration, secrets = _clean_configuration(props.get("configuration") or {}, settings)
    template = _clean_template(props.get("template"), settings)
    _check_references(template, secrets)
    clean_props = {
        key: value for key, value in props.items() if key not in ("configuration", "template")
    }
    clean_props["configuration"] = configuration
    clean_props["template"] = template
    location = plain_string(body.get("location"), "The location", 64)
    clean = {"location": location, "tags": tags_of(body.get("tags")), "properties": clean_props}
    return clean, secrets


def _clean_configuration(
    config: Any, settings: AzureContainersSettings
) -> tuple[dict[str, Any], dict[str, str]]:
    if not isinstance(config, dict):
        raise _refuse("InvalidRequestContent", "The configuration is an object.")
    only_keys(config, CONFIGURATION_KEYS, "The configuration of a container app")
    mode = config.get("activeRevisionsMode", "Single")
    if mode != "Single":
        raise _refuse(
            "InvalidRequestContent",
            "Only one active revision (activeRevisionsMode Single) is built on this machine.",
        )
    secrets: dict[str, str] = {}
    clean_secrets: list[dict[str, str | bool]] = []
    for item in config.get("secrets") or []:
        if not isinstance(item, dict):
            raise _refuse("InvalidRequestContent", "Each secret is an object.")
        only_keys(item, frozenset({"name", "value"}), "A secret")
        name = plain_string(item.get("name"), "A secret name", 64)
        check(DOCKER_SAFE, name, "secret name")
        secrets[name] = plain_string(item.get("value"), "A secret value", 4096)
        clean_secrets.append({"name": name, SECRET: True})
    if len(secrets) > settings.cloud_azure_containers_max_secrets:
        raise _refuse(
            "QuotaExceeded",
            f"An app takes {settings.cloud_azure_containers_max_secrets} secrets at most.",
            409,
        )
    ingress = _clean_ingress(config.get("ingress"))
    clean: dict[str, Any] = {"activeRevisionsMode": "Single", "secrets": clean_secrets}
    if ingress is not None:
        clean["ingress"] = ingress
    return clean, secrets


def _clean_ingress(ingress: Any) -> dict[str, Any] | None:
    if ingress is None:
        return None
    if not isinstance(ingress, dict):
        raise _refuse("InvalidRequestContent", "The ingress is an object.")
    only_keys(ingress, INGRESS_KEYS, "The ingress")
    if ingress.get("external", False) is not False:
        raise _refuse(
            "InvalidRequestContent",
            "Public ingress is not built on this machine: the port is on 127.0.0.1 only, so send "
            "external false.",
        )
    if ingress.get("transport", "auto") not in ("auto", "http"):
        raise _refuse(
            "InvalidRequestContent", "Only the auto and http transports are built on this machine."
        )
    plain_int(ingress.get("targetPort"), "The target port", 1, 65535)
    return {
        "external": False,
        "targetPort": ingress["targetPort"],
        "transport": ingress.get("transport", "auto"),
    }


def _clean_template(template: Any, settings: AzureContainersSettings) -> dict[str, Any]:
    if not isinstance(template, dict):
        raise _refuse("InvalidRequestContent", "The template of a container app is an object.")
    only_keys(template, TEMPLATE_KEYS, "The template")
    containers = template.get("containers")
    if not isinstance(containers, list) or len(containers) != 1:
        raise _refuse(
            "InvalidRequestContent",
            "A container app here has exactly one container: several containers in one app are not "
            "built on this machine.",
        )
    volumes = _clean_volumes(template.get("volumes") or [])
    clean = {
        "containers": [_clean_container(containers[0])],
        "scale": _clean_scale(template.get("scale")),
    }
    if volumes:
        clean["volumes"] = volumes
    if "revisionSuffix" in template:
        suffix = plain_string(template["revisionSuffix"], "The revision suffix", 64)
        if not SUFFIX.fullmatch(suffix):
            raise _refuse(
                "InvalidRequestContent",
                "A revision suffix is lower-case letters, digits and dashes.",
            )
        clean["revisionSuffix"] = suffix
    return clean


def _clean_volumes(volumes: Any) -> list[dict[str, str]]:
    if not isinstance(volumes, list) or len(volumes) > 4:
        raise _refuse("InvalidRequestContent", "Volumes are a list of at most 4 items.")
    clean: list[dict[str, str]] = []
    for volume in volumes:
        if not isinstance(volume, dict):
            raise _refuse("InvalidRequestContent", "Each volume is an object.")
        only_keys(volume, VOLUME_KEYS, "A volume")
        if volume.get("storageType") != "EmptyDir":
            raise _refuse(
                "InvalidRequestContent", "Only an EmptyDir volume is built on this machine."
            )
        name = plain_string(volume.get("name"), "A volume name", 40)
        check(DOCKER_SAFE, name, "volume name")
        clean.append({"name": name, "storageType": "EmptyDir"})
    return clean


def _clean_scale(scale: Any) -> dict[str, int]:
    """A missing scale is one replica, which is what the app runs here. Scaling to zero and rules
    are not built."""
    if scale is None:
        return {"minReplicas": 1, "maxReplicas": 1}
    if not isinstance(scale, dict):
        raise _refuse("InvalidRequestContent", "The scale is an object.")
    only_keys(scale, SCALE_KEYS, "The scale")
    low = plain_int(scale.get("minReplicas", 1), "The minimum replicas", 0, 1)
    high = plain_int(scale.get("maxReplicas", 1), "The maximum replicas", 1, 1)
    return {"minReplicas": low, "maxReplicas": high}


def _clean_container(container: Any) -> dict[str, Any]:
    if not isinstance(container, dict):
        raise _refuse("InvalidRequestContent", "The container is an object.")
    only_keys(container, CONTAINER_KEYS, "The container")
    name = plain_string(container.get("name"), "The container name", 40)
    check(DOCKER_SAFE, name, "container name")
    image = plain_string(container.get("image"), "The image", 254)
    resources = container.get("resources")
    if not isinstance(resources, dict):
        raise _refuse("InvalidRequestContent", "The container needs resources with cpu and memory.")
    only_keys(resources, frozenset({"cpu", "memory"}), "The resources")
    plain_number(resources.get("cpu"), "The cpu", 0.05, MAX_CPU)
    _memory_mb(resources.get("memory"))
    env = [_clean_env(item) for item in container.get("env") or []]
    mounts = _clean_mounts(container.get("volumeMounts") or [])
    clean: dict[str, Any] = {
        "name": name,
        "image": image,
        "resources": resources,
        "env": env,
        "command": [
            plain_string(word, "A command word", 4096) for word in container.get("command") or []
        ],
        "args": [plain_string(word, "An argument", 4096) for word in container.get("args") or []],
    }
    if mounts:
        clean["volumeMounts"] = mounts
    return clean


def _memory_mb(text: Any) -> int:
    """Azure's memory text, such as 1Gi or 512Mi, in MB. Anything else is refused."""
    match = MEMORY.fullmatch(text) if isinstance(text, str) else None
    if match is None:
        raise _refuse(
            "InvalidRequestContent", 'The memory is a number with Gi or Mi, such as "1Gi".'
        )
    value = float(match.group(1)) * (1024 if match.group(2) == "Gi" else 1)
    return round(value)


def _clean_env(item: Any) -> dict[str, str]:
    if not isinstance(item, dict):
        raise _refuse("InvalidRequestContent", "Each environment variable is an object.")
    only_keys(item, ENV_KEYS, "An environment variable")
    name = plain_string(item.get("name"), "A variable name", 128)
    if "value" in item and "secretRef" in item:
        raise _refuse(
            "InvalidRequestContent", f"The variable {name} has both a value and a secret reference."
        )
    if "secretRef" in item:
        return {"name": name, SECRET_REF: plain_string(item["secretRef"], "A secret reference", 64)}
    return {"name": name, "value": plain_string(item.get("value", ""), "A variable value", 4096)}


def _clean_mounts(mounts: Any) -> list[dict[str, str]]:
    if not isinstance(mounts, list):
        raise _refuse("InvalidRequestContent", "The volume mounts are a list.")
    clean: list[dict[str, str]] = []
    for mount in mounts:
        if not isinstance(mount, dict):
            raise _refuse("InvalidRequestContent", "Each volume mount is an object.")
        only_keys(mount, MOUNT_KEYS, "A volume mount")
        clean.append(
            {
                "volumeName": plain_string(mount.get("volumeName"), "A volume name", 40),
                "mountPath": plain_string(mount.get("mountPath"), "A mount path", 254),
            }
        )
    return clean


def _check_references(template: dict[str, Any], secrets: dict[str, str]) -> None:
    """Every secret reference and every volume mount must point at something in the app."""
    volumes = {volume["name"] for volume in template.get("volumes", [])}
    for container in template["containers"]:
        for item in container["env"]:
            if SECRET_REF in item and item[SECRET_REF] not in secrets:
                raise _refuse(
                    "InvalidRequestContent", f"The secret {item[SECRET_REF]} is not in this app."
                )
        for mount in container.get("volumeMounts", []):
            if mount["volumeName"] not in volumes:
                raise _refuse(
                    "InvalidRequestContent", f"The volume {mount['volumeName']} is not in this app."
                )


def ingress_port(clean: dict[str, Any]) -> list[int]:
    """The one container port that needs a host port, when the app has ingress."""
    ingress = clean["properties"]["configuration"].get("ingress")
    return [int(ingress["targetPort"])] if ingress else []


def plan_app(
    name: str,
    clean: dict[str, Any],
    secrets: dict[str, str],
    host_ports: dict[str, int],
    settings: AzureContainersSettings,
    limits: ContainerSettings,
) -> Plan:
    """The driver's spec for the app's one container. The driver's own limits check it."""
    check(DOCKER_SAFE, name, "container app name")
    template = clean["properties"]["template"]
    container = template["containers"][0]
    env = {}
    for item in container["env"]:
        if SECRET_REF in item:
            env[item["name"]] = secrets[item[SECRET_REF]]
        else:
            env[item["name"]] = item["value"]
    volumes = {
        f"{name}-{volume['name']}": settings.cloud_azure_containers_disk_mb
        for volume in template.get("volumes", [])
    }
    mounts = {
        f"{name}-{mount['volumeName']}": mount["mountPath"]
        for mount in container.get("volumeMounts", [])
    }
    spec = ContainerSpec(
        name=name,
        image=container["image"],
        memory_mb=_memory_mb(container["resources"]["memory"]),
        cpus=float(container["resources"]["cpu"]),
        pids=settings.cloud_azure_containers_pids,
        disk_mb=settings.cloud_azure_containers_disk_mb,
        command=tuple(container["command"] + container["args"]),
        env=env,
        ports={port: host_ports[str(port)] for port in ingress_port(clean)},
        mounts=mounts,
    )
    try:
        check_spec(spec, limits)
    except ContainerError as error:
        raise _refuse("InvalidRequestContent", error.message) from None
    return Plan(spec=spec, volumes=volumes)
