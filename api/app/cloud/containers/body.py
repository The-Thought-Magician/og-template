"""The body sent to Docker to create one container. Pure functions, so the limits are easy to read
and test."""

from __future__ import annotations

from typing import Any

from app.cloud.containers.spec import (
    LABEL,
    LABEL_CPUS,
    LABEL_DISK,
    LABEL_MEMORY,
    LABEL_NAME,
    LABEL_NETWORK,
    ContainerSpec,
    HealthCheck,
)

MIB = 1024 * 1024
NANO = 1_000_000_000
# Scratch space in memory. Tmpfs counts against the memory limit too.
TMP_OPTIONS = "rw,nosuid,nodev,size=64m,mode=1777"
LOG_OPTIONS = {"max-size": "10m", "max-file": "2"}


def container_labels(spec: ContainerSpec, network: str, owned: bool = True) -> dict[str, str]:
    """The labels that mark the container as ours and keep its limits for the totals.

    `owned` is False for a shared network: the container must not name it in a label, or a
    remove of this container would try to delete a network that other containers still use.
    """
    labels = {
        LABEL: "1",
        LABEL_NAME: spec.name,
        LABEL_MEMORY: str(spec.memory_mb),
        LABEL_CPUS: f"{spec.cpus:g}",
        LABEL_DISK: str(spec.disk_mb),
    }
    if owned:
        labels[LABEL_NETWORK] = network
    return labels


def container_body(
    spec: ContainerSpec, network: str, volumes: dict[str, str], labels: dict[str, str]
) -> dict[str, Any]:
    """`volumes` maps full Docker volume names to paths. Only named volumes are mounted, never host
    folders."""
    mem = spec.memory_mb * MIB
    host: dict[str, Any] = {
        "Memory": mem,
        "MemorySwap": mem,
        "NanoCpus": int(round(spec.cpus * NANO)),
        "PidsLimit": spec.pids,
        "Privileged": False,
        "CapDrop": ["ALL"],
        "SecurityOpt": ["no-new-privileges:true"],
        "NetworkMode": network,
        "RestartPolicy": {"Name": "no"},
        # The disk limit applies to the writable layer, which needs xfs with project quotas.
        "StorageOpt": {"size": f"{spec.disk_mb}M"},
        "Tmpfs": {"/tmp": TMP_OPTIONS},
        "PortBindings": {
            f"{port}/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(host_port)}]
            for port, host_port in spec.ports.items()
        },
        "Mounts": [
            {"Type": "volume", "Source": name, "Target": path, "ReadOnly": False}
            for name, path in volumes.items()
        ],
        "LogConfig": {"Type": "json-file", "Config": dict(LOG_OPTIONS)},
    }
    body: dict[str, Any] = {
        "Image": spec.image,
        "User": spec.user,
        "Env": [f"{key}={value}" for key, value in spec.env.items()],
        "Labels": labels,
        "ExposedPorts": {f"{port}/tcp": {} for port in spec.ports},
        "HostConfig": host,
    }
    if spec.command:
        body["Cmd"] = list(spec.command)
    if spec.health is not None:
        body["Healthcheck"] = health_body(spec.health)
    if spec.aliases:
        # The names other containers of the same app reach this one by, on this network only.
        body["NetworkingConfig"] = {"EndpointsConfig": {network: {"Aliases": list(spec.aliases)}}}
    return body


def health_body(check: HealthCheck) -> dict[str, Any]:
    """Docker's own health check: the command is run as CMD, and the times are in nanoseconds."""
    return {
        "Test": ["CMD", *check.command],
        "Interval": check.interval_s * NANO,
        "Timeout": check.timeout_s * NANO,
        "Retries": check.retries,
    }
