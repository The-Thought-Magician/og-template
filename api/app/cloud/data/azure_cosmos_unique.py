"""Unique key constraints of a Cosmos container.

A document may not repeat a value of a constraint within its logical partition. A constraint is
one or more paths. A missing path counts as null, and null takes part, so only one document in a
partition may lack it. Values are compared exactly, as canonical JSON, so they are case-sensitive.

Each value is one row of AzureUniqueKey, under a unique index, so one value belongs to one
document. A write holds the container's row lock (see azure_cosmos_items), so the check and the
insert of one write run in turn with every other write of the container.
"""

import hashlib
import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.cloud.data.azure_errors import Failure, cosmos
from app.cloud.data.tables_azure import AzureContainer, AzureItem, AzureUniqueKey

MAX_CONSTRAINTS = 10
MAX_PATHS = 16
CONFLICT = "Resource with specified ID, name, or unique index already exists."

Live = Callable[[AzureItem, AzureContainer, datetime], bool]


def _bad(message: str) -> Failure:
    return cosmos("BadRequest", message, 400)


def parse_policy(body: dict[str, Any]) -> list[list[str]]:
    """The unique key constraints of a container body, checked. No policy gives none."""
    policy = body.get("uniqueKeyPolicy")
    if policy is None or policy == {}:
        return []
    if not isinstance(policy, dict):
        raise _bad("The unique key policy is an object.")
    keys = policy.get("uniqueKeys", [])
    if not isinstance(keys, list):
        raise _bad("The unique keys of a policy are a list.")
    if len(keys) > MAX_CONSTRAINTS:
        raise _bad(f"A unique key policy holds at most {MAX_CONSTRAINTS} constraints.")
    constraints: list[list[str]] = []
    for key in keys:
        paths = key.get("paths") if isinstance(key, dict) else None
        if not isinstance(paths, list) or not paths:
            raise _bad("A unique key needs a list of paths.")
        if not all(_path_ok(path) for path in paths):
            raise _bad("A unique key path starts with / and names fields, such as /email.")
        constraints.append(list(paths))
    if sum(len(paths) for paths in constraints) > MAX_PATHS:
        raise _bad(f"A unique key policy holds at most {MAX_PATHS} paths.")
    return constraints


def _path_ok(path: Any) -> bool:
    # Wildcards belong to indexing paths, not to unique keys.
    return isinstance(path, str) and path.startswith("/") and len(path) > 1 and "*" not in path


def body_of(constraints: list[list[str]]) -> dict[str, Any]:
    """The policy as a container body shows it, or an empty dict when there is none."""
    if not constraints:
        return {}
    return {"uniqueKeys": [{"paths": list(paths)} for paths in constraints]}


def canonical(values: list[Any]) -> str:
    return json.dumps(values, sort_keys=True, separators=(",", ":"))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _value(doc: dict[str, Any], path: str) -> Any:
    """The value at a path, or None when a step is missing: a missing path is null."""
    value: Any = doc
    for step in path.split("/")[1:]:
        if not isinstance(value, dict) or step not in value:
            return None
        value = value[step]
    return value


def _digests(doc: dict[str, Any], constraints: list[list[str]]) -> list[str]:
    return [_digest(canonical([_value(doc, path) for path in paths])) for paths in constraints]


def _own(container: AzureContainer, item_id: str, pk_hash: str) -> list[ColumnElement[bool]]:
    return [
        AzureUniqueKey.account == container.account,
        AzureUniqueKey.database == container.database,
        AzureUniqueKey.container == container.id,
        AzureUniqueKey.pk_hash == pk_hash,
        AzureUniqueKey.item_id == item_id,
    ]


async def store(
    session: AsyncSession,
    container: AzureContainer,
    doc: dict[str, Any],
    item_id: str,
    pk: str,
    now: datetime,
    live: Live,
) -> None:
    """Checks a document against the constraints of its partition and records its values.

    A value held by a document that has expired is released here, because an expired document
    is gone. A value held by a live document of another id is a conflict.
    """
    pk_hash = _digest(pk)
    await session.execute(delete(AzureUniqueKey).where(*_own(container, item_id, pk_hash)))
    if not container.unique_keys:
        return
    values = _digests(doc, container.unique_keys)
    for number, digest in enumerate(values):
        await _check_value(session, container, number, pk, pk_hash, digest, item_id, now, live)
    await _insert(session, container, item_id, pk, pk_hash, values)


async def _check_value(
    session: AsyncSession,
    container: AzureContainer,
    number: int,
    pk: str,
    pk_hash: str,
    digest: str,
    item_id: str,
    now: datetime,
    live: Live,
) -> None:
    found = await session.scalars(
        select(AzureUniqueKey).where(
            AzureUniqueKey.account == container.account,
            AzureUniqueKey.database == container.database,
            AzureUniqueKey.container == container.id,
            AzureUniqueKey.constraint_no == number,
            AzureUniqueKey.pk_hash == pk_hash,
            AzureUniqueKey.value_hash == digest,
            AzureUniqueKey.item_id != item_id,
        )
    )
    for row in found.all():
        holder = await session.get(
            AzureItem,
            (container.account, container.database, container.id, row.pk, row.item_id),
        )
        if holder is not None and live(holder, container, now):
            raise cosmos("Conflict", CONFLICT, 409)
        await session.delete(row)
    await session.flush()


async def _insert(
    session: AsyncSession,
    container: AzureContainer,
    item_id: str,
    pk: str,
    pk_hash: str,
    values: list[str],
) -> None:
    rows = [
        AzureUniqueKey(
            account=container.account,
            database=container.database,
            container=container.id,
            constraint_no=number,
            pk_hash=pk_hash,
            value_hash=digest,
            pk=pk,
            item_id=item_id,
        )
        for number, digest in enumerate(values)
    ]
    # The values were checked above, and the container's row is locked for this write, so no
    # other writer can take one of them in between.
    session.add_all(rows)
    await session.flush()


async def forget(session: AsyncSession, container: AzureContainer, item_id: str, pk: str) -> None:
    """Releases the values of a document that is deleted."""
    await session.execute(delete(AzureUniqueKey).where(*_own(container, item_id, _digest(pk))))


async def drop(session: AsyncSession, container: AzureContainer) -> None:
    """Releases every value of a container that is deleted."""
    await session.execute(
        delete(AzureUniqueKey).where(
            AzureUniqueKey.account == container.account,
            AzureUniqueKey.database == container.database,
            AzureUniqueKey.container == container.id,
        )
    )
