"""The manifest, tag and catalog routes of the OCI distribution API.

A manifest is stored as the bytes that were sent, so its digest is the digest of those bytes. A tag
is moved by a put
with the tag as the reference; a delete takes a digest, as the spec says.
"""

from starlette.responses import Response

from app.cloud.compute import registry_store as store
from app.cloud.compute.registry_errors import Fault
from app.cloud.compute.registry_names import check_digest, check_tag, is_digest
from app.cloud.compute.registry_oci_base import (
    DIST_VERSION,
    Ctx,
    digest_of,
    empty,
    json_body,
    target,
)
from app.cloud.compute.registry_tokens import PULL, PUSH

DEFAULT_MEDIA = "application/vnd.oci.image.manifest.v1+json"


def _page(ctx: Ctx, n: str | None) -> int:
    """The page size a client asks for, never above the machine's page size."""
    if n is None:
        return ctx.settings.registry_page_size
    if not (n.isascii() and n.isdigit()) or int(n) < 1:
        raise Fault("bad_query", "The page size n is a number of at least 1.")
    return min(int(n), ctx.settings.registry_page_size)


def _next_link(path: str, limit: int, last: str) -> dict[str, str]:
    return {"Link": f'<{path}?n={limit}&last={last}>; rel="next"'}


async def manifest_put(
    ctx: Ctx, name: str, reference: str, body: bytes, media_type: str
) -> Response:
    """Stores a manifest under its digest, and moves a tag when the reference is a tag."""
    row, image = await target(ctx, name, PUSH)
    digest = digest_of(body)
    tag: str | None = None
    if is_digest(reference):
        if check_digest(reference) != digest:
            raise Fault(
                "digest_invalid", "The manifest does not have the digest it was sent under."
            )
    else:
        tag = check_tag(reference)
    cap = ctx.settings.registry_max_manifest_kb * 1024
    await store.put_manifest(ctx.session, row, image, digest, media_type, body, tag, ctx.now, cap)
    return empty(
        201, {"Location": f"/v2/{name}/manifests/{digest}", "Docker-Content-Digest": digest}
    )


async def manifest_read(ctx: Ctx, name: str, reference: str, with_body: bool) -> Response:
    row, image = await target(ctx, name, PULL)
    found = await store.manifest_of(ctx.session, row, image, reference)
    media = found.media_type or DEFAULT_MEDIA
    headers = {"Docker-Content-Digest": found.digest, "Content-Length": str(found.size)}
    if not with_body:
        return empty(200, {**headers, "Content-Type": media})
    return Response(found.body, 200, {**DIST_VERSION, **headers}, media_type=media)


async def manifest_delete(ctx: Ctx, name: str, reference: str) -> Response:
    row, image = await target(ctx, name, PUSH)
    if not is_digest(reference):
        raise Fault(
            "unsupported",
            "A manifest is deleted by its digest; a tag is removed by the cloud's own call.",
        )
    await store.delete_manifest(ctx.session, row, image, check_digest(reference))
    return empty(202)


async def tags_list(ctx: Ctx, name: str, n: str | None, last: str | None) -> Response:
    row, image = await target(ctx, name, PULL)
    limit = _page(ctx, n)
    tags = await store.list_tags(ctx.session, row, image, last or "", limit)
    headers = _next_link(f"/v2/{name}/tags/list", limit, tags[-1]) if len(tags) == limit else {}
    return json_body({"name": name, "tags": tags}, headers=headers)


async def catalog(ctx: Ctx, n: str | None, last: str | None) -> Response:
    """The repositories this key may see. A Google repository is one name here; its images are
    listed by its own calls."""
    if not ctx.grant.prefix:
        return json_body({"repositories": []})
    limit = _page(ctx, n)
    rows = await store.list_repos(ctx.session, ctx.grant.cloud, ctx.grant.prefix, last or "", limit)
    names = [row.name for row in rows]
    headers = _next_link("/v2/_catalog", limit, names[-1]) if len(names) == limit else {}
    return json_body({"repositories": names}, headers=headers)
