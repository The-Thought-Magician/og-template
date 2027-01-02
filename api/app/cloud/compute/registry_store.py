"""The database side of the registries: repositories, blobs, uploads, manifests and tags.

Every function takes the session of one call, so a call is one transaction. Each refusal is a
`Fault` with a kind;
the clouds turn the kind into their own error. Sizes and counts are checked here, before a row is
written.
"""

import json
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.compute.registry_errors import Fault
from app.cloud.compute.registry_names import prefixes
from app.cloud.compute.tables_registry import (
    RegistryBlob,
    RegistryBlobLink,
    RegistryManifest,
    RegistryRepository,
    RegistryTag,
    RegistryUpload,
    RegistryUploadChunk,
)

IMAGE_TYPES = frozenset(
    {
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    }
)
INDEX_TYPES = frozenset(
    {
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    }
)


async def repo_named(session: AsyncSession, name: str) -> RegistryRepository | None:
    return await session.scalar(select(RegistryRepository).where(RegistryRepository.name == name))


async def resolve(session: AsyncSession, name: str) -> tuple[RegistryRepository, str]:
    """The repository of a data-plane name, and the image after it. The longest row name that fits
    wins."""
    for cut in prefixes(name):
        row = await repo_named(session, cut)
        if row is not None:
            return row, name[len(cut) + 1 :] if len(cut) < len(name) else ""
    raise Fault("repo_unknown", "The repository does not exist.", 404)


async def create_repo(
    session: AsyncSession, name: str, cloud: str, key_id: str, config: dict[str, Any], limit: int
) -> RegistryRepository:
    if await repo_named(session, name) is not None:
        raise Fault("repo_exists", "A repository with this name already exists.", 409)
    count = await session.scalar(select(func.count()).select_from(RegistryRepository))
    if (count or 0) >= limit:
        raise Fault("limit", "This machine holds the most repositories it may hold.", 429)
    row = RegistryRepository(name=name, cloud=cloud, key_id=key_id, config=config)
    session.add(row)
    await session.flush()
    await session.refresh(row)  # the dates are set by the database
    return row


async def delete_repo(session: AsyncSession, row: RegistryRepository, force: bool) -> None:
    """Removes a repository and its rows; a blob no repository reads any more is removed too."""
    has_content = await session.scalar(
        select(exists().where(RegistryManifest.repository_id == row.id))
    )
    if has_content and not force:
        raise Fault(
            "repo_not_empty", "The repository holds images; delete them first or force the delete."
        )
    digests = list(
        await session.scalars(
            select(RegistryBlobLink.digest).where(RegistryBlobLink.repository_id == row.id)
        )
    )
    await session.delete(row)
    await session.flush()
    await _drop_orphans(session, digests)


async def _drop_orphans(session: AsyncSession, digests: list[str]) -> None:
    for digest in set(digests):
        linked = await session.scalar(select(exists().where(RegistryBlobLink.digest == digest)))
        if not linked:
            await session.execute(delete(RegistryBlob).where(RegistryBlob.digest == digest))


async def list_repos(
    session: AsyncSession, cloud: str, prefix: str, after: str, limit: int
) -> list[RegistryRepository]:
    """Repositories of one cloud whose name starts with the key's prefix, in name order, after the
    last page's name."""
    query = select(RegistryRepository).where(
        RegistryRepository.cloud == cloud,
        RegistryRepository.name.startswith(prefix, autoescape=True),
    )
    if after:
        query = query.where(RegistryRepository.name > after)
    return list(await session.scalars(query.order_by(RegistryRepository.name).limit(limit)))


async def blob_of(
    session: AsyncSession, row: RegistryRepository, digest: str
) -> RegistryBlob | None:
    """The blob when this repository may read it; a blob of another repository is not shown."""
    linked = select(RegistryBlobLink.id).where(
        RegistryBlobLink.repository_id == row.id, RegistryBlobLink.digest == digest
    )
    return await session.scalar(
        select(RegistryBlob).where(RegistryBlob.digest == digest, exists(linked))
    )


async def link_blob(
    session: AsyncSession, row: RegistryRepository, digest: str, data: bytes
) -> None:
    """Stores a blob once and lets this repository read it. The caller has checked the digest of the
    bytes."""
    if await session.scalar(select(exists().where(RegistryBlob.digest == digest))) is False:
        session.add(RegistryBlob(digest=digest, size=len(data), data=data))
    if (
        await session.scalar(
            select(
                exists().where(
                    RegistryBlobLink.repository_id == row.id, RegistryBlobLink.digest == digest
                )
            )
        )
        is False
    ):
        session.add(RegistryBlobLink(repository_id=row.id, digest=digest))
    await session.flush()


