"""The cloud's JSON of a container instance, its container, its work requests and its shape.

Each function takes a stored row and gives the dict the cloud's own model has, in the cloud's names.
A field the machine does not have (a fault domain, a network bandwidth, a health check) is left out
rather than filled in, so a client never reads a value this machine did not keep.
"""

from __future__ import annotations

from typing import Any

from app.cloud.compute.oracle_containers_parse import MIN_GB, MIN_OCPUS, SHAPE
from app.cloud.compute.tables_oracle_containers import (
    CloudOciContainerInstance,
    CloudOciWorkRequest,
)
from app.cloud.containers import ContainerSettings
from app.cloud.topics.oracle_shape import stamp

# Shown as the default memory per OCPU of the one shape, as the shape config uses it.
DEFAULT_GB_PER_OCPU = 2.0


def _security(raw: dict[str, Any]) -> dict[str, Any]:
    """The security context with its type, as Oracle's SDK reads it. LINUX is the only kind."""
    return {"securityContextType": "LINUX", **raw}


def _tags(row: CloudOciContainerInstance) -> dict[str, Any]:
    return {"freeformTags": row.freeform_tags, "definedTags": row.defined_tags, "systemTags": {}}


def _times(row: Any) -> dict[str, str]:
    out = {"timeCreated": stamp(row.created_at), "timeUpdated": stamp(row.updated_at)}
    return out


def _volumes(row: CloudOciContainerInstance) -> list[dict[str, Any]]:
    return [
        {"name": v["name"], "volumeType": v["volumeType"], "backingStore": v["backingStore"]}
        for v in row.volumes
    ]


def instance_summary(row: CloudOciContainerInstance) -> dict[str, Any]:
    config = row.config
    body: dict[str, Any] = {
        "id": row.id,
        "displayName": row.display_name,
        "compartmentId": row.compartment_id,
        "availabilityDomain": row.availability_domain,
        "lifecycleState": row.lifecycle_state,
        "lifecycleDetails": row.lifecycle_details,
        "shape": row.shape,
        "shapeConfig": config["shapeConfig"],
        "containerCount": 1,
        "volumeCount": len(row.volumes),
        "gracefulShutdownTimeoutInSeconds": config["gracefulShutdownTimeoutInSeconds"],
        "containerRestartPolicy": config["containerRestartPolicy"],
        "securityContext": _security(config["securityContext"]),
        **_tags(row),
        **_times(row),
    }
    if row.time_terminated is not None:
        body["timeTerminated"] = stamp(row.time_terminated)
    return body


def instance(row: CloudOciContainerInstance) -> dict[str, Any]:
    """A ContainerInstance: the summary, with its volume, its one container and no network."""
    container = row.container
    body = instance_summary(row)
    body.update(
        {
            "tenantId": row.scope,
            "volumes": _volumes(row),
            "containers": [
                {"containerId": row.container_id, "displayName": container["displayName"]}
            ],
            "vnics": [],
            "imagePullSecrets": [],
        }
    )
    return body


def container(row: CloudOciContainerInstance) -> dict[str, Any]:
    """A Container: the one container of the instance, with its own details."""
    box = row.container
    body: dict[str, Any] = {
        "id": row.container_id,
        "displayName": box["displayName"],
        "compartmentId": row.compartment_id,
        "availabilityDomain": row.availability_domain,
        "lifecycleState": row.lifecycle_state,
        "lifecycleDetails": row.lifecycle_details,
        "containerInstanceId": row.id,
        "imageUrl": box["imageUrl"],
        "command": box["command"],
        "arguments": [],
        "environmentVariables": box["environmentVariables"],
        "volumeMounts": box["volumeMounts"],
        "healthChecks": [],
        "isResourcePrincipalDisabled": box["isResourcePrincipalDisabled"],
        "resourceConfig": box["resourceConfig"],
        "securityContext": _security(box["securityContext"]),
        "freeformTags": box["freeformTags"],
        "definedTags": box["definedTags"],
        "systemTags": {},
        **_times(row),
    }
    if row.time_terminated is not None:
        body["timeTerminated"] = stamp(row.time_terminated)
    return body


def container_summary(row: CloudOciContainerInstance) -> dict[str, Any]:
    full = container(row)
    keep = (
        "id",
        "displayName",
        "compartmentId",
        "freeformTags",
        "definedTags",
        "systemTags",
        "availabilityDomain",
        "lifecycleState",
        "lifecycleDetails",
        "timeCreated",
        "timeUpdated",
        "containerInstanceId",
        "resourceConfig",
        "imageUrl",
        "isResourcePrincipalDisabled",
        "securityContext",
    )
    return {key: full[key] for key in keep}


def work(row: CloudOciWorkRequest) -> dict[str, Any]:
    """A WorkRequest, or a WorkRequestSummary, which has the same fields."""
    body: dict[str, Any] = {
        "id": row.id,
        "operationType": row.operation,
        "status": row.status,
        "compartmentId": row.compartment_id,
        "resources": row.resources,
        "percentComplete": row.percent_complete,
        "timeAccepted": stamp(row.time_accepted),
    }
    if row.time_started is not None:
        body["timeStarted"] = stamp(row.time_started)
    if row.time_finished is not None:
        body["timeFinished"] = stamp(row.time_finished)
    return body


def shape(driver: ContainerSettings) -> dict[str, Any]:
    """The one shape, with the limits this machine gives it."""
    return {
        "name": SHAPE,
        "processorDescription": "One local Docker host",
        "ocpuOptions": {"min": MIN_OCPUS, "max": driver.container_max_cpus},
        "memoryOptions": {
            "minInGBs": MIN_GB,
            "maxInGBs": driver.container_max_memory_mb / 1024,
            "defaultPerOcpuInGBs": DEFAULT_GB_PER_OCPU,
        },
    }
