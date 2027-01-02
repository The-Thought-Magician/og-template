"""OCIR management: the rules of a repository body and the JSON that Oracle's Artifacts service
shows for a repository and
for an image. A repository is a row of the shared registry store, named `namespace/name`, so the OCI
data plane (the
`/v2/` calls) reads the same rows that these calls make.
"""

import re
from datetime import datetime
from typing import Any

from app.cloud.compute.tables_registry import RegistryRepository
from app.cloud.topics import oracle_shape as sh

NAME = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+")
MAX_NAME = 255
MAX_README = 4096
MAX_TAGS = 16 * 1024
IMAGE_PREFIX = "ocid1.containerimage.oc1..m"
# The body keys this machine builds. Any other key is refused by name, never accepted and ignored.
CREATE_KEYS = frozenset(
    {
        "compartmentId",
        "displayName",
        "isImmutable",
        "isPublic",
        "readme",
        "freeformTags",
        "definedTags",
        "repositoryType",
        "isTopLevel",
    }
)
UPDATE_KEYS = frozenset({"isImmutable", "isPublic", "readme", "freeformTags", "definedTags"})
LATER = {
    "upstreamUrl": "Pull-through repositories, which need a network to the upstream registry",
    "upstreamUsername": "Pull-through repositories, which need a network to the upstream registry",
    "upstreamSecretId": "Pull-through repositories, which need a network to the upstream registry",
    "multiRegionPeers": "Multi-region repositories",
}


def check_display_name(value: Any) -> str:
    if not isinstance(value, str) or len(value) > MAX_NAME or not NAME.fullmatch(value):
        raise sh.invalid(
            "The display name is namespace/name: lower-case letters, digits, dots, dashes or "
            "underscores."
        )
    return value


def check_body(body: dict[str, Any], allowed: frozenset[str]) -> None:
    for key in body:
        if key in LATER:
            raise sh.unsupported(LATER[key])
        if key not in allowed:
            raise sh.invalid(f'The field "{str(key)[:40]}" is not built on this machine.')


def flags_of(body: dict[str, Any], defaults: dict[str, Any]) -> dict[str, Any]:
    """The boolean and text fields of a body, with the defaults of a new repository where a field is
    not sent."""
    out = dict(defaults)
    for key in ("isImmutable", "isPublic", "isTopLevel"):
        if key in body:
            if not isinstance(body[key], bool):
                raise sh.invalid(f"{key} is true or false.")
            out[key] = body[key]
    if "readme" in body:
        if body["readme"] is not None and (
            not isinstance(body["readme"], str) or len(body["readme"]) > MAX_README
        ):
            raise sh.invalid(f"The readme is text of at most {MAX_README} characters.")
        out["readme"] = body["readme"] or ""
    for key in ("freeformTags", "definedTags"):
        if key in body:
            if body[key] is not None and (
                not isinstance(body[key], dict) or len(str(body[key])) > MAX_TAGS
            ):
                raise sh.invalid(f"{key} is an object of at most {MAX_TAGS} bytes.")
            out[key] = body[key] or {}
    return out


def repo_type_ok(body: dict[str, Any]) -> None:
    value = body.get("repositoryType", "STANDARD")
    if value != "STANDARD":
        raise sh.unsupported(f"The {value} repository type")


def ocid_of(row: RegistryRepository) -> str:
    return str(row.config.get("id", ""))


def repo_json(row: RegistryRepository, image_count: int) -> dict[str, Any]:
    """A repository as Oracle's Artifacts service shows it. The counts are read from the shared
    store by the caller."""
    cfg = row.config
    return {
        "id": ocid_of(row),
        "compartmentId": cfg.get("compartmentId", ""),
        "displayName": row.name,
        "namespace": row.name.split("/", 1)[0],
        "repositoryType": "STANDARD",
        "isTopLevel": bool(cfg.get("isTopLevel", False)),
        "isPublic": bool(cfg.get("isPublic", False)),
        "isImmutable": bool(cfg.get("isImmutable", False)),
        "readme": cfg.get("readme", ""),
        "imageCount": image_count,
        "layerCount": 0,
        "layersSizeInBytes": 0,
        "billableSizeInGbs": 0,
        "lifecycleState": "AVAILABLE",
        "timeCreated": row.created_at.isoformat() if row.created_at else "",
        "timeLastPushed": None,
        "createdBy": cfg.get("createdBy", ""),
        "freeformTags": cfg.get("freeformTags", {}),
        "definedTags": cfg.get("definedTags", {}),
        "systemTags": {},
    }


def image_id(manifest_id: int) -> str:
    """The image's id: our manifest's number, so a get or a delete finds the same row."""
    return f"{IMAGE_PREFIX}{manifest_id}"


def image_number(ocid: str) -> int:
    """The manifest number of an image id. Any other text is not an image id of this machine."""
    if not ocid.startswith(IMAGE_PREFIX) or not ocid[len(IMAGE_PREFIX) :].isdigit():
        raise sh.not_found()
    return int(ocid[len(IMAGE_PREFIX) :])


def image_json(
    repo: RegistryRepository,
    manifest_id: int,
    digest: str,
    tags: list[str],
    pushed: datetime | None,
    size: int,
) -> dict[str, Any]:
    version = tags[0] if tags else ""
    return {
        "id": image_id(manifest_id),
        "compartmentId": repo.config.get("compartmentId", ""),
        "repositoryId": ocid_of(repo),
        "repositoryName": repo.name,
        "displayName": f"{repo.name}:{version}" if version else f"{repo.name}@{digest}",
        "digest": digest,
        "version": version,
        "lifecycleState": "AVAILABLE",
        "timeCreated": pushed.isoformat() if pushed else "",
        "layerCount": 0,
        "layersSizeInBytes": size,
        "freeformTags": {},
        "definedTags": {},
        "systemTags": {},
    }
