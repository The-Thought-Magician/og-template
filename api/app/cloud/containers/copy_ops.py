"""Copies files into and out of a container, and into and out of a volume, through Docker's archive
calls.

A volume has no archive call of its own, so it is reached through a stopped helper container that
mounts it.
The helper is made and removed by this module, and it never runs.
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from app.cloud.containers import copying
from app.cloud.containers.client import DockerClient, require_on
from app.cloud.containers.copying import MIB
from app.cloud.containers.errors import ContainerError, ContainerRefused
from app.cloud.containers.settings_containers import ContainerSettings
from app.cloud.containers.spec import (
    DEFAULT_USER,
    LABEL_DISK,
    ContainerSpec,
    check_image,
    check_name,
    check_spec,
)

if TYPE_CHECKING:
    from app.cloud.containers.driver import Started

ARCHIVE_SECONDS = 300.0
# Where the helper container mounts the volume it is copying to or from.
HELPER_PATH = "/volume"
MISSING_FOLDER = "That folder is not in the container: make it first."
MISSING_PATH = "That file or folder is not in the container."
NO_HELPER = (
    "Writing a file into a volume needs CONTAINER_HELPER_IMAGE set to an image already on this "
    "machine."
)
TAR = {"Content-Type": "application/x-tar"}


class CopyOps:
    """The copy calls. The driver class inherits them, so they share its settings, socket and
    ownership checks."""

    settings: ContainerSettings
    client: DockerClient

    if TYPE_CHECKING:

        async def _own(self, ref: str) -> dict[str, Any]: ...
        async def _own_volume(self, full: str) -> dict[str, Any]: ...
        async def _make(self, spec: ContainerSpec, *, start: bool) -> Started: ...
        async def remove(self, ref: str) -> None: ...

    async def copy_in(self, ref: str, source: str, dest: str) -> None:
        """Copies a file or folder from the files folder into the container. `dest` is the full new
        path in the container."""
        require_on(self.settings)
        box_path = copying.container_path(dest)
        src = copying.host_source(source, self.settings)
        parent, _, name = box_path.rpartition("/")
        box = await self._own(ref)
        owner = copying.owner_of(str((box.get("Config") or {}).get("User") or ""))
        data, _ = copying.tar_host(src, name, (), owner, self._cap())
        await self.client.send(
            "copy the files in",
            "PUT",
            f"/containers/{box['Id']}/archive",
            params={"path": parent or "/"},
            content=data,
            headers=TAR,
            expect=(200,),
            missing=MISSING_FOLDER,
            wait_s=ARCHIVE_SECONDS,
        )

    async def copy_out(self, ref: str, source: str, dest: str) -> None:
        """Copies a file or folder out of the container into the files folder. `dest` must be a new
        name there."""
        require_on(self.settings)
        box_path = copying.container_path(source)
        target = copying.host_dest(dest, self.settings)
        box = await self._own(ref)
        data = await self.client.get_capped(
            "copy the files out",
            f"/containers/{box['Id']}/archive",
            cap=self._cap(),
            too_big=copying.too_big(self._cap()),
            params={"path": box_path},
            missing=MISSING_PATH,
            wait_s=ARCHIVE_SECONDS,
        )
        copying.unpack(data, target)

    async def volume_copy_in(self, volume: str, source: str, dest: str, image: str) -> None:
        """Copies a file or folder into a volume, at `dest` inside it. The copy must fit the
        volume's declared size."""
        require_on(self.settings)
        check_name(volume)
        check_image(image)
        rel = copying.volume_path(dest)
        src = copying.host_source(source, self.settings)
        vol = await self._own_volume(self.settings.container_name_prefix + volume)
        owner = copying.owner_of(DEFAULT_USER)
        *folders, name = rel.split("/")
        data, used = copying.tar_host(src, name, tuple(folders), owner, self._cap())
        self._check_volume_size(vol, used)
        async with self._helper(volume, image) as helper:
            await self.client.send(
                "copy the files into the volume",
                "PUT",
                f"/containers/{helper}/archive",
                params={"path": HELPER_PATH},
                content=data,
                headers=TAR,
                expect=(200,),
                wait_s=ARCHIVE_SECONDS,
            )

    async def volume_copy_out(self, volume: str, source: str, dest: str, image: str) -> None:
        """Copies a file or folder out of a volume into the files folder. `dest` must be a new name
        there."""
        require_on(self.settings)
        check_name(volume)
        check_image(image)
        rel = copying.volume_path(source)
        target = copying.host_dest(dest, self.settings)
        await self._own_volume(self.settings.container_name_prefix + volume)
        async with self._helper(volume, image) as helper:
            data = await self.client.get_capped(
                "copy the files out of the volume",
                f"/containers/{helper}/archive",
                cap=self._cap(),
                too_big=copying.too_big(self._cap()),
                params={"path": f"{HELPER_PATH}/{rel}"},
                missing=MISSING_PATH,
                wait_s=ARCHIVE_SECONDS,
            )
        copying.unpack(data, target)

    async def write_file(self, volume: str, path: str, content: str) -> None:
        """Writes text to `path` inside our volume, making its folders, with mode 0600. The path is
        relative and has no `..`.

        The helper image comes from settings, since there is no container to copy into yet.
        """
        require_on(self.settings)
        check_name(volume)
        rel = copying.volume_path(path)
        image = self.settings.container_helper_image
        if not image:
            raise ContainerError(NO_HELPER)
        check_image(image)
        data = content.encode("utf-8")
        if len(data) > self._cap():
            raise ContainerRefused(copying.too_big(self._cap()))
        vol = await self._own_volume(self.settings.container_name_prefix + volume)
        self._check_volume_size(vol, len(data))
        tar = copying.text_tar(rel, data, copying.owner_of(DEFAULT_USER))
        async with self._helper(volume, image) as helper:
            await self.client.send(
                "write the file into the volume",
                "PUT",
                f"/containers/{helper}/archive",
                params={"path": HELPER_PATH},
                content=tar,
                headers=TAR,
                expect=(200,),
                wait_s=ARCHIVE_SECONDS,
            )

    def _cap(self) -> int:
        return self.settings.container_max_copy_mb * MIB

    def _check_volume_size(self, vol: dict[str, Any], used: int) -> None:
        """Docker does not enforce a volume's size, so the copy alone is checked against the
        declared size."""
        declared_mb = int((vol.get("Labels") or {}).get(LABEL_DISK) or 0)
        if used > declared_mb * MIB:
            raise ContainerRefused(
                f"The copy is larger than this volume's size of {declared_mb} MB, "
                "so nothing was copied."
            )

    @asynccontextmanager
    async def _helper(self, volume: str, image: str) -> AsyncIterator[str]:
        """A stopped container of ours that mounts the volume, for the archive calls. It is removed
        when the block ends."""
        spec = ContainerSpec(
            name=f"cp-{secrets.token_hex(6)}",
            image=image,
            memory_mb=16,
            cpus=0.05,
            pids=8,
            disk_mb=64,
            command=("true",),
            mounts={volume: HELPER_PATH},
        )
        check_spec(spec, self.settings)
        made = await self._make(spec, start=False)
        try:
            yield made.id
        finally:
            await self.remove(made.id)
