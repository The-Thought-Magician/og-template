"""Database work of the Azure function apps, in the caller's one transaction.

Secret values are encrypted with the server's secret (CLOUD_SECRET) before they are stored, and
decrypted only for the call that asks for them.
"""

import json
from typing import Any

from cryptography.fernet import Fernet
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.compute.tables_azure import AzureFunction, CloudFunctionApp, CloudFunctionSecret
from app.config import Settings


def _box(settings: Settings) -> Fernet:
    try:
        return auth.box(auth.server_secret(settings))
    except ValueError:
        raise Refused(
            "ServiceUnavailable", "Set CLOUD_SECRET on this machine, then try again.", 503
        ) from None


def seal(settings: Settings, text: str) -> str:
    return _box(settings).encrypt(text.encode()).decode()


def unseal(settings: Settings, token: str) -> str:
    return _box(settings).decrypt(token.encode()).decode()


def seal_settings(settings: Settings, values: dict[str, str]) -> str:
    return seal(settings, json.dumps(values, sort_keys=True))


def open_settings(settings: Settings, token: str) -> dict[str, str]:
    if not token:
        return {}
    value: dict[str, str] = json.loads(unseal(settings, token))
    return value


async def find_app(
    session: AsyncSession, subscription: str, group_key: str, name_key: str
) -> CloudFunctionApp | None:
    query = select(CloudFunctionApp).where(
        CloudFunctionApp.subscription_id == subscription,
        CloudFunctionApp.resource_group_key == group_key,
        CloudFunctionApp.name_key == name_key,
    )
    return (await session.execute(query)).scalar_one_or_none()


async def apps_of(
    session: AsyncSession, subscription: str, group_key: str | None
) -> list[CloudFunctionApp]:
    query = select(CloudFunctionApp).where(CloudFunctionApp.subscription_id == subscription)
    if group_key is not None:
        query = query.where(CloudFunctionApp.resource_group_key == group_key)
    query = query.order_by(CloudFunctionApp.name_key)
    return list((await session.execute(query)).scalars())


async def count_apps(session: AsyncSession) -> int:
    return int(
        (await session.execute(select(func.count()).select_from(CloudFunctionApp))).scalar_one()
    )


async def new_app(
    session: AsyncSession, settings: Settings, fields: dict[str, Any], master: str, default: str
) -> CloudFunctionApp:
    row = CloudFunctionApp(**fields)
    session.add(row)
    await session.flush()
    # Made at creation, as Azure does: the master key and one default host key.
    await new_secret(session, settings, row.id, "host", "masterKey", "_master", master)
    await new_secret(session, settings, row.id, "host", "functionKeys", "default", default)
    return row


async def delete_app(session: AsyncSession, app: CloudFunctionApp) -> None:
    await session.delete(app)
    await session.flush()


async def find_function(session: AsyncSession, app_id: int, name_key: str) -> AzureFunction | None:
    query = select(AzureFunction).where(
        AzureFunction.app_id == app_id, AzureFunction.name_key == name_key
    )
    return (await session.execute(query)).scalar_one_or_none()


async def functions_of(session: AsyncSession, app_id: int) -> list[AzureFunction]:
    query = (
        select(AzureFunction).where(AzureFunction.app_id == app_id).order_by(AzureFunction.name_key)
    )
    return list((await session.execute(query)).scalars())


async def count_functions(session: AsyncSession, app_id: int) -> int:
    query = select(func.count()).select_from(AzureFunction).where(AzureFunction.app_id == app_id)
    return int((await session.execute(query)).scalar_one())


async def delete_function(session: AsyncSession, row: AzureFunction) -> None:
    # The keys of a function are kept by scope, not by a foreign key, so they are removed here.
    scope = function_scope(row.name_key)
    await session.execute(
        delete(CloudFunctionSecret).where(
            CloudFunctionSecret.app_id == row.app_id, CloudFunctionSecret.scope == scope
        )
    )
    await session.delete(row)
    await session.flush()


def function_scope(name_key: str) -> str:
    return f"function:{name_key}"


async def find_secret(
    session: AsyncSession, app_id: int, scope: str, kind: str, name: str
) -> CloudFunctionSecret | None:
    query = select(CloudFunctionSecret).where(
        CloudFunctionSecret.app_id == app_id,
        CloudFunctionSecret.scope == scope,
        CloudFunctionSecret.kind == kind,
        CloudFunctionSecret.name == name,
    )
    return (await session.execute(query)).scalar_one_or_none()


async def secrets_of(
    session: AsyncSession, app_id: int, scope: str, kind: str
) -> list[CloudFunctionSecret]:
    query = (
        select(CloudFunctionSecret)
        .where(
            CloudFunctionSecret.app_id == app_id,
            CloudFunctionSecret.scope == scope,
            CloudFunctionSecret.kind == kind,
        )
        .order_by(CloudFunctionSecret.name)
    )
    return list((await session.execute(query)).scalars())


async def count_secrets(session: AsyncSession, app_id: int, scope: str, kind: str) -> int:
    query = (
        select(func.count())
        .select_from(CloudFunctionSecret)
        .where(
            CloudFunctionSecret.app_id == app_id,
            CloudFunctionSecret.scope == scope,
            CloudFunctionSecret.kind == kind,
        )
    )
    return int((await session.execute(query)).scalar_one())


async def new_secret(
    session: AsyncSession,
    settings: Settings,
    app_id: int,
    scope: str,
    kind: str,
    name: str,
    value: str,
) -> None:
    session.add(
        CloudFunctionSecret(
            app_id=app_id, scope=scope, kind=kind, name=name, value_box=seal(settings, value)
        )
    )
    await session.flush()


def secret_value(settings: Settings, row: CloudFunctionSecret) -> str:
    return unseal(settings, row.value_box)
