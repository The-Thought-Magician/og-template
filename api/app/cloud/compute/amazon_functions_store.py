"""The database side of the Lambda calls: finding, listing and writing functions, versions and
aliases.

Each call runs in the one transaction of the request, so a refused call leaves nothing behind.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.compute.amazon_functions_common import function_arn, not_found
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.compute.tables_compute import CloudFunction, CloudFunctionAlias, CloudFunctionVersion


def new_revision() -> str:
    """A new RevisionId, which changes with each update, so a call can ask that nothing else
    changed."""
    return str(uuid.uuid4())


async def find(session: AsyncSession, name: str) -> CloudFunction | None:
    return (
        await session.execute(select(CloudFunction).where(CloudFunction.name == name))
    ).scalar_one_or_none()


async def need(
    session: AsyncSession, settings: ComputeSettings, region: str, name: str
) -> CloudFunction:
    """The function, or the cloud's not-found answer with the ARN it looked for."""
    row = await find(session, name)
    if row is None:
        arn = function_arn(settings, region, name)
        raise not_found(f"Function not found: {arn}")
    return row


async def all_functions(session: AsyncSession) -> list[CloudFunction]:
    rows = await session.execute(select(CloudFunction).order_by(CloudFunction.name))
    return list(rows.scalars())


async def reserved_total(session: AsyncSession) -> int:
    """All concurrency reserved by the functions, so the account's numbers can be shown."""
    total = (
        await session.execute(select(func.coalesce(func.sum(CloudFunction.reserved), 0)))
    ).scalar_one()
    return int(total)


async def get_version(
    session: AsyncSession, row: CloudFunction, number: int
) -> CloudFunctionVersion | None:
    q = select(CloudFunctionVersion).where(
        CloudFunctionVersion.function_id == row.id,
        CloudFunctionVersion.number == number,
    )
    return (await session.execute(q)).scalar_one_or_none()


async def versions_of(session: AsyncSession, row: CloudFunction) -> list[CloudFunctionVersion]:
    q = (
        select(CloudFunctionVersion)
        .where(CloudFunctionVersion.function_id == row.id)
        .order_by(CloudFunctionVersion.number)
    )
    return list((await session.execute(q)).scalars())


async def get_alias(
    session: AsyncSession, row: CloudFunction, name: str
) -> CloudFunctionAlias | None:
    q = select(CloudFunctionAlias).where(
        CloudFunctionAlias.function_id == row.id, CloudFunctionAlias.name == name
    )
    return (await session.execute(q)).scalar_one_or_none()


async def aliases_of(session: AsyncSession, row: CloudFunction) -> list[CloudFunctionAlias]:
    q = (
        select(CloudFunctionAlias)
        .where(CloudFunctionAlias.function_id == row.id)
        .order_by(CloudFunctionAlias.name)
    )
    return list((await session.execute(q)).scalars())


@dataclass(frozen=True)
class View:
    """One version of a function as a call sees it: $LATEST, or a number, with its config and
    code."""

    version: str
    config: dict[str, Any]
    code: bytes | None
    sha256: str
    size: int
    revision: str
    description: str
    when: datetime


def latest_view(row: CloudFunction) -> View:
    return View(
        version="$LATEST",
        config=dict(row.config),
        code=row.code,
        sha256=row.code_sha256,
        size=row.code_size,
        revision=row.revision,
        description=str(row.config.get("description", "")),
        when=row.updated_at,
    )


async def view_of(
    session: AsyncSession,
    settings: ComputeSettings,
    region: str,
    row: CloudFunction,
    qualifier: str | None,
) -> View:
    """The view a qualifier names: none or $LATEST is the function itself, a number is a version,
    and an alias
    names the version it points at. A version that is not there is the cloud's not-found answer."""
    if qualifier in (None, "$LATEST"):
        return latest_view(row)
    if qualifier.isdigit():
        number = int(qualifier)
        version = await get_version(session, row, number)
        if version is None:
            raise not_found(
                f"Function not found: {function_arn(settings, region, row.name, qualifier)}"
            )
        return View(
            str(number),
            dict(version.config),
            version.code,
            version.code_sha256,
            version.code_size,
            "",
            version.description,
            version.created_at,
        )
    alias = await get_alias(session, row, qualifier)
    if alias is None:
        raise not_found(
            f"Function not found: {function_arn(settings, region, row.name, qualifier)}"
        )
    return await view_of(session, settings, region, row, alias.version)


async def publish(
    session: AsyncSession, row: CloudFunction, description: str, now: datetime
) -> CloudFunctionVersion:
    """Copies $LATEST into the next version number. An unchanged $LATEST gives back the last
    version."""
    existing = await versions_of(session, row)
    last = existing[-1] if existing else None
    if (
        last is not None
        and last.code_sha256 == row.code_sha256
        and last.config == row.config
        and last.description == description
    ):
        return last
    number = (last.number + 1) if last is not None else 1
    version = CloudFunctionVersion(
        function_id=row.id,
        number=number,
        config=dict(row.config),
        code=row.code,
        code_sha256=row.code_sha256,
        code_size=row.code_size,
        description=description,
        created_at=now,
    )
    session.add(version)
    await session.flush()
    return version
