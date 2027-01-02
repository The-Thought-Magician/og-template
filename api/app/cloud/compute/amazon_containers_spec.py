"""Task definitions and overrides, checked, and turned into the container driver's spec.

A task definition is kept as the checked body, so that it is sent back as it was made. Any field
this machine does not serve is refused by name when the definition is registered, never kept
and ignored. One task is one container, because each container has its own network here.
"""

from __future__ import annotations

from typing import Any

from app.cloud.call import Refused
from app.cloud.compute.amazon_containers_common import (
    ECS_NAME,
    Body,
    Params,
    refuse_fields,
    text_of,
)
from app.cloud.containers import ContainerError, ContainerSettings, ContainerSpec
from app.cloud.containers.spec import DEFAULT_USER

CPU_UNIT = 1024
DEFAULT_CPU_UNITS = 1024
DEFAULT_PIDS = 256
DEFAULT_DISK_MB = 1024
MAX_UNITS = 64 * CPU_UNIT
TASK_KEYS = frozenset(
    {
        "family",
        "containerDefinitions",
        "cpu",
        "memory",
        "networkMode",
        "requiresCompatibilities",
        "tags",
    }
)
CONTAINER_KEYS = frozenset(
    {
        "name",
        "image",
        "cpu",
        "memory",
        "memoryReservation",
        "portMappings",
        "essential",
        "command",
        "environment",
        "user",
        "logConfiguration",
    }
)
PORT_KEYS = frozenset({"containerPort", "hostPort", "protocol", "name"})
OVERRIDE_KEYS = frozenset({"containerOverrides", "cpu", "memory"})
CONTAINER_OVERRIDE_KEYS = frozenset(
    {"name", "command", "environment", "cpu", "memory", "memoryReservation"}
)
ENV_KEYS = frozenset({"name", "value"})


def _digits(value: Any, what: str, low: int, high: int) -> int:
    """A size as Amazon writes it: a string of digits, such as "1024"."""
    if not isinstance(value, str) or not value.isdigit() or not low <= int(value) <= high:
        raise Refused(
            "InvalidParameterException", f"The {what} must be a number from {low} to {high}."
        )
    return int(value)


def _int(item: dict[str, Any], key: str, low: int, high: int, what: str) -> int | None:
    value = item.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Refused(
            "InvalidParameterException", f"The {what} must be a whole number from {low} to {high}."
        )
    return value


def _only(item: Any, allowed: frozenset[str], where: str) -> dict[str, Any]:
    """A nested object with only the fields this machine serves."""
    if not isinstance(item, dict):
        raise Refused("InvalidParameterException", f"{where} must be an object.")
    refuse_fields(item, allowed)
    return item


def _env(items: Any, where: str) -> dict[str, str]:
    env: dict[str, str] = {}
    if items is None:
        return env
    if not isinstance(items, list) or len(items) > 64:
        raise Refused(
            "InvalidParameterException", f"{where} must be a list of at most 64 variables."
        )
    for item in items:
        pair = _only(item, ENV_KEYS, f"A variable in {where}")
        name, value = pair.get("name"), pair.get("value", "")
        if not isinstance(name, str) or not isinstance(value, str):
            raise Refused(
                "InvalidParameterException",
                f"A variable in {where} needs a name and a value of text.",
            )
        env[name] = value
    return env


def _command(items: Any, where: str) -> list[str] | None:
    if items is None or items == []:
        return None
    if (
        not isinstance(items, list)
        or not 1 <= len(items) <= 64
        or not all(isinstance(c, str) for c in items)
    ):
        raise Refused("InvalidParameterException", f"{where} must be a list of 1 to 64 words.")
    return list(items)


