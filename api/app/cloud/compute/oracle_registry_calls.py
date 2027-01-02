"""The OCIR management calls: repositories (create, read, list, update, delete, change compartment),
images (read, list,
delete) and the container configuration. Each handler raises Oracle's refusal with one plain
sentence.

A repository is a row of the shared registry store, named `namespace/name`; the pushes and pulls of
the OCI data plane
read and write the same row. A repository that is created on its first push is not built: the flag
is kept false.
"""

from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.compute import registry_store as store
from app.cloud.compute.oracle_registry_spec import (
    CREATE_KEYS,
    UPDATE_KEYS,
    check_body,
    check_display_name,
    flags_of,
    image_json,
    image_number,
    ocid_of,
    repo_json,
    repo_type_ok,
)
from app.cloud.compute.registry_errors import Fault
from app.cloud.compute.settings_oracle_registry import OracleRegistrySettings
from app.cloud.compute.tables_registry import RegistryManifest, RegistryRepository
from app.cloud.topics import oracle_shape as sh
from app.cloud.topics.oracle_shape import Req

_SETTINGS: OracleRegistrySettings | None = None
CLOUD = "oracle"
NAMESPACE_OFF = "The namespace of a repository name must be this machine's namespace."
FIRST_PUSH = (
    "Creating a repository on its first push is not built on this machine: "
    "create the repository first."
)


def settings() -> OracleRegistrySettings:
    """The service's settings, read once. A test sets its own with `use_settings`."""
    global _SETTINGS
    if _SETTINGS is None:
        _SETTINGS = OracleRegistrySettings()
    return _SETTINGS


def use_settings(value: OracleRegistrySettings | None) -> None:
    global _SETTINGS
    _SETTINGS = value


def _prefix(req: Req) -> str | None:
    return req.caller.registry_prefix


def _may(req: Req, name: str) -> bool:
    prefix = _prefix(req)
    return prefix is not None and name.startswith(prefix)


def _owned(req: Req, row: RegistryRepository) -> bool:
    return row.cloud == CLOUD and row.key_id.partition("/")[0] == req.scope and _may(req, row.name)


async def _repo(req: Req, ocid: str) -> RegistryRepository:
    row = await req.session.scalar(
        select(RegistryRepository).where(
            RegistryRepository.cloud == CLOUD, RegistryRepository.config["id"].astext == ocid
        )
    )
    if row is None or not _owned(req, row):
        raise sh.not_found()
    return row


async def _image_count(req: Req, row: RegistryRepository) -> int:
    return len(
        await store.list_images_of(req.session, row, "", settings().oracle_registry_max_repos * 100)
    )


async def _repo_view(req: Req, row: RegistryRepository) -> Any:
    return sh.reply(req, 200, repo_json(row, await _image_count(req, row)))


def _fault(fault: Fault) -> Refused:
    """The shared store's faults, as Oracle's refusals: a taken name is a conflict, a full machine a
    limit."""
    if fault.kind == "repo_exists":
        return sh.conflict(fault.message)
    if fault.kind == "limit":
        return Refused("LimitExceeded", fault.message, 400)
    return sh.invalid(fault.message)


async def create(req: Req) -> Any:
    check_body(req.body, CREATE_KEYS)
    repo_type_ok(req.body)
    compartment = sh.text_of(req.body, "compartmentId", required=True)
    name = check_display_name(req.body.get("displayName"))
    if name.split("/", 1)[0] != settings().oracle_registry_namespace:
        raise sh.invalid(NAMESPACE_OFF)
    if not _may(req, name):
        raise sh.not_found()
    flags = flags_of(
        req.body,
        {
            "isImmutable": False,
            "isPublic": False,
            "isTopLevel": False,
            "readme": "",
            "freeformTags": {},
            "definedTags": {},
        },
    )
    config = {
        "id": sh.new_id("containerrepo"),
        "compartmentId": compartment,
        "createdBy": req.caller.key_id,
        **flags,
    }
    try:
        row = await store.create_repo(
            req.session,
            name,
            CLOUD,
            req.caller.key_id,
            config,
            settings().oracle_registry_max_repos,
        )
    except Fault as fault:
        raise _fault(fault) from None
    return sh.reply(req, 200, repo_json(row, 0))


async def get(req: Req, ocid: str) -> Any:
    return await _repo_view(req, await _repo(req, ocid))


async def list_(req: Req) -> Any:
    compartment = req.query.get("compartmentId")
    if not compartment:
        raise sh.invalid("compartmentId is required to list repositories.")
    sh.refuse_sorting(req)
    prefix = _prefix(req)
    if prefix is None:
        return sh.reply(req, 200, {"items": []})
    rows = await store.list_repos(
        req.session, CLOUD, prefix, "", settings().oracle_registry_max_repos
    )
    items = [
        row for row in rows if _owned(req, row) and row.config.get("compartmentId") == compartment
    ]
    for key in ("displayName", "repositoryId"):
        if key in req.query:
            wanted = req.query[key]
            items = [
                row
                for row in items
                if (row.name if key == "displayName" else ocid_of(row)) == wanted
            ]
    after = sh.after_of(req)
    items = [row for row in items if not after or row.name > after]
    shown, headers = sh.page(items, lambda row: row.name, sh.limit_of(req))
    return sh.reply(
        req,
        200,
        {"items": [repo_json(row, await _image_count(req, row)) for row in shown]},
        headers,
    )


