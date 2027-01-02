"""The Azure Container Registry management calls: registries (create, read, list, update, delete),
the name check,
the admin passwords (list and regenerate), the usage list. A repository of a registry is a row of
the shared registry
store, named `<registry>/<repository>`, and a delete of the registry removes those rows.

Each handler checks its rules and raises an Azure refusal with one plain sentence. A call that needs
a network or a
login of another service is refused by name in azure_registry.py.
"""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute import registry_store as store
from app.cloud.compute.azure_registry_spec import (
    CREDENTIAL_NAMES,
    KIND,
    PROVIDER,
    TYPE,
    check_name,
    clean_registry,
    credentials_json,
    new_passwords,
    registry_json,
    seal,
    unseal,
)
from app.cloud.compute.settings_azure_registry import AzureRegistrySettings
from app.cloud.compute.tables_azure_registry import CloudAcrRegistry
from app.cloud.compute.tables_registry import RegistryRepository

_SETTINGS: AzureRegistrySettings | None = None
DELETE_BATCH = (
    500  # repositories removed per pass, so a registry with many of them is emptied in whole
)
CLOUD = "azure"
SWITCH_OFF = (
    "Azure container registry calls are off on this machine: set CLOUD_AZURE_REGISTRY=true "
    "to use them."
)
ADMIN_OFF = "The admin user is disabled for this registry: turn it on to list its passwords."


def settings() -> AzureRegistrySettings:
    """The service's settings, read once. A test sets its own with `use_settings`."""
    global _SETTINGS
    if _SETTINGS is None:
        _SETTINGS = AzureRegistrySettings()
    return _SETTINGS


def use_settings(value: AzureRegistrySettings | None) -> None:
    global _SETTINGS
    _SETTINGS = value


def switch() -> None:
    if not settings().cloud_azure_registry:
        raise Refused("ServiceUnavailable", SWITCH_OFF, 503)


def may(caller: Caller, name: str) -> bool:
    """A key may use the registries whose name starts with its prefix, in lower case. No prefix, no
    registry."""
    prefix = caller.registry_prefix
    return prefix is not None and name.lower().startswith(prefix.lower())


def _not_found(group: str, name: str) -> Refused:
    return Refused(
        "ResourceNotFound",
        f"The Resource '{PROVIDER}/{KIND}/{name}' under resource group '{group}' was not found.",
        404,
    )


async def _find(session: AsyncSession, caller: Caller, group: str, name: str) -> CloudAcrRegistry:
    row = await session.scalar(
        select(CloudAcrRegistry).where(
            CloudAcrRegistry.name_key == name.lower(),
            CloudAcrRegistry.resource_group_key == group.lower(),
        )
    )
    if row is None or not may(caller, row.name):
        raise _not_found(group, name)
    return row


async def find_registry(
    session: AsyncSession, caller: Caller, group: str, name: str
) -> CloudAcrRegistry:
    """The registry a task or a run belongs to. A name the key may not use is not found, as it is
    for the registry."""
    return await _find(session, caller, group, name)


async def _repos(session: AsyncSession, name: str, limit: int) -> list[RegistryRepository]:
    """The repositories of a registry. Their names are lower case, as every repository name is,
    whatever case the registry has."""
    return await store.list_repos(session, CLOUD, f"{name.lower()}/", "", limit)


async def get(
    call: Call, caller: Caller, subscription: str, group: str, name: str
) -> dict[str, Any]:
    row = await _find(call.session, caller, group, name)
    return registry_json(row, subscription, settings())


async def list_(call: Call, caller: Caller, subscription: str, group: str | None) -> dict[str, Any]:
    query = select(CloudAcrRegistry).order_by(CloudAcrRegistry.name_key)
    if group is not None:
        query = query.where(CloudAcrRegistry.resource_group_key == group.lower())
    rows = await call.session.scalars(query)
    items = [registry_json(row, subscription, settings()) for row in rows if may(caller, row.name)]
    return {"value": items}


async def put(
    call: Call, caller: Caller, subscription: str, group: str, name: str, body: dict[str, Any]
) -> tuple[int, dict[str, Any]]:
    """Creates a registry with its two passwords, or changes an existing one in its group. Azure
    answers 201 or 200."""
    check_name(name)
    if not may(caller, name):
        raise Refused("AuthorizationFailed", "This key may not use that registry name.", 403)
    clean = clean_registry(body)
    cfg = settings()
    row = await call.session.scalar(
        select(CloudAcrRegistry).where(CloudAcrRegistry.name_key == name.lower())
    )
    if row is not None:
        if row.resource_group_key != group.lower():
            raise Refused(
                "RegistryNameAlreadyExists", f"The registry name {name} is already taken.", 409
            )
        if row.location != clean["location"]:
            raise Refused(
                "InvalidRequestContent", "The location of a registry cannot be changed.", 400
            )
        row.sku = clean["sku"]
        row.tags = clean["tags"]
        row.body = clean["properties"]
        await call.session.flush()
        return 200, registry_json(row, subscription, cfg)
    held = int(await call.session.scalar(select(func.count()).select_from(CloudAcrRegistry)) or 0)
    if held >= cfg.cloud_azure_registry_max:
        raise Refused(
            "QuotaExceeded",
            f"This machine already has {cfg.cloud_azure_registry_max} registries, "
            "the most allowed.",
            409,
        )
    row = CloudAcrRegistry(
        subscription_id=subscription,
        resource_group=group,
        resource_group_key=group.lower(),
        name=name,
        name_key=name.lower(),
        location=clean["location"],
        sku=clean["sku"],
        tags=clean["tags"],
        body=clean["properties"],
        sealed_passwords=seal(call.settings, new_passwords()),
    )
    call.session.add(row)
    await call.session.flush()
    await call.session.refresh(row)
    return 201, registry_json(row, subscription, cfg)


