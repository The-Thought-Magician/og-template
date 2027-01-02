"""Amazon ECR's repository calls: create, describe, delete, tags, mutability, and the login token.

A repository name is the whole name, so a key may only make and see names that start with its
prefix. Lifecycle rules,
repository policies, scanning and encryption with a key are not run here, so those calls are refused
in amazon_registry.py.
"""

import base64
from typing import Any

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute import registry_store as store
from app.cloud.compute.registry_errors import Fault, to_refused
from app.cloud.compute.registry_names import check_name
from app.cloud.compute.registry_tokens import ACTIONS, issue
from app.cloud.compute.settings_registry import RegistrySettings
from app.cloud.compute.tables_registry import RegistryRepository

CLOUD = "amazon"
MAX_RESULTS = 100


CODES = {
    "name_invalid": "InvalidParameterException",
    "tag_invalid": "InvalidTagParameterException",
    "repo_unknown": "RepositoryNotFoundException",
    "repo_exists": "RepositoryAlreadyExistsException",
    "repo_not_empty": "RepositoryNotEmptyException",
    "manifest_unknown": "ImageNotFoundException",
    "tag_unknown": "ImageNotFoundException",
    "manifest_invalid": "InvalidParameterException",
    "manifest_blob_unknown": "LayersNotFoundException",
    "digest_invalid": "ImageDigestDoesNotMatchException",
    "tag_immutable": "ImageTagAlreadyExistsException",
    "size_invalid": "LimitExceededException",
    "limit": "LimitExceededException",
    "denied": "RepositoryNotFoundException",
    "other": "ServerException",
}


def _refuse(fault: Fault) -> Refused:
    return to_refused(fault, CODES)


def arn(cfg: RegistrySettings, name: str) -> str:
    return f"arn:aws:ecr:{cfg.registry_region}:{cfg.registry_account_id}:repository/{name}"


def repo_json(cfg: RegistrySettings, row: RegistryRepository) -> dict[str, Any]:
    cfg_row = row.config or {}
    host = cfg.registry_base_url.split("://", 1)[1]
    return {
        "repositoryArn": arn(cfg, row.name),
        "registryId": cfg.registry_account_id,
        "repositoryName": row.name,
        "repositoryUri": f"{host}/{row.name}",
        "createdAt": row.created_at.timestamp() if row.created_at else 0,
        "imageTagMutability": "IMMUTABLE" if cfg_row.get("immutable_tags") else "MUTABLE",
        "imageScanningConfiguration": {"scanOnPush": False},
        "encryptionConfiguration": {"encryptionType": "AES256"},
    }


def owned(caller_prefix: str | None, name: str) -> None:
    """A name outside the key's prefix is not there, as far as this key can tell."""
    if not caller_prefix or not name.startswith(caller_prefix):
        raise Fault("repo_unknown", "The repository does not exist.", 404)


def _name(body: dict[str, Any]) -> str:
    name = body.get("repositoryName")
    if not isinstance(name, str):
        raise Fault("name_invalid", "The repository name is required.")
    return check_name(name)


async def _row(call: Call, prefix: str | None, name: str) -> RegistryRepository:
    owned(prefix, name)
    row = await store.repo_named(call.session, name)
    if row is None or row.cloud != CLOUD:
        raise Fault("repo_unknown", "The repository does not exist.", 404)
    return row