async def unlink_blob(session: AsyncSession, row: RegistryRepository, digest: str) -> None:
    await session.execute(
        delete(RegistryBlobLink).where(
            RegistryBlobLink.repository_id == row.id, RegistryBlobLink.digest == digest
        )
    )
    await _drop_orphans(session, [digest])


async def start_upload(
    session: AsyncSession,
    row: RegistryRepository,
    image: str,
    upload_id: str,
    now: datetime,
    idle: timedelta,
) -> None:
    """Opens an upload. Uploads idle for longer than `idle` are dropped first, so an abandoned one
    frees its bytes."""
    await session.execute(delete(RegistryUpload).where(RegistryUpload.updated_at < now - idle))
    session.add(
        RegistryUpload(
            id=upload_id, repository_id=row.id, image=image, size=0, created_at=now, updated_at=now
        )
    )
    await session.flush()


async def upload_of(
    session: AsyncSession, row: RegistryRepository, image: str, upload_id: str
) -> RegistryUpload:
    """The open upload of this repository and image. An upload of another image is not this one, so
    it is unknown."""
    up = await session.scalar(
        select(RegistryUpload).where(
            RegistryUpload.id == upload_id,
            RegistryUpload.repository_id == row.id,
            RegistryUpload.image == image,
        )
    )
    if up is None:
        raise Fault("upload_unknown", "The upload is not known.", 404)
    return up


async def append_upload(
    session: AsyncSession, up: RegistryUpload, chunk: bytes, limit: int, now: datetime
) -> None:
    """Adds a chunk to an open upload as its own row. The total is capped, so a blob above the cap
    is refused as it grows."""
    if up.size + len(chunk) > limit:
        raise Fault("size_invalid", "The blob is larger than this machine takes.", 413)
    session.add(RegistryUploadChunk(upload_id=up.id, first_byte=up.size, data=chunk))
    up.size += len(chunk)
    up.updated_at = now
    await session.flush()


async def upload_bytes(session: AsyncSession, up: RegistryUpload) -> bytes:
    """The bytes of an open upload, joined in the order the chunks came."""
    chunks = await session.scalars(
        select(RegistryUploadChunk.data)
        .where(RegistryUploadChunk.upload_id == up.id)
        .order_by(RegistryUploadChunk.id)
    )
    return b"".join(chunks)


async def drop_upload(session: AsyncSession, up: RegistryUpload) -> None:
    """Removes an upload and, through the database's cascade, its chunks."""
    await session.execute(delete(RegistryUploadChunk).where(RegistryUploadChunk.upload_id == up.id))
    await session.delete(up)
    await session.flush()


def _digest_field(item: dict[str, Any]) -> str:
    """The digest a manifest names for an entry; a value that is not text names nothing."""
    digest = item.get("digest", "")
    return digest if isinstance(digest, str) else ""


async def check_refs(
    session: AsyncSession, row: RegistryRepository, image: str, doc: dict[str, Any]
) -> None:
    """An image must name blobs this repository can read; an index must name manifests of the same
    image."""
    if "manifests" in doc:
        for child in doc["manifests"]:
            digest = _digest_field(child)
            found = await session.scalar(
                select(
                    exists().where(
                        RegistryManifest.repository_id == row.id,
                        RegistryManifest.image == image,
                        RegistryManifest.digest == digest,
                    )
                )
            )
            if not found:
                raise Fault(
                    "manifest_blob_unknown", "A manifest of the index is not in the repository."
                )
        return
    config = doc.get("config") or {}
    wanted = [_digest_field(config)] + [
        _digest_field(layer) for layer in doc.get("layers") or [] if "urls" not in layer
    ]
    for digest in wanted:
        if (
            await session.scalar(
                select(
                    exists().where(
                        RegistryBlobLink.repository_id == row.id, RegistryBlobLink.digest == digest
                    )
                )
            )
            is not True
        ):
            raise Fault(
                "manifest_blob_unknown",
                "A layer or the config of the image is not in the repository.",
            )


