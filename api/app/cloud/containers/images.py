"""Pull, load and build images through the Docker socket. Build folders and archives come only from
the files folder."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

from app.cloud.containers.client import DockerClient, require_on
from app.cloud.containers.context import MIB, archive, inside_files_dir
from app.cloud.containers.errors import ContainerError
from app.cloud.containers.settings_containers import ContainerSettings
from app.cloud.containers.spec import LABEL, check_image
from app.cloud.containers.stream import check_stream, json_lines

PULL_SECONDS = 900.0
BUILD_SECONDS = 1800.0
CHUNK = 1024 * 1024


class ImageOps:
    """The image calls. The driver class inherits them, so they share its settings and socket."""

    settings: ContainerSettings
    client: DockerClient

    async def image_pull(self, ref: str) -> None:
        require_on(self.settings)
        check_image(ref)
        # Docker reads the tag or digest from `fromImage` itself.
        resp = await self.client.send(
            "pull the image",
            "POST",
            "/images/create",
            params={"fromImage": ref},
            wait_s=PULL_SECONDS,
            expect=(200,),
        )
        check_stream(json_lines(resp.text), "pull the image")

    async def image_load(self, path: Path) -> None:
        """Streams an archive from the files folder. Its size is capped before anything is sent."""
        require_on(self.settings)
        src = inside_files_dir(path, self.settings, must_be_dir=False)
        cap = self.settings.container_max_upload_mb * MIB
        if src.stat().st_size > cap:
            raise ContainerError(f"The image archive is larger than {cap // MIB} MB.")
        resp = await self.client.send(
            "load the image",
            "POST",
            "/images/load",
            params={"quiet": "1"},
            content=_chunks(src),
            headers={"Content-Type": "application/x-tar"},
            wait_s=PULL_SECONDS,
            expect=(200,),
        )
        check_stream(json_lines(resp.text), "load the image")

    async def image_build(self, context: Path, tag: str, dockerfile: str = "Dockerfile") -> None:
        """Builds from a folder in the files folder, with the build's memory capped. Links in it are
        refused."""
        require_on(self.settings)
        check_image(tag)
        root = inside_files_dir(context, self.settings, must_be_dir=True)
        body = archive(root, dockerfile, self.settings.container_max_build_mb * MIB)
        mem = str(self.settings.container_build_memory_mb * MIB)
        params = {
            "t": tag,
            "dockerfile": dockerfile,
            "rm": "1",
            "forcerm": "1",
            "memory": mem,
            "memswap": mem,
            # Our label on the image, so a clean-up by label finds it.
            "labels": json.dumps({LABEL: "1"}),
        }
        resp = await self.client.send(
            "build the image",
            "POST",
            "/build",
            params=params,
            content=body,
            headers={"Content-Type": "application/x-tar"},
            wait_s=BUILD_SECONDS,
            expect=(200,),
        )
        check_stream(json_lines(resp.text), "build the image")

    async def images_of(self, reference: str) -> list[str]:
        """The names of our images that start with this reference. Images without our label are
        not listed. One image can carry the names of two functions, so a name is what is removed."""
        require_on(self.settings)
        filters = {"label": [f"{LABEL}=1"], "reference": [f"{reference}*"]}
        resp = await self.client.send(
            "list the images", "GET", "/images/json", params={"filters": json.dumps(filters)}
        )
        return [
            str(name)
            for image in resp.json()
            for name in image["RepoTags"] or ()
            if str(name).startswith(reference)
        ]

    async def image_remove(self, name: str) -> None:
        """Removes one of our images by its name; the image itself goes with its last name. One that
        is gone is not an error."""
        require_on(self.settings)
        await self.client.send(
            "remove the image",
            "DELETE",
            f"/images/{name}",
            params={"force": "false"},
            expect=(200, 404),
        )


async def _chunks(path: Path) -> AsyncIterator[bytes]:
    """Reads the archive in small pieces, so a large one is never held in memory at once."""
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            yield chunk
