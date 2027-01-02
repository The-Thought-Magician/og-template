"""What a container may be, checked before anything is sent to Docker.

Input from a client is never put into a URL, a shell line or a file path without passing these
checks first.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.cloud.containers.errors import ContainerError, ContainerRefused
from app.cloud.containers.settings_containers import ContainerSettings

# Every container, network and volume we make carries this label set to "1". We touch nothing
# without it.
# A virtual machine's box stays up until it is stopped, as a VM does: this command keeps it running
# whatever the image's own command does.
MACHINE_COMMAND: tuple[str, ...] = ("tail", "-f", "/dev/null")
LABEL = "app.ourcloud.managed"
LABEL_NAME = "app.ourcloud.name"
LABEL_MEMORY = "app.ourcloud.memory_mb"
LABEL_CPUS = "app.ourcloud.cpus"
LABEL_DISK = "app.ourcloud.disk_mb"
LABEL_NETWORK = "app.ourcloud.network"

DEFAULT_USER = "65532:65532"
MAX_COMMAND_BYTES = 16 * 1024
MAX_ENV_VALUE = 4096
MAX_PORTS = 8
MAX_MOUNTS = 4
MAX_ENV = 64
MAX_AFTER = 8

# The patterns are used with fullmatch, so a trailing newline cannot slip through.
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
IMAGE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,254}")
ENV_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
USER_RE = re.compile(r"[A-Za-z0-9_.-]{1,32}(:[A-Za-z0-9_.-]{1,32})?")
PATH_RE = re.compile(r"/[A-Za-z0-9._/-]{0,254}")
RESERVED_PATHS = frozenset({"/", "/proc", "/sys", "/dev", "/run", "/var/run"})


@dataclass(frozen=True)
class ContainerSpec:
    """One container. Every number is a limit, and each one is checked against the settings."""

    name: str
    image: str
    memory_mb: int
    cpus: float
    pids: int
    disk_mb: int
    command: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    # Container port -> host port, always bound to 127.0.0.1.
    ports: dict[int, int] = field(default_factory=dict)
    # Our volume's short name -> absolute path inside the container. Host folders are never mounted.
    mounts: dict[str, str] = field(default_factory=dict)
    user: str = DEFAULT_USER
    # A network of ours made by network_create, shared by one app's containers. Empty gives the
    # container its own.
    network: str = ""
    # Short names of containers that must be running, and healthy when they have a check, before
    # this one starts.
    after: tuple[str, ...] = ()
    # Short names the other containers on the same network reach this one by, such as a recipe's
    # service name.
    aliases: tuple[str, ...] = ()
    health: HealthCheck | None = None


@dataclass(frozen=True)
class HealthCheck:
    """A command run inside the container on a timer. The container is healthy while the command
    exits 0."""

    command: tuple[str, ...]
    interval_s: int = 30
    timeout_s: int = 5
    retries: int = 3


def check_name(name: str) -> None:
    """Short names are used to build Docker names, so they stay plain."""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ContainerError(
            "A name is 1 to 40 lower-case letters, digits or dashes, starting with a letter or "
            "digit."
        )


def check_ref(ref: str) -> None:
    """A container is given by its ID or by its full name, and both go into a URL path."""
    if not isinstance(ref, str) or not REF_RE.fullmatch(ref):
        raise ContainerError("That container name or number is not in a form this machine accepts.")


def check_image(image: str) -> None:
    """An image reference such as `postgres:16` or a digest. It never starts with a dash."""
    if not isinstance(image, str) or not IMAGE_RE.fullmatch(image):
        raise ContainerError("The image name has characters that are not allowed.")


def check_range(value: float, low: float, high: float, what: str) -> None:
    """Limits are checked as numbers, so a bad value is refused before Docker sees it."""
    if not low <= value <= high:
        raise ContainerError(f"The {what} must be from {low:g} to {high:g}.")


def check_command(command: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """A command is a list of words, never one shell line."""
    items = tuple(command)
    if not items or len(items) > 64:
        raise ContainerError("A command is a list of 1 to 64 words.")
    if any(not isinstance(c, str) or "\x00" in c or len(c) > 4096 for c in items):
        raise ContainerError(
            "Each word of a command is text of 4 KB at most, with no NUL character."
        )
    if sum(len(c) for c in items) > MAX_COMMAND_BYTES:
        raise ContainerError("A command is 16 KB at most in all.")
    return items


def check_exec_env(env: Mapping[str, str] | None) -> dict[str, str]:
    """The variables of one command. They travel in the request body, never in the command's words,
    so a password given here is not in the process list of the host or the container."""
    items = dict(env or {})
    _check_env(items)
    return items


def check_spec(spec: ContainerSpec, s: ContainerSettings) -> None:
    """Raise the first thing wrong with the spec. Each refusal is one plain sentence."""
    check_name(spec.name)
    check_image(spec.image)
    check_range(spec.memory_mb, 16, s.container_max_memory_mb, "memory in MB")
    check_range(spec.cpus, 0.05, s.container_max_cpus, "CPU count")
    check_range(spec.pids, 8, s.container_max_pids, "process count")
    check_range(spec.disk_mb, 64, s.container_max_disk_mb, "disk in MB")
    if spec.command:
        check_command(spec.command)
    _check_env(spec.env)
    _check_ports(spec.ports, s)
    _check_mounts(spec.mounts)
    check_user(spec.user)
    if spec.network:
        check_name(spec.network)
    check_after(spec.after, spec.name)
    check_aliases(spec.aliases)
    if spec.health is not None:
        check_health(spec.health)


def check_aliases(aliases: tuple[str, ...]) -> None:
    """Each alias is a short name, given once. Docker resolves aliases on the container's own
    network only."""
    for alias in aliases:
        check_name(alias)
    if len(set(aliases)) != len(aliases):
        raise ContainerError("A network alias is given once.")


def check_after(after: tuple[str, ...], own: str) -> None:
    """The containers a container waits for. Each is a short name, used once, and never itself."""
    if len(after) > MAX_AFTER:
        raise ContainerError(f"A container waits for {MAX_AFTER} others at most.")
    for short in after:
        check_name(short)
        if short == own:
            raise ContainerError("A container cannot wait for itself.")
    if len(set(after)) != len(after):
        raise ContainerError("A container waits for each other container once.")


def check_health(check: HealthCheck) -> None:
    """A health check is a command and three numbers, all inside the limits, with the time limit
    below the interval."""
    check_command(check.command)
    check_range(check.interval_s, 1, 300, "health check interval in seconds")
    check_range(check.timeout_s, 1, 60, "health check time limit in seconds")
    check_range(check.retries, 1, 10, "health check retries")
    if check.timeout_s >= check.interval_s:
        raise ContainerError("The health check time limit must be shorter than its interval.")


def check_user(user: str) -> None:
    """A container never runs as root: root by name or by number is refused."""
    if not isinstance(user, str) or not USER_RE.fullmatch(user):
        raise ContainerError("The user is a name or a number, such as 65532:65532.")
    if user.split(":")[0].lower() in ("0", "root"):
        raise ContainerRefused("A container may not run as root.")


def _check_env(env: dict[str, str]) -> None:
    if len(env) > MAX_ENV:
        raise ContainerError(f"A container takes {MAX_ENV} variables at most.")
    for key, value in env.items():
        if not ENV_KEY_RE.fullmatch(key):
            raise ContainerError(
                "A variable name is letters, digits and underscores, not starting with a digit."
            )
        if not isinstance(value, str) or "\x00" in value or len(value) > MAX_ENV_VALUE:
            raise ContainerError("A variable value is text of 4 KB at most, with no NUL character.")


def _check_ports(ports: dict[int, int], s: ContainerSettings) -> None:
    if len(ports) > MAX_PORTS:
        raise ContainerError(f"A container takes {MAX_PORTS} ports at most.")
    used: set[int] = set()
    for port, host in ports.items():
        check_range(port, 1, 65535, "container port number")
        check_range(host, s.container_port_min, s.container_port_max, "host port on 127.0.0.1")
        if host in used:
            raise ContainerError("Two ports of one container cannot use the same host port.")
        used.add(host)


def _check_mounts(mounts: dict[str, str]) -> None:
    if len(mounts) > MAX_MOUNTS:
        raise ContainerError(f"A container takes {MAX_MOUNTS} volumes at most.")
    paths: set[str] = set()
    for volume, path in mounts.items():
        check_name(volume)
        if not PATH_RE.fullmatch(path) or ".." in path.split("/") or "//" in path:
            raise ContainerError(
                "A volume path is an absolute path of letters, digits, dots, dashes and slashes."
            )
        if path in RESERVED_PATHS or path in paths:
            raise ContainerError("A volume path cannot be a system folder, or be used twice.")
        paths.add(path)