def _shape(doc: dict[str, Any]) -> None:
    """The parts that the checks read must have their shape, so a bad one is a refusal and never a
    crash."""
    config = doc.get("config")
    if config is not None and not isinstance(config, dict):
        raise Fault("manifest_invalid", "The config of the manifest is an object.")
    for key in ("layers", "manifests"):
        items = doc.get(key)
        if items is not None and (
            not isinstance(items, list) or not all(isinstance(item, dict) for item in items)
        ):
            raise Fault("manifest_invalid", f"The {key} of the manifest is a list of objects.")


def parse_manifest(body: bytes, media_type: str, max_bytes: int) -> dict[str, Any]:
    """A manifest is a JSON object, of a media type this part knows; schema 1 and others are
    refused."""
    if len(body) > max_bytes:
        raise Fault("size_invalid", "The manifest is larger than this machine takes.", 413)
    try:
        doc = json.loads(body)
    except ValueError:
        raise Fault("manifest_invalid", "The manifest is not JSON.") from None
    if not isinstance(doc, dict):
        raise Fault("manifest_invalid", "The manifest is not a JSON object.")
    _shape(doc)
    kind = media_type or str(doc.get("mediaType", ""))
    if kind not in IMAGE_TYPES and kind not in INDEX_TYPES:
        if "manifests" in doc:
            return doc
        if "config" in doc and "layers" in doc:
            return doc
        raise Fault("manifest_invalid", "The manifest type is not one this registry takes.")
    return doc


async def put_manifest(
    session: AsyncSession,
    row: RegistryRepository,
    image: str,
    digest: str,
    media_type: str,
    body: bytes,
    tag: str | None,
    now: datetime,
    max_bytes: int,
) -> None:
    """Stores a manifest and, when a tag is given, points the tag at it. An immutable tag is never
    moved."""
    doc = parse_manifest(body, media_type, max_bytes)
    await check_refs(session, row, image, doc)
    found = await session.scalar(
        select(
            exists().where(
                RegistryManifest.repository_id == row.id,
                RegistryManifest.image == image,
                RegistryManifest.digest == digest,
            )
        )
    )
    if not found:
        session.add(
            RegistryManifest(
                repository_id=row.id,
                image=image,
                digest=digest,
                media_type=media_type or str(doc.get("mediaType", "")),
                body=body,
                size=len(body),
                pushed_at=now,
            )
        )
    if tag is not None:
        await set_tag(session, row, image, tag, digest)
    await session.flush()


async def set_tag(
    session: AsyncSession, row: RegistryRepository, image: str, tag: str, digest: str
) -> None:
    existing = await session.scalar(
        select(RegistryTag).where(
            RegistryTag.repository_id == row.id, RegistryTag.image == image, RegistryTag.tag == tag
        )
    )
    if existing is None:
        session.add(RegistryTag(repository_id=row.id, image=image, tag=tag, digest=digest))
        return
    if existing.digest == digest:
        return
    if row.config.get("immutable_tags"):
        raise Fault(
            "tag_immutable", "The tag is immutable and already points at another image.", 409
        )
    existing.digest = digest


async def manifest_of(
    session: AsyncSession, row: RegistryRepository, image: str, reference: str
) -> RegistryManifest:
    """The manifest a digest or a tag names. A tag is read through its digest."""
    digest = reference
    if not reference.startswith("sha256:"):
        digest = await session.scalar(
            select(RegistryTag.digest).where(
                RegistryTag.repository_id == row.id,
                RegistryTag.image == image,
                RegistryTag.tag == reference,
            )
        )
        if digest is None:
            raise Fault("manifest_unknown", "The manifest is not known.", 404)
    found = await session.scalar(
        select(RegistryManifest).where(
            RegistryManifest.repository_id == row.id,
            RegistryManifest.image == image,
            RegistryManifest.digest == digest,
        )
    )
    if found is None:
        raise Fault("manifest_unknown", "The manifest is not known.", 404)
    return found


async def delete_manifest(
    session: AsyncSession, row: RegistryRepository, image: str, digest: str
) -> None:
    """Removes a manifest by digest and every tag that points at it."""
    found = await session.scalar(
        select(RegistryManifest.id).where(
            RegistryManifest.repository_id == row.id,
            RegistryManifest.image == image,
            RegistryManifest.digest == digest,
        )
    )
    if found is None:
        raise Fault("manifest_unknown", "The manifest is not known.", 404)
    await session.execute(
        delete(RegistryTag).where(
            RegistryTag.repository_id == row.id,
            RegistryTag.image == image,
            RegistryTag.digest == digest,
        )
    )
    await session.execute(delete(RegistryManifest).where(RegistryManifest.id == found))
    await session.flush()