def _ports(items: Any) -> list[dict[str, Any]]:
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > 8:
        raise Refused(
            "InvalidParameterException", "portMappings must be a list of at most 8 ports."
        )
    out: list[dict[str, Any]] = []
    for item in items:
        port = _only(item, PORT_KEYS, "A port mapping")
        container = _int(port, "containerPort", 1, 65535, "container port")
        if container is None:
            raise Refused("InvalidParameterException", "A port mapping needs a containerPort.")
        host = _int(port, "hostPort", 0, 65535, "host port") or 0
        protocol = port.get("protocol", "tcp")
        if protocol != "tcp":
            raise Refused(
                "UnsupportedFeatureException", "Only tcp ports are served on this machine."
            )
        out.append({"containerPort": container, "hostPort": host})
    return out


def check_container(item: Any) -> Body:
    """One container definition, with only the fields this machine serves, and the defaults left
    out."""
    box = _only(item, CONTAINER_KEYS, "A container definition")
    name = text_of(box, "name", 1, 255, required=True) or ""
    if not ECS_NAME.fullmatch(name):
        raise Refused(
            "InvalidParameterException",
            "A container name is letters, digits, dashes and underscores.",
        )
    image = text_of(box, "image", 1, 255, required=True) or ""
    if box.get("essential", True) is not True:
        raise Refused(
            "UnsupportedFeatureException",
            "A task here has one container, and it is always essential.",
        )
    out: Body = {"name": name, "image": image}
    cpu = _int(box, "cpu", 0, MAX_UNITS, "container CPU units")
    memory = _int(box, "memory", 4, 1048576, "container memory in MB")
    reserve = _int(box, "memoryReservation", 4, 1048576, "container memory reservation in MB")
    if cpu:
        out["cpu"] = cpu
    if memory or reserve:
        out["memory"] = memory or reserve
    ports = _ports(box.get("portMappings"))
    if ports:
        out["portMappings"] = ports
    command = _command(box.get("command"), "command")
    if command:
        out["command"] = command
    env = _env(box.get("environment"), "environment")
    if env:
        out["environment"] = env
    user = text_of(box, "user", 1, 64)
    if user:
        out["user"] = user
    _log(box.get("logConfiguration"), out)
    return out


def _log(config: Any, out: Body) -> None:
    """Only the log driver this machine writes, with no options; the logs are read with the driver's
    logs call."""
    if config is None or config == {}:
        return
    box = _only(config, frozenset({"logDriver", "options"}), "logConfiguration")
    if box.get("logDriver") != "json-file" or box.get("options"):
        raise Refused(
            "UnsupportedFeatureException",
            "Only the json-file log driver, with no options, is served on this machine.",
        )
    out["logConfiguration"] = {"logDriver": "json-file"}


def check_definition(params: Params) -> Body:
    """A whole task definition, checked. One container, bridge networking, no volumes, no roles."""
    family = text_of(params, "family", 1, 255, required=True) or ""
    if not ECS_NAME.fullmatch(family):
        raise Refused(
            "InvalidParameterException", "A family is letters, digits, dashes and underscores."
        )
    refuse_fields(params, TASK_KEYS)
    network = params.get("networkMode", "bridge")
    if network != "bridge":
        raise Refused(
            "UnsupportedFeatureException",
            "Only bridge networking is served on this machine: each container gets its own "
            "network.",
        )
    compat = params.get("requiresCompatibilities") or ["EC2"]
    if compat != ["EC2"]:
        raise Refused(
            "UnsupportedFeatureException", "Only the EC2 launch type is served on this machine."
        )
    containers = params.get("containerDefinitions")
    if not isinstance(containers, list) or not containers:
        raise Refused(
            "InvalidParameterException", "A task definition needs one container definition."
        )
    if len(containers) > 1:
        raise Refused(
            "UnsupportedFeatureException",
            "Only one container per task is served on this machine: each container here "
            "has its own network.",
        )
    out: Body = {
        "family": family,
        "containerDefinitions": [check_container(containers[0])],
        "networkMode": "bridge",
    }
    out["requiresCompatibilities"] = ["EC2"]
    cpu = params.get("cpu")
    if cpu is not None:
        out["cpu"] = str(_digits(cpu, "task CPU units", 1, MAX_UNITS))
    memory = params.get("memory")
    if memory is not None:
        out["memory"] = str(_digits(memory, "task memory in MB", 4, 1048576))
    return out


