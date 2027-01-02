"""Google Artifact Registry's image calls for Docker repositories: docker images, packages and tags.

A Docker repository holds many images. An image is the name after the repository's name; its
manifests and tags are the
same rows the OCI data plane keeps, so an image pushed with docker is listed here at once. A package
is one image; a
tag points at one manifest of that image. The names follow the REST resource names of Artifact
Registry.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import unquote

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.compute import registry_store as store
from app.cloud.compute.registry_errors import Fault
from app.cloud.compute.registry_names import check_digest, check_tag
from app.cloud.compute.settings_registry import RegistrySettings
from app.cloud.compute.tables_registry import RegistryManifest, RegistryRepository, RegistryTag

CLOUD = "google"
PAGE = 100


@dataclass(frozen=True)
class Where:
    """A repository of a project and location, and the image, package or tag a path names."""

    project: str
    location: str
    repo: str

    @property
    def name(self) -> str:
        return f"{self.project}/{self.repo}"

    @property
    def path(self) -> str:
        return f"projects/{self.project}/locations/{self.location}/repositories/{self.repo}"


def iso(when: datetime | None) -> str:
    return when.isoformat() if when else ""


def _size(query: dict[str, str]) -> int:
    """The page size a client asks for, never above the machine's page size."""
    size = query.get("pageSize", str(PAGE))
    if not size.isdigit() or int(size) < 1:
        raise Fault("bad_query", "pageSize is a number of at least 1.")
    return min(int(size), PAGE)


def _page(query: dict[str, str]) -> tuple[int, int]:
    """The page size, and the token of the page: the id of the last row before it, as a number."""
    token = query.get("pageToken", "0")
    if not token.isdigit():
        raise Fault("bad_query", "pageToken is one the service gave.")
    return _size(query), int(token)


async def docker_repo(call: Call, caller: Caller, where: Where) -> RegistryRepository:
    """The repository of a path. A name the key cannot use is not there, as far as the key can
    tell."""
    if not caller.registry_prefix or not where.name.startswith(caller.registry_prefix):
        raise Fault("repo_unknown", "The repository was not found.", 404)
    row = await store.repo_named(call.session, where.name)
    if row is None or row.cloud != CLOUD or row.config.get("location") != where.location:
        raise Fault("repo_unknown", "The repository was not found.", 404)
    return row


async def docker_images(
    call: Call, caller: Caller, cfg: RegistrySettings, where: Where, query: dict[str, str]
) -> dict[str, Any]:
    row = await docker_repo(call, caller, where)
    size, token = _page(query)
    found = await store.list_row_manifests(call.session, row, token, size + 1)
    page = found[:size]
    items = [await _image_json(call, row, where, m) for m in page]
    out: dict[str, Any] = {"dockerImages": items}
    if len(found) > size:
        out["nextPageToken"] = str(page[-1].id)
    return out


async def _image_json(
    call: Call, row: RegistryRepository, where: Where, m: RegistryManifest
) -> dict[str, Any]:
    tags = await store.tags_of(call.session, row, m.image, m.digest)
    return {
        "name": f"{where.path}/dockerImages/{m.image}@{m.digest}",
        "uri": f"{where.name}/{m.image}@{m.digest}",
        "tags": [f"{where.name}/{m.image}:{tag}" for tag in tags],
        "imageSizeBytes": str(m.size),
        "mediaType": m.media_type,
        "uploadTime": iso(m.pushed_at),
    }


async def docker_image_get(
    call: Call, caller: Caller, cfg: RegistrySettings, where: Where, image_id: str
) -> dict[str, Any]:
    row = await docker_repo(call, caller, where)
    image, _, digest = unquote(image_id).partition("@")
    found = await store.manifest_of(call.session, row, image, check_digest(digest))
    return await _image_json(call, row, where, found)


def _package(where: Where, image: str) -> dict[str, str]:
    return {"name": f"{where.path}/packages/{_escape(image)}", "displayName": image}


def _escape(image: str) -> str:
    return image.replace("/", "%2F")