async def update(req: Req, ocid: str) -> Any:
    row = await _repo(req, ocid)
    check_body(req.body, UPDATE_KEYS)
    current = {
        "isImmutable": row.config.get("isImmutable", False),
        "isPublic": row.config.get("isPublic", False),
    }
    current.update(
        readme=row.config.get("readme", ""),
        freeformTags=row.config.get("freeformTags", {}),
        definedTags=row.config.get("definedTags", {}),
        isTopLevel=row.config.get("isTopLevel", False),
    )
    row.config = {**row.config, **flags_of(req.body, current)}
    await req.session.flush()
    return await _repo_view(req, row)


async def delete(req: Req, ocid: str) -> Any:
    row = await _repo(req, ocid)
    await store.delete_repo(req.session, row, True)
    await req.session.flush()
    return sh.reply(req, 204)


async def change_compartment(req: Req, ocid: str) -> Any:
    row = await _repo(req, ocid)
    check_body(req.body, frozenset({"compartmentId"}))
    compartment = sh.text_of(req.body, "compartmentId", required=True)
    row.config = {**row.config, "compartmentId": compartment}
    await req.session.flush()
    return sh.reply(req, 204)


async def _image_row(req: Req, ocid: str) -> tuple[RegistryManifest, RegistryRepository]:
    manifest = await req.session.get(RegistryManifest, image_number(ocid))
    if manifest is None:
        raise sh.not_found()
    row = await req.session.get(RegistryRepository, manifest.repository_id)
    if row is None or not _owned(req, row):
        raise sh.not_found()
    return manifest, row


async def _image_view(
    req: Req, manifest: RegistryManifest, row: RegistryRepository
) -> dict[str, Any]:
    tags = await store.tags_of(req.session, row, manifest.image, manifest.digest)
    return image_json(row, manifest.id, manifest.digest, tags, manifest.pushed_at, manifest.size)


async def get_image(req: Req, ocid: str) -> Any:
    manifest, row = await _image_row(req, ocid)
    return sh.reply(req, 200, await _image_view(req, manifest, row))


async def _manifests_after(
    req: Req, row: RegistryRepository, after: int, limit: int
) -> list[RegistryManifest]:
    """Every manifest of the repository, in the order it was pushed. A push to the repository's own
    name has no image name, so the store's listing of named images would hide it."""
    query = select(RegistryManifest).where(
        RegistryManifest.repository_id == row.id, RegistryManifest.id > after
    )
    return list(await req.session.scalars(query.order_by(RegistryManifest.id).limit(limit)))


async def list_images(req: Req) -> Any:
    """The images of the repositories the key may see, in the order they were pushed, with an
    optional repository filter."""
    sh.refuse_sorting(req)
    prefix = _prefix(req)
    if prefix is None:
        return sh.reply(req, 200, {"items": []})
    repos = [
        row
        for row in await store.list_repos(
            req.session, CLOUD, prefix, "", settings().oracle_registry_max_repos
        )
        if _owned(req, row)
    ]
    if "repositoryId" in req.query:
        repos = [row for row in repos if ocid_of(row) == req.query["repositoryId"]]
    if "repositoryName" in req.query:
        repos = [row for row in repos if row.name == req.query["repositoryName"]]
    limit = sh.limit_of(req)
    token = sh.after_of(req)
    after = int(token) if token.isdigit() else 0
    pairs: list[tuple[RegistryManifest, RegistryRepository]] = []
    for row in repos:
        pairs += [(m, row) for m in await _manifests_after(req, row, after, limit + 1)]
    pairs.sort(key=lambda pair: pair[0].id)
    shown, headers = sh.page(pairs, lambda pair: str(pair[0].id), limit)
    items = [await _image_view(req, manifest, row) for manifest, row in shown]
    return sh.reply(req, 200, {"items": items}, headers)


async def delete_image(req: Req, ocid: str) -> Any:
    manifest, row = await _image_row(req, ocid)
    await store.delete_manifest(req.session, row, manifest.image, manifest.digest)
    await req.session.flush()
    return sh.reply(req, 204)


async def configuration(req: Req) -> Any:
    if not req.query.get("compartmentId"):
        raise sh.invalid("compartmentId is required.")
    return sh.reply(
        req,
        200,
        {
            "namespace": settings().oracle_registry_namespace,
            "isRepositoryCreatedOnFirstPush": False,
        },
    )


async def update_configuration(req: Req) -> Any:
    check_body(req.body, frozenset({"isRepositoryCreatedOnFirstPush"}))
    if req.body.get("isRepositoryCreatedOnFirstPush") is True:
        raise sh.unsupported(FIRST_PUSH)
    return await configuration(req)