def check_overrides(raw: Any, body: Body) -> Body:
    """The overrides of one run: a command, variables, CPU and memory for the one container."""
    if raw is None:
        return {}
    box = _only(raw, OVERRIDE_KEYS, "overrides")
    out: Body = {}
    if box.get("cpu") is not None:
        out["cpu"] = str(_digits(box["cpu"], "task CPU units", 1, MAX_UNITS))
    if box.get("memory") is not None:
        out["memory"] = str(_digits(box["memory"], "task memory in MB", 4, 1048576))
    items = box.get("containerOverrides") or []
    if not isinstance(items, list) or len(items) > 1:
        raise Refused(
            "InvalidParameterException", "containerOverrides holds the one container of the task."
        )
    if items:
        one = _only(items[0], CONTAINER_OVERRIDE_KEYS, "A container override")
        name = body["containerDefinitions"][0]["name"]
        if one.get("name", name) != name:
            raise Refused(
                "InvalidParameterException",
                "A container override names a container this task does not have.",
            )
        entry: Body = {"name": name}
        command = _command(one.get("command"), "command")
        if command:
            entry["command"] = command
        env = _env(one.get("environment"), "environment")
        if env:
            entry["environment"] = env
        for key in ("cpu", "memory", "memoryReservation"):
            value = _int(one, key, 0 if key == "cpu" else 4, 1048576, key)
            if value:
                entry[key] = value
        out["containerOverrides"] = [entry]
    return out


def pick_port(used: set[int], settings: ContainerSettings) -> int:
    """The first host port of the range that no running task of ours holds."""
    for port in range(settings.container_port_min, settings.container_port_max + 1):
        if port not in used:
            return port
    raise ContainerError(
        "No host port is free in this machine's range, so the task cannot get one."
    )


def task_limits(body: Body, overrides: Body) -> tuple[int, int]:
    """(memory in MB, CPU units) of the task. The task level wins, then the container's own
    numbers."""
    container = body["containerDefinitions"][0]
    one = (overrides.get("containerOverrides") or [{}])[0]
    memory = (
        overrides.get("memory")
        or body.get("memory")
        or one.get("memory")
        or container.get("memory")
    )
    if memory is None:
        raise Refused(
            "InvalidParameterException",
            "A container needs a memory size: set memory on the task or the container.",
        )
    cpu = (
        overrides.get("cpu")
        or body.get("cpu")
        or one.get("cpu")
        or container.get("cpu")
        or DEFAULT_CPU_UNITS
    )
    return int(memory), int(cpu)


def spec_for(
    task_id: str, body: Body, overrides: Body, used: set[int], settings: ContainerSettings
) -> tuple[ContainerSpec, list[dict[str, int]]]:
    """The driver's spec for one task, and its ports as {containerPort, hostPort}. `used` gets the
    new ports."""
    container = body["containerDefinitions"][0]
    one = (overrides.get("containerOverrides") or [{}])[0]
    memory, cpu_units = task_limits(body, overrides)
    env = dict(container.get("environment") or {})
    env.update(one.get("environment") or {})
    command = tuple(one.get("command") or container.get("command") or ())
    ports: dict[int, int] = {}
    shown: list[dict[str, int]] = []
    for mapping in container.get("portMappings") or []:
        host = mapping["hostPort"] or pick_port(used, settings)
        if host in used:
            raise ContainerError("That host port is already in use by a task of ours.")
        used.add(host)
        ports[mapping["containerPort"]] = host
        shown.append({"containerPort": mapping["containerPort"], "hostPort": host})
    spec = ContainerSpec(
        name=task_id,
        image=container["image"],
        memory_mb=memory,
        cpus=cpu_units / CPU_UNIT,
        pids=min(DEFAULT_PIDS, settings.container_max_pids),
        disk_mb=min(DEFAULT_DISK_MB, settings.container_max_disk_mb),
        command=command,
        env=env,
        ports=ports,
        user=container.get("user") or DEFAULT_USER,
    )
    return spec, shown