async def patch(
    call: Call, caller: Caller, subscription: str, group: str, name: str, body: dict[str, Any]
) -> dict[str, Any]:
    """Changes the tags, the SKU and the properties that a registry takes after it is made."""
    row = await _find(call.session, caller, group, name)
    for key in body:
        if key not in ("tags", "sku", "properties"):
            raise Refused(
                "InvalidRequestContent", f'"{str(key)[:40]}" cannot be changed on a registry.', 400
            )
    current = {**row.body}
    if "properties" in body:
        merged = clean_registry(
            {"location": row.location, "properties": {**current, **(body["properties"] or {})}}
        )
        current = merged["properties"]
    row.body = current
    if "tags" in body:
        row.tags = clean_registry({"location": row.location, "tags": body["tags"]})["tags"]
    if "sku" in body:
        row.sku = clean_registry({"location": row.location, "sku": body["sku"]})["sku"]
    await call.session.flush()
    return registry_json(row, subscription, settings())


async def delete(call: Call, caller: Caller, subscription: str, group: str, name: str) -> None:
    """Deletes a registry and the repositories it holds in the shared store. Their blobs go once
    nothing reads them."""
    row = await _find(call.session, caller, group, name)
    while repos := await _repos(call.session, row.name, DELETE_BATCH):
        for repo in repos:
            await store.delete_repo(call.session, repo, True)
        await call.session.flush()
    await call.session.delete(row)
    await call.session.flush()


async def check_name_available(session: AsyncSession, body: dict[str, Any]) -> dict[str, Any]:
    """Whether a name is free and valid. An invalid name and a taken name are both answered, as
    Azure does."""
    name = body.get("name")
    if body.get("type") != TYPE:
        raise Refused(
            "InvalidRequestContent",
            "The type of the name check is Microsoft.ContainerRegistry/registries.",
            400,
        )
    if not isinstance(name, str):
        raise Refused("InvalidRequestContent", "The name is text.", 400)
    try:
        check_name(name)
    except Refused:
        return {
            "nameAvailable": False,
            "reason": "Invalid",
            "message": "The registry name must be 5 to 50 letters and digits.",
        }
    taken = await session.scalar(
        select(CloudAcrRegistry.id).where(CloudAcrRegistry.name_key == name.lower())
    )
    if taken is not None:
        return {
            "nameAvailable": False,
            "reason": "AlreadyExists",
            "message": f"The registry name {name} is already taken.",
        }
    return {"nameAvailable": True}


async def list_credentials(call: Call, caller: Caller, group: str, name: str) -> dict[str, Any]:
    row = await _find(call.session, caller, group, name)
    if not row.body.get("adminUserEnabled"):
        raise Refused("AdminUserDisabled", ADMIN_OFF, 400)
    return credentials_json(row.name, unseal(call.settings, row.sealed_passwords))


async def regenerate(
    call: Call, caller: Caller, group: str, name: str, body: dict[str, Any]
) -> dict[str, Any]:
    row = await _find(call.session, caller, group, name)
    if not row.body.get("adminUserEnabled"):
        raise Refused("AdminUserDisabled", ADMIN_OFF, 400)
    which = body.get("name")
    if which not in CREDENTIAL_NAMES:
        raise Refused(
            "InvalidRequestContent", "The password to regenerate is password or password2.", 400
        )
    passwords = unseal(call.settings, row.sealed_passwords)
    passwords[which] = new_passwords()[which]
    row.sealed_passwords = seal(call.settings, passwords)
    await call.session.flush()
    return credentials_json(row.name, passwords)


async def usages(call: Call, caller: Caller, group: str, name: str) -> dict[str, Any]:
    row = await _find(call.session, caller, group, name)
    limit = settings().cloud_azure_registry_max_repos
    held = len(await _repos(call.session, row.name, limit + 1))
    return {
        "value": [
            {
                "name": {"value": "Repositories", "localizedValue": "Repositories"},
                "limit": limit,
                "currentValue": min(held, limit),
                "unit": "Count",
            }
        ]
    }
