"""Amazon ECR's image calls: put, list, describe, batch get and batch delete.

An ECR image is a manifest with its tags, kept by the same store as the OCI data plane, so an image
pushed with docker
is listed here and the other way round. A batch call answers each item on its own, with a failure
for each item it
cannot find, as ECR does.
"""

from typing import Any

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute import registry_store as store
from app.cloud.compute.amazon_registry_ops import MAX_RESULTS, _name, _refuse, _row
from app.cloud.compute.registry_errors import Fault
from app.cloud.compute.registry_names import check_digest, check_tag
from app.cloud.compute.registry_oci_base import digest_of
from app.cloud.compute.settings_registry import RegistrySettings
from app.cloud.compute.tables_registry import RegistryManifest, RegistryRepository

FAILURE = {
    "manifest_unknown": "ImageNotFound",
    "tag_unknown": "ImageNotFound",
    "digest_invalid": "InvalidImageDigest",
    "tag_invalid": "InvalidImageTag",
    "missing_id": "MissingDigestAndTag",
}


def _id_of(item: dict[str, str]) -> tuple[str, str]:
    """An image id is a digest or a tag, or both; with neither the item is refused as ECR refuses
    it."""
    digest, tag = item.get("imageDigest", ""), item.get("imageTag", "")
    if not digest and not tag:
        raise Fault("missing_id", "An image id needs a digest or a tag.")
    return digest, tag


async def _manifest(call: Call, row: RegistryRepository, item: dict[str, str]) -> RegistryManifest:
    digest, tag = _id_of(item)
    if digest:
        check_digest(digest)
        return await store.manifest_of(call.session, row, "", digest)
    check_tag(tag)
    return await store.manifest_of(call.session, row, "", tag)


def _ref(manifest: RegistryManifest, tags: list[str], asked: dict[str, str]) -> dict[str, str]:
    """The id of an image as ECR returns it: its digest, and the tag when the item asked for one."""
    out = {"imageDigest": manifest.digest}
    if asked.get("imageTag") and asked["imageTag"] in tags:
        out["imageTag"] = asked["imageTag"]
    return out


def _detail(
    cfg: RegistrySettings, row: RegistryRepository, m: RegistryManifest, tags: list[str]
) -> dict[str, Any]:
    return {
        "registryId": cfg.registry_account_id,
        "repositoryName": row.name,
        "imageDigest": m.digest,
        "imageTags": tags,
        "imageSizeInBytes": m.size,
        "imagePushedAt": m.pushed_at.timestamp() if m.pushed_at else 0,
        "imageManifestMediaType": m.media_type,
    }


async def put_image(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    row = await _row(call, caller.registry_prefix, _name(body))
    raw = body.get("imageManifest")
    if not isinstance(raw, str):
        raise Refused("InvalidParameterException", "The image manifest is required, as text.")
    data = raw.encode("utf-8")
    digest = digest_of(data)
    if body.get("imageDigest") and body["imageDigest"] != digest:
        raise Refused(
            "ImageDigestDoesNotMatchException",
            "The manifest does not have the digest it was sent with.",
        )
    tag = body.get("imageTag") or None
    if tag is not None:
        try:
            check_tag(tag)
        except Fault as fault:
            raise _refuse(fault) from None
    media = body.get("imageManifestMediaType", "")
    try:
        await store.put_manifest(
            call.session,
            row,
            "",
            digest,
            media,
            data,
            tag,
            call.now,
            cfg.registry_max_manifest_kb * 1024,
        )
    except Fault as fault:
        raise _refuse(fault) from None
    image_id = {"imageDigest": digest, **({"imageTag": tag} if tag else {})}
    return {
        "image": {
            "registryId": cfg.registry_account_id,
            "repositoryName": row.name,
            "imageId": image_id,
            "imageManifest": raw,
            "imageManifestMediaType": media,
        }
    }


async def list_images(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    row = await _row(call, caller.registry_prefix, _name(body))
    limit = min(int(body.get("maxResults", MAX_RESULTS) or MAX_RESULTS), MAX_RESULTS)
    found = await store.list_manifests(
        call.session, row, "", body.get("nextToken", "") or "", limit + 1
    )
    page = found[:limit]
    ids: list[dict[str, str]] = []
    for m in page:
        tags = await store.tags_of(call.session, row, "", m.digest)
        if not tags:
            ids.append({"imageDigest": m.digest})
        ids.extend({"imageDigest": m.digest, "imageTag": t} for t in tags)
    out: dict[str, Any] = {"imageIds": ids}
    if len(found) > limit:
        out["nextToken"] = page[-1].digest
    return out


async def describe_images(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    row = await _row(call, caller.registry_prefix, _name(body))
    try:
        if body.get("imageIds"):
            found = [await _manifest(call, row, item) for item in body["imageIds"]]
        else:
            limit = min(int(body.get("maxResults", MAX_RESULTS) or MAX_RESULTS), MAX_RESULTS)
            listed = await store.list_manifests(
                call.session, row, "", body.get("nextToken", "") or "", limit + 1
            )
            found = listed[:limit]
    except Fault as fault:
        raise _refuse(fault) from None
    details = [
        _detail(cfg, row, m, await store.tags_of(call.session, row, "", m.digest)) for m in found
    ]
    return {"imageDetails": details}


async def batch_get_image(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    row = await _row(call, caller.registry_prefix, _name(body))
    if body.get("acceptedMediaTypes"):
        raise Refused(
            "InvalidParameterException",
            "Media types are not converted here, so accepted media types are refused.",
        )
    images: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    for item in body.get("imageIds", []):
        try:
            m = await _manifest(call, row, item)
        except Fault as fault:
            failures.append(_failure(item, fault))
            continue
        tags = await store.tags_of(call.session, row, "", m.digest)
        images.append(
            {
                "registryId": cfg.registry_account_id,
                "repositoryName": row.name,
                "imageId": _ref(m, tags, item),
                "imageManifest": m.body.decode("utf-8"),
                "imageManifestMediaType": m.media_type,
            }
        )
    return {"images": images, "failures": failures}


def _failure(item: dict[str, str], fault: Fault) -> dict[str, Any]:
    code = FAILURE.get(fault.kind, "ImageNotFound")
    return {"imageId": item, "failureCode": code, "failureReason": fault.message}


async def batch_delete_image(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    row = await _row(call, caller.registry_prefix, _name(body))
    deleted: list[dict[str, str]] = []
    failures: list[dict[str, Any]] = []
    for item in body.get("imageIds", []):
        try:
            m = await _manifest(call, row, item)
            await store.delete_manifest(call.session, row, "", m.digest)
        except Fault as fault:
            failures.append(_failure(item, fault))
            continue
        deleted.append(
            {
                "imageDigest": m.digest,
                **({"imageTag": item["imageTag"]} if item.get("imageTag") else {}),
            }
        )
    return {"imageIds": deleted, "failures": failures}
