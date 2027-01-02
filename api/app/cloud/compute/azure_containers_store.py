"""Database work of the Azure container and virtual machine calls, in the caller's one transaction.

Secret values are encrypted with the server's secret (CLOUD_SECRET) before they are stored, and
decrypted only
for the call that needs them. Host ports come from one range on 127.0.0.1, and no two resources
share one.
"""

import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.compute.tables_azure_containers import (
    CloudContainerApp,
    CloudContainerEnvironment,
    CloudContainerGroup,
)
from app.cloud.compute.tables_azure_vms import CloudVirtualMachine
from app.cloud.containers.settings_containers import ContainerSettings
from app.config import Settings

SECRET_REFUSED = "The stored secret values cannot be read with this CLOUD_SECRET."


def _box(settings: Settings) -> Fernet:
    try:
        return auth.box(auth.server_secret(settings))
    except ValueError:
        raise Refused(
            "ServiceUnavailable", "Set CLOUD_SECRET on this machine, then try again.", 503
        ) from None


def seal(settings: Settings, values: dict[str, str]) -> str:
    """Secret values as one encrypted text. Empty values are stored as an empty text, with no key
    needed."""
    if not values:
        return ""
    return _box(settings).encrypt(json.dumps(values).encode()).decode()


def unseal(settings: Settings, sealed: str) -> dict[str, str]:
    if not sealed:
        return {}
    try:
        values = json.loads(_box(settings).decrypt(sealed.encode()).decode())
    except (InvalidToken, ValueError):
        raise Refused("ServiceUnavailable", SECRET_REFUSED, 503) from None
    return {str(key): str(value) for key, value in values.items()}


async def find(
    session: AsyncSession, model: Any, subscription: str, group_key: str, name_key: str
) -> Any:
    query = select(model).where(
        model.subscription_id == subscription,
        model.resource_group_key == group_key,
        model.name_key == name_key,
    )
    return (await session.execute(query)).scalar_one_or_none()


async def find_environment(
    session: AsyncSession, subscription: str, group_key: str, name_key: str
) -> Any:
    return await find(session, CloudContainerEnvironment, subscription, group_key, name_key)


async def list_rows(
    session: AsyncSession, model: Any, subscription: str | None, group_key: str | None
) -> list[Any]:
    """Rows of one kind, by subscription and group when given, sorted by name so every page reads
    the same."""
    query = select(model).order_by(model.name_key)
    if subscription is not None:
        query = query.where(model.subscription_id == subscription)
    if group_key is not None:
        query = query.where(model.resource_group_key == group_key)
    return list((await session.scalars(query)).all())


async def count_rows(session: AsyncSession, model: Any) -> int:
    """All rows of one kind on this machine, across subscriptions: the limits are for the whole
    machine."""
    return int((await session.execute(select(func.count()).select_from(model))).scalar_one())


async def used_ports(session: AsyncSession) -> set[int]:
    ports: set[int] = set()
    for model in (CloudContainerApp, CloudContainerGroup, CloudVirtualMachine):
        for mapping in (await session.scalars(select(model.host_ports))).all():
            ports.update(int(port) for port in (mapping or {}).values())
    return ports


def take_ports(
    used: set[int], container_ports: list[int], settings: ContainerSettings
) -> dict[str, int]:
    """Gives each container port the lowest free host port in the range. Keys are text, because JSON
    keys are."""
    taken: dict[str, int] = {}
    for port in container_ports:
        host = next(
            (
                p
                for p in range(settings.container_port_min, settings.container_port_max + 1)
                if p not in used
            ),
            None,
        )
        if host is None:
            raise Refused(
                "QuotaExceeded", "Every host port for containers on this machine is taken.", 409
            )
        used.add(host)
        taken[str(port)] = host
    return taken