async def delete_tag(session: AsyncSession, row: RegistryRepository, image: str, tag: str) -> None:
    """Removes a tag only; the manifest stays."""
    gone = await session.scalars(
        delete(RegistryTag)
        .where(
            RegistryTag.repository_id == row.id, RegistryTag.image == image, RegistryTag.tag == tag
        )
        .returning(RegistryTag.id)
    )
    if not gone.all():
        raise Fault("tag_unknown", "The tag is not known.", 404)


async def list_tags(
    session: AsyncSession, row: RegistryRepository, image: str, after: str, limit: int
) -> list[str]:
    query = select(RegistryTag.tag).where(
        RegistryTag.repository_id == row.id, RegistryTag.image == image
    )
    if after:
        query = query.where(RegistryTag.tag > after)
    return list(await session.scalars(query.order_by(RegistryTag.tag).limit(limit)))


async def list_manifests(
    session: AsyncSession, row: RegistryRepository, image: str, after: str, limit: int
) -> list[RegistryManifest]:
    query = select(RegistryManifest).where(
        RegistryManifest.repository_id == row.id, RegistryManifest.image == image
    )
    if after:
        query = query.where(RegistryManifest.digest > after)
    return list(await session.scalars(query.order_by(RegistryManifest.digest).limit(limit)))


async def tags_of(
    session: AsyncSession, row: RegistryRepository, image: str, digest: str
) -> list[str]:
    return list(
        await session.scalars(
            select(RegistryTag.tag)
            .where(
                RegistryTag.repository_id == row.id,
                RegistryTag.image == image,
                RegistryTag.digest == digest,
            )
            .order_by(RegistryTag.tag)
        )
    )


async def list_row_manifests(
    session: AsyncSession, row: RegistryRepository, after: int, limit: int
) -> list[RegistryManifest]:
    """Every manifest of a repository, images included, in the order they were pushed."""
    query = select(RegistryManifest).where(
        RegistryManifest.repository_id == row.id, RegistryManifest.image != ""
    )
    return list(
        await session.scalars(
            query.where(RegistryManifest.id > after).order_by(RegistryManifest.id).limit(limit)
        )
    )


async def list_images_of(
    session: AsyncSession, row: RegistryRepository, after: str, limit: int
) -> list[str]:
    """The image names of a repository, in name order."""
    query = (
        select(RegistryManifest.image)
        .where(RegistryManifest.repository_id == row.id, RegistryManifest.image != "")
        .distinct()
    )
    if after:
        query = query.where(RegistryManifest.image > after)
    return list(await session.scalars(query.order_by(RegistryManifest.image).limit(limit)))


async def tag_row(
    session: AsyncSession, row: RegistryRepository, image: str, tag: str
) -> RegistryTag:
    found = await session.scalar(
        select(RegistryTag).where(
            RegistryTag.repository_id == row.id, RegistryTag.image == image, RegistryTag.tag == tag
        )
    )
    if found is None:
        raise Fault("tag_unknown", "The tag is not known.", 404)
    return found


async def tag_rows(
    session: AsyncSession, row: RegistryRepository, image: str, after: str, limit: int
) -> list[RegistryTag]:
    query = select(RegistryTag).where(
        RegistryTag.repository_id == row.id, RegistryTag.image == image
    )
    if after:
        query = query.where(RegistryTag.tag > after)
    return list(await session.scalars(query.order_by(RegistryTag.tag).limit(limit)))


async def delete_image(session: AsyncSession, row: RegistryRepository, image: str) -> None:
    """Removes every manifest and tag of one image; its blobs stay until no repository reads
    them."""
    if (
        await session.scalar(
            select(
                exists().where(
                    RegistryManifest.repository_id == row.id, RegistryManifest.image == image
                )
            )
        )
        is not True
    ):
        raise Fault("manifest_unknown", "The image is not known.", 404)
    await session.execute(
        delete(RegistryTag).where(RegistryTag.repository_id == row.id, RegistryTag.image == image)
    )
    await session.execute(
        delete(RegistryManifest).where(
            RegistryManifest.repository_id == row.id, RegistryManifest.image == image
        )
    )
    await session.flush()
