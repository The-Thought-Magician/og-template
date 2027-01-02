"""The container driver's part of a container instance: making, starting, stopping and removing its
box.

The driver's own checks decide what a box may be (its limits, its names, its totals). A refused spec
raises ContainerRefused, and the caller answers with the sentence; a Docker failure raises
ContainerError,
and the caller marks the instance FAILED with the sentence. Volumes made for a failed box are
removed
again, so nothing is left behind that no row points to.
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any

from app.cloud.compute.oracle_containers_parse import spec_for
from app.cloud.compute.settings_oracle_containers import OracleContainersSettings
from app.cloud.compute.tables_oracle_containers import CloudOciContainerInstance
from app.cloud.containers import ContainerDriver, ContainerError, ContainerRefused
from app.cloud.containers.spec import check_spec


def base_name(ident: str) -> str:
    """The driver's short name of an instance: a slice of its id, so no text of the cloud reaches
    Docker."""
    return "ci-" + ident.rsplit(".", 1)[-1][:20]


def _with_short_names(row: CloudOciContainerInstance) -> list[dict[str, Any]]:
    base = base_name(row.id)
    return [{**v, "short": f"{base}-v{n}"} for n, v in enumerate(row.volumes)]


async def _drop(box: ContainerDriver, names: list[str]) -> None:
    for name in names:
        with suppress(ContainerError):
            await box.volume_remove(name)


async def make(
    box: ContainerDriver, row: CloudOciContainerInstance, settings: OracleContainersSettings
) -> str:
    """Makes the volumes and the box of a new instance, and returns the box's docker id.

    Raises ContainerRefused when a limit is passed, and ContainerError when Docker fails. In both
    cases the volumes made here are removed first.
    """
    row.volumes = _with_short_names(row)
    short = {v["name"]: v["short"] for v in row.volumes}
    spec = spec_for(base_name(row.id), row.container, row.config, short, settings)
    try:
        check_spec(spec, box.settings)
    except ContainerError as error:
        raise ContainerRefused(error.message) from None
    made: list[str] = []
    try:
        for name in short.values():
            await box.volume_create(name, settings.oracle_containers_volume_mb)
            made.append(name)
        started = await box.run(spec)
    except ContainerError:
        await _drop(box, made)
        row.volumes = []
        raise
    return started.id


async def start(box: ContainerDriver, row: CloudOciContainerInstance) -> str | None:
    """Starts a stopped box. Returns the plain sentence of a failure, or None."""
    try:
        await box.start(row.driver_ref or "")
    except ContainerError as error:
        return error.message
    return None


async def stop(box: ContainerDriver, row: CloudOciContainerInstance, grace_s: int) -> str | None:
    """Stops a running box, waiting `grace_s` seconds before the kill. Returns a failure's sentence,
    or None."""
    try:
        await box.stop(row.driver_ref or "", grace_s)
    except ContainerError as error:
        return error.message
    return None


async def remove(box: ContainerDriver, row: CloudOciContainerInstance) -> str | None:
    """Removes the box and then its volumes. A box never made has nothing to remove."""
    try:
        if row.driver_ref:
            await box.remove(row.driver_ref)
        for volume in row.volumes:
            await box.volume_remove(volume["short"])
    except ContainerError as error:
        return error.message
    return None