async def create_repository(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    name = _name(body)
    prefix = caller.registry_prefix
    if not prefix or not name.startswith(prefix):
        raise Refused(
            "InvalidParameterException",
            "This key may only make repositories whose name starts with its prefix.",
        )
    scan = body.get("imageScanningConfiguration") or {}
    if scan.get("scanOnPush"):
        raise Refused(
            "InvalidParameterException",
            "Scan on push needs a scanner this machine does not run, so it is refused.",
        )
    enc = body.get("encryptionConfiguration") or {}
    if enc.get("encryptionType", "AES256") != "AES256":
        raise Refused(
            "InvalidParameterException",
            "Only AES256 encryption is kept here; a KMS key is refused.",
        )
    if body.get("imageTagMutabilityExclusionFilters"):
        raise Refused(
            "InvalidParameterException",
            "Exclusion filters for tag mutability are not run here, so they are refused.",
        )
    mutability = body.get("imageTagMutability", "MUTABLE")
    if mutability not in ("MUTABLE", "IMMUTABLE"):
        raise Refused(
            "InvalidParameterException", "The tag mutability is MUTABLE or IMMUTABLE here."
        )
    config: dict[str, Any] = {
        "immutable_tags": mutability == "IMMUTABLE",
        "tags": _tags(body.get("tags", [])),
    }
    try:
        row = await store.create_repo(
            call.session, name, CLOUD, caller.key_id, config, cfg.registry_max_repos
        )
    except Fault as fault:
        raise _refuse(fault) from None
    return {"repository": repo_json(cfg, row)}


def _tags(items: list[dict[str, str]]) -> dict[str, str]:
    """ECR's tags are a list of Key and Value pairs; they are kept as a map, with the keys
    unique."""
    out: dict[str, str] = {}
    for item in items:
        key, value = item.get("Key", ""), item.get("Value", "")
        if not key or len(key) > 128 or len(value) > 256:
            raise Refused(
                "InvalidParameterException",
                "A tag key is 1 to 128 characters and a value at most 256.",
            )
        out[key] = value
    if len(out) > 50:
        raise Refused("TooManyTagsException", "A repository takes at most 50 tags.")
    return out


async def describe_repositories(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    names = body.get("repositoryNames")
    after = body.get("nextToken", "") or ""
    limit = min(int(body.get("maxResults", MAX_RESULTS) or MAX_RESULTS), MAX_RESULTS)
    if names is not None:
        rows = [await _row(call, caller.registry_prefix, name) for name in names]
        return {"repositories": [repo_json(cfg, row) for row in rows]}
    prefix = caller.registry_prefix
    if not prefix:
        return {"repositories": []}
    rows = await store.list_repos(call.session, CLOUD, prefix, after, limit + 1)
    page = rows[:limit]
    out: dict[str, Any] = {"repositories": [repo_json(cfg, row) for row in page]}
    if len(rows) > limit:
        out["nextToken"] = page[-1].name
    return out


async def delete_repository(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    row = await _row(call, caller.registry_prefix, _name(body))
    try:
        await store.delete_repo(call.session, row, bool(body.get("force", False)))
    except Fault as fault:
        raise _refuse(fault) from None
    return {"repository": repo_json(cfg, row)}


async def get_authorization_token(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    """The login: a base64 of `AWS:<token>`, as docker expects, with the registry's own address."""
    ids = body.get("registryIds") or []
    if any(str(item) != cfg.registry_account_id for item in ids):
        raise Refused(
            "InvalidParameterException", "Only this machine's own registry id is answered."
        )
    try:
        token, expires = await issue(
            call.session,
            key_id=caller.key_id,
            cloud=CLOUD,
            prefix=caller.registry_prefix,
            now=call.now,
            hours=cfg.registry_token_hours,
            actions=ACTIONS,
        )
    except Fault as fault:
        raise _refuse(fault) from None
    password = base64.b64encode(f"AWS:{token}".encode()).decode()
    return {
        "authorizationData": [
            {
                "authorizationToken": password,
                "expiresAt": expires.timestamp(),
                "proxyEndpoint": cfg.registry_base_url,
            }
        ]
    }


async def tag_resource(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    row = await _row(call, caller.registry_prefix, _arn_name(body.get("resourceArn", ""), cfg))
    merged = {**(row.config.get("tags") or {}), **_tags(body.get("tags", []))}
    if len(merged) > 50:
        raise Refused("TooManyTagsException", "A repository takes at most 50 tags.")
    row.config = {**row.config, "tags": merged}
    await call.session.flush()
    return {}


async def untag_resource(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    row = await _row(call, caller.registry_prefix, _arn_name(body.get("resourceArn", ""), cfg))
    keys = set(body.get("tagKeys", []))
    row.config = {
        **row.config,
        "tags": {k: v for k, v in (row.config.get("tags") or {}).items() if k not in keys},
    }
    await call.session.flush()
    return {}


async def list_tags_for_resource(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    row = await _row(call, caller.registry_prefix, _arn_name(body.get("resourceArn", ""), cfg))
    tags = row.config.get("tags") or {}
    return {"tags": [{"Key": k, "Value": v} for k, v in tags.items()]}


def _arn_name(resource: str, cfg: RegistrySettings) -> str:
    """The repository name inside an ECR ARN of this machine's own account and region."""
    head = f"arn:aws:ecr:{cfg.registry_region}:{cfg.registry_account_id}:repository/"
    if not resource.startswith(head):
        raise Fault("repo_unknown", "The repository does not exist.", 404)
    return resource[len(head) :]


async def put_image_tag_mutability(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    row = await _row(call, caller.registry_prefix, _name(body))
    value = body.get("imageTagMutability")
    if value not in ("MUTABLE", "IMMUTABLE"):
        raise Refused(
            "InvalidParameterException", "The tag mutability is MUTABLE or IMMUTABLE here."
        )
    if body.get("imageTagMutabilityExclusionFilters"):
        raise Refused(
            "InvalidParameterException",
            "Exclusion filters for tag mutability are not run here, so they are refused.",
        )
    row.config = {**row.config, "immutable_tags": value == "IMMUTABLE"}
    await call.session.flush()
    return {
        "registryId": cfg.registry_account_id,
        "repositoryName": row.name,
        "imageTagMutability": value,
    }


async def describe_registry(
    call: Call, caller: Caller, body: dict[str, Any], cfg: RegistrySettings
) -> dict[str, Any]:
    return {"registryId": cfg.registry_account_id, "replicationConfiguration": {"rules": []}}