async def packages_list(
    call: Call, caller: Caller, cfg: RegistrySettings, where: Where, query: dict[str, str]
) -> dict[str, Any]:
    row = await docker_repo(call, caller, where)
    size = _size(query)
    names = await store.list_images_of(call.session, row, query.get("pageToken", ""), size + 1)
    page = names[:size]
    out: dict[str, Any] = {"packages": [_package(where, image) for image in page]}
    if len(names) > size:
        out["nextPageToken"] = page[-1]
    return out


async def package_get(
    call: Call, caller: Caller, cfg: RegistrySettings, where: Where, image: str
) -> dict[str, Any]:
    row = await docker_repo(call, caller, where)
    await _known_image(call, row, image)
    return _package(where, image)


async def _known_image(call: Call, row: RegistryRepository, image: str) -> None:
    if not await store.list_manifests(call.session, row, image, "", 1):
        raise Fault("manifest_unknown", "The package was not found.", 404)


async def package_delete(
    call: Call, caller: Caller, cfg: RegistrySettings, where: Where, image: str
) -> dict[str, Any]:
    row = await docker_repo(call, caller, where)
    await store.delete_image(call.session, row, image)
    return {"done": True}


def _tag_json(where: Where, image: str, tag: RegistryTag) -> dict[str, str]:
    base = f"{where.path}/packages/{_escape(image)}"
    return {"name": f"{base}/tags/{tag.tag}", "version": f"{base}/versions/{tag.digest}"}


async def tags_list(
    call: Call,
    caller: Caller,
    cfg: RegistrySettings,
    where: Where,
    image: str,
    query: dict[str, str],
) -> dict[str, Any]:
    row = await docker_repo(call, caller, where)
    size = _size(query)
    found = await store.tag_rows(call.session, row, image, query.get("pageToken", ""), size + 1)
    page = found[:size]
    out: dict[str, Any] = {"tags": [_tag_json(where, image, tag) for tag in page]}
    if len(found) > size:
        out["nextPageToken"] = page[-1].tag
    return out


async def tag_create(
    call: Call,
    caller: Caller,
    cfg: RegistrySettings,
    where: Where,
    image: str,
    body: dict[str, Any],
    query: dict[str, str],
) -> dict[str, Any]:
    row = await docker_repo(call, caller, where)
    tag_id = check_tag(query.get("tagId", ""))
    digest = _version_digest(body.get("version", ""))
    await store.manifest_of(call.session, row, image, digest)
    await store.set_tag(call.session, row, image, tag_id, digest)
    return _tag_json(where, image, await store.tag_row(call.session, row, image, tag_id))


def _version_digest(version: str) -> str:
    """A version name ends in `/versions/<digest>`; the digest is checked before it is used."""
    _, sep, digest = version.rpartition("/versions/")
    if not sep:
        raise Fault("digest_invalid", "The version is a version name of the package.")
    return check_digest(unquote(digest))


async def tag_get(
    call: Call, caller: Caller, cfg: RegistrySettings, where: Where, image: str, tag: str
) -> dict[str, Any]:
    row = await docker_repo(call, caller, where)
    return _tag_json(
        where, image, await store.tag_row(call.session, row, image, check_tag(unquote(tag)))
    )


async def tag_patch(
    call: Call,
    caller: Caller,
    cfg: RegistrySettings,
    where: Where,
    image: str,
    tag: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    row = await docker_repo(call, caller, where)
    name = check_tag(unquote(tag))
    await store.tag_row(call.session, row, image, name)
    digest = _version_digest(body.get("version", ""))
    await store.manifest_of(call.session, row, image, digest)
    await store.set_tag(call.session, row, image, name, digest)
    return _tag_json(where, image, await store.tag_row(call.session, row, image, name))


async def tag_delete(
    call: Call, caller: Caller, cfg: RegistrySettings, where: Where, image: str, tag: str
) -> dict[str, Any]:
    row = await docker_repo(call, caller, where)
    await store.delete_tag(call.session, row, image, check_tag(unquote(tag)))
    return {}
