"""The blob routes of the OCI distribution API: read, delete, and the upload sessions (monolithic,
chunked, mount).

A blob is checked against its digest before it is kept, so a blob is never stored under a digest it
does not have.
A chunk must start where the last one ended, so a lost chunk is refused and never joined to the
wrong bytes.
"""

import re
import uuid
from datetime import timedelta

from starlette.responses import Response

from app.cloud.compute import registry_store as store
from app.cloud.compute.registry_errors import Fault
from app.cloud.compute.registry_names import check_digest, check_upload_id
from app.cloud.compute.registry_oci_base import DIST_VERSION, OCTET, Ctx, digest_of, empty, target
from app.cloud.compute.tables_registry import RegistryRepository

RANGE = re.compile(r"^(\d+)-(\d+)$")


def _cap(ctx: Ctx) -> int:
    return ctx.settings.registry_max_blob_mb * 1024 * 1024


def _upload_path(name: str, upload_id: str) -> str:
    return f"/v2/{name}/blobs/uploads/{upload_id}"


def _range(size: int) -> dict[str, str]:
    return {"Range": f"0-{size - 1}"} if size > 0 else {}


async def blob_read(ctx: Ctx, name: str, digest: str, with_body: bool) -> Response:
    row, _ = await target(ctx, name, "pull")
    check_digest(digest)
    blob = await store.blob_of(ctx.session, row, digest)
    if blob is None:
        raise Fault("blob_unknown", "The blob is not known.", 404)
    headers = {"Docker-Content-Digest": digest, "Content-Length": str(blob.size)}
    if not with_body:
        return empty(200, headers)
    return Response(blob.data, 200, {**DIST_VERSION, **headers}, media_type=OCTET)


async def blob_delete(ctx: Ctx, name: str, digest: str) -> Response:
    row, _ = await target(ctx, name, "push")
    check_digest(digest)
    if await store.blob_of(ctx.session, row, digest) is None:
        raise Fault("blob_unknown", "The blob is not known.", 404)
    await store.unlink_blob(ctx.session, row, digest)
    return empty(202)


async def upload_start(ctx: Ctx, name: str, body: bytes, query: dict[str, str]) -> Response:
    """Starts an upload. With `digest` the body is the whole blob; with `mount` and `from` a blob is
    shared."""
    row, image = await target(ctx, name, "push")
    if "mount" in query and "from" in query:
        mounted = await _mount(ctx, row, query["mount"], query["from"])
        if mounted:
            return empty(
                201,
                {
                    "Location": f"/v2/{name}/blobs/{query['mount']}",
                    "Docker-Content-Digest": query["mount"],
                },
            )
    if "digest" in query:
        digest = check_digest(query["digest"])
        if len(body) > _cap(ctx):
            raise Fault("size_invalid", "The blob is larger than this machine takes.", 413)
        if digest_of(body) != digest:
            raise Fault("digest_invalid", "The body does not have the digest it was sent with.")
        await store.link_blob(ctx.session, row, digest, body)
        return empty(
            201, {"Location": f"/v2/{name}/blobs/{digest}", "Docker-Content-Digest": digest}
        )
    upload_id = str(uuid.uuid4())
    idle = timedelta(hours=ctx.settings.registry_upload_hours)
    await store.start_upload(ctx.session, row, image, upload_id, ctx.now, idle)
    return empty(
        202,
        {
            "Location": _upload_path(name, upload_id),
            "Docker-Upload-UUID": upload_id,
            "Range": "0-0",
        },
    )


async def _mount(ctx: Ctx, row: RegistryRepository, digest: str, source: str) -> bool:
    """Shares a blob of another repository this key may read. Returns False when there is nothing to
    share.

    A source this key may not read, or that does not exist, is not an error here: the spec says the
    client then
    gets a new upload session, so the mount falls back to a normal upload.
    """
    check_digest(digest)
    try:
        other, _ = await target(ctx, source, "pull")
    except Fault as fault:
        if fault.kind in ("denied", "repo_unknown"):
            return False
        raise
    blob = await store.blob_of(ctx.session, other, digest)
    if blob is None:
        return False
    await store.link_blob(ctx.session, row, digest, blob.data)
    return True


async def upload_chunk(
    ctx: Ctx, name: str, upload_id: str, body: bytes, content_range: str | None
) -> Response:
    """Adds a chunk. `Content-Range` gives its first and last byte; it must start at the end of the
    bytes so far."""
    row, image = await target(ctx, name, "push")
    check_upload_id(upload_id)
    up = await store.upload_of(ctx.session, row, image, upload_id)
    if content_range is not None:
        found = RANGE.match(content_range)
        if found is None or int(found.group(1)) != up.size:
            raise Fault(
                "blob_upload_invalid", "The chunk does not start where the last one ended.", 416
            )
    await store.append_upload(ctx.session, up, body, _cap(ctx), ctx.now)
    size = up.size
    return empty(
        202,
        {
            "Location": _upload_path(name, upload_id),
            "Docker-Upload-UUID": upload_id,
            **_range(size),
        },
    )


async def upload_end(
    ctx: Ctx, name: str, upload_id: str, body: bytes, digest: str | None
) -> Response:
    """Ends an upload with an optional last chunk. The digest must match every byte of the blob."""
    if digest is None:
        raise Fault("digest_invalid", "The upload is ended with a digest query parameter.")
    row, image = await target(ctx, name, "push")
    check_upload_id(upload_id)
    check_digest(digest)
    up = await store.upload_of(ctx.session, row, image, upload_id)
    if up.size + len(body) > _cap(ctx):
        raise Fault("size_invalid", "The blob is larger than this machine takes.", 413)
    data = await store.upload_bytes(ctx.session, up) + body
    if digest_of(data) != digest:
        raise Fault("digest_invalid", "The bytes do not have the digest the upload ended with.")
    await store.link_blob(ctx.session, row, digest, data)
    await store.drop_upload(ctx.session, up)
    return empty(201, {"Location": f"/v2/{name}/blobs/{digest}", "Docker-Content-Digest": digest})


async def upload_status(ctx: Ctx, name: str, upload_id: str) -> Response:
    row, image = await target(ctx, name, "push")
    check_upload_id(upload_id)
    up = await store.upload_of(ctx.session, row, image, upload_id)
    return empty(
        204,
        {
            "Location": _upload_path(name, upload_id),
            "Docker-Upload-UUID": upload_id,
            **_range(up.size),
        },
    )


async def upload_cancel(ctx: Ctx, name: str, upload_id: str) -> Response:
    row, image = await target(ctx, name, "push")
    check_upload_id(upload_id)
    up = await store.upload_of(ctx.session, row, image, upload_id)
    await store.drop_upload(ctx.session, up)
    return empty(204)
