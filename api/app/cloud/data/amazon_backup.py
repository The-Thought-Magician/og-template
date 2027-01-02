"""On-demand backups, restores from them, and point-in-time restores.

A backup copies the table's definition and its items into backup rows, in the database, in one
statement. A point-in-time restore rebuilds the table as it was at the chosen time: the history
keeps, for each change, the item's image before it, so the state at a time T is the image before
the first change after T, or the current item when nothing changed after T. Both restores write
into a new table, as DynamoDB does, and neither restores streams.
"""

import re
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from app.cloud.call import Refused
from app.cloud.data import amazon_keys as keys
from app.cloud.data import amazon_types as types
from app.cloud.data.amazon_common import (
    Ask,
    Body,
    epoch_time,
    lock_table_creates,
    object_param,
    table_arn,
    table_named,
    text_param,
)
from app.cloud.data.amazon_control import RESTORE_LAG
from app.cloud.data.amazon_expr import invalid
from app.cloud.data.amazon_store import Store, indexes_of
from app.cloud.data.amazon_tables import _limit_tables, describe
from app.cloud.data.settings_amazon import dynamo_settings
from app.cloud.data.tables_amazon import (
    DynamoBackup,
    DynamoBackupItem,
    DynamoIndex,
    DynamoItem,
    DynamoItemChange,
    DynamoTable,
)

NAME = re.compile(r"[a-zA-Z0-9_.-]+")
BACKUP_TYPES = ("USER", "SYSTEM", "AWS_BACKUP", "ALL")


def epoch(when: datetime) -> float:
    return when.timestamp()


def definition_of(table: DynamoTable, indexes: list[DynamoIndex]) -> dict[str, Any]:
    """The part of a table a restore rebuilds: its keys, indexes and settings."""
    return {
        "key_schema": table.key_schema,
        "attribute_definitions": table.attribute_definitions,
        "billing_mode": table.billing_mode,
        "provisioned": table.provisioned,
        "on_demand": table.on_demand,
        "table_class": table.table_class,
        "sse": table.sse,
        "indexes": [
            {
                "name": i.name,
                "kind": i.kind,
                "key_schema": i.key_schema,
                "projection": i.projection,
                "provisioned": i.provisioned,
            }
            for i in indexes
        ],
    }


async def _backup_named(ask: Ask, arn: str) -> DynamoBackup:
    found = await ask.session.execute(select(DynamoBackup).where(DynamoBackup.arn == arn))
    backup = found.scalar_one_or_none()
    if backup is None:
        raise Refused(
            "BackupNotFoundException",
            f"Backup not found for the given BackupARN. BackupARN: {arn}",
            400,
        )
    if not ask.caller.may_use_table(backup.table_name):
        raise Refused(
            "BackupNotFoundException",
            f"Backup not found for the given BackupARN. BackupARN: {arn}",
            400,
        )
    return backup


def _details(backup: DynamoBackup) -> Body:
    return {
        "BackupArn": backup.arn,
        "BackupName": backup.name,
        "BackupSizeBytes": backup.size_bytes,
        "BackupStatus": backup.status,
        "BackupType": "USER",
        "BackupCreationDateTime": epoch(backup.created_at),
    }


async def create_backup(ask: Ask) -> Body:
    table = await table_named(
        ask, text_param(ask.params, "TableName", required=True, low=1, high=1024) or ""
    )
    name = text_param(ask.params, "BackupName", required=True, low=3, high=255, pattern=NAME) or ""
    indexes = await indexes_of(ask.session, table)
    stamp = ask.now.strftime("%Y%m%d%H%M%S")
    arn = f"{table_arn(ask, table.name)}/backup/{stamp}-{uuid.uuid4().hex[:8]}"
    count, size = await _sizes(ask, table)
    _cap_items(count)
    backup = DynamoBackup(
        arn=arn,
        name=name,
        table_name=table.name,
        source_table_id=table.table_id,
        definition=definition_of(table, indexes),
        item_count=count,
        size_bytes=size,
        status="AVAILABLE",
        created_at=ask.now,
    )
    ask.session.add(backup)
    await ask.session.flush()
    rows = await ask.session.execute(
        select(DynamoItem.hk, DynamoItem.rk_key, DynamoItem.attrs).where(
            DynamoItem.table_id == table.id
        )
    )
    for hk, rk_key, attrs in rows.all():
        ask.session.add(DynamoBackupItem(backup_id=backup.id, hk=hk, rk_key=rk_key, attrs=attrs))
    await ask.session.flush()
    return {"BackupDetails": _details(backup)}


def _cap_items(count: int) -> None:
    """A backup and a point-in-time read copy the items of a table in one transaction, so a table
    past the item limit is refused rather than copied in part."""
    cap = dynamo_settings().file_max_items
    if count > cap:
        raise Refused(
            "LimitExceededException",
            f"The table holds more items than the {cap} this server copies at once.",
            400,
        )


async def _sizes(ask: Ask, table: DynamoTable) -> tuple[int, int]:
    found = await ask.session.execute(
        select(func.count(DynamoItem.id), func.coalesce(func.sum(DynamoItem.size), 0)).where(
            DynamoItem.table_id == table.id
        )
    )
    count, size = found.one()
    return int(count), int(size)


async def describe_backup(ask: Ask) -> Body:
    arn = text_param(ask.params, "BackupArn", required=True, low=37, high=1024) or ""
    backup = await _backup_named(ask, arn)
    return {
        "BackupDescription": {
            "BackupDetails": _details(backup),
            "SourceTableDetails": {
                "TableName": backup.table_name,
                "TableId": backup.source_table_id,
                "KeySchema": backup.definition["key_schema"],
                "TableCreationDateTime": epoch(backup.created_at),
                "ItemCount": backup.item_count,
                "TableSizeBytes": backup.size_bytes,
                "BillingMode": backup.definition["billing_mode"],
            },
            "SourceTableFeatureDetails": {},
        }
    }


async def delete_backup(ask: Ask) -> Body:
    arn = text_param(ask.params, "BackupArn", required=True, low=37, high=1024) or ""
    backup = await _backup_named(ask, arn)
    details = _details(backup) | {"BackupStatus": "DELETED"}
    await ask.session.delete(backup)
    await ask.session.flush()
    return {
        "BackupDescription": {
            "BackupDetails": details,
            "SourceTableDetails": {"TableName": backup.table_name},
        }
    }


async def list_backups(ask: Ask) -> Body:
    limit = ask.params.get("Limit", 100)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise invalid("Limit must be between 1 and 100")
    kind = ask.params.get("BackupType", "ALL")
    if kind not in BACKUP_TYPES:
        raise invalid("Unsupported BackupType")
    if kind in ("SYSTEM", "AWS_BACKUP"):
        return {"BackupSummaries": []}
    query = select(DynamoBackup).order_by(DynamoBackup.id)
    name = text_param(ask.params, "TableName", low=1, high=1024)
    if name is not None:
        query = query.where(DynamoBackup.table_name == name)
    prefix = ask.caller.table_prefix
    if prefix is None:
        return {"BackupSummaries": []}
    query = query.where(DynamoBackup.table_name.startswith(prefix, autoescape=True))
    start = text_param(ask.params, "ExclusiveStartBackupArn", low=37, high=1024)
    if start is not None:
        anchor = await _backup_named(ask, start)
        query = query.where(DynamoBackup.id > anchor.id)
    found = list((await ask.session.execute(query.limit(limit + 1))).scalars())
    body: Body = {
        "BackupSummaries": [
            {
                "TableName": b.table_name,
                "TableId": b.source_table_id,
                "TableArn": table_arn(ask, b.table_name),
                "BackupArn": b.arn,
                "BackupName": b.name,
                "BackupCreationDateTime": epoch(b.created_at),
                "BackupStatus": b.status,
                "BackupType": "USER",
                "BackupSizeBytes": b.size_bytes,
            }
            for b in found[:limit]
        ]
    }
    if len(found) > limit:
        body["LastEvaluatedBackupArn"] = found[limit - 1].arn
    return body


async def restore_from_backup(ask: Ask) -> Body:
    arn = text_param(ask.params, "BackupArn", required=True, low=37, high=1024) or ""
    backup = await _backup_named(ask, arn)
    target = (
        text_param(ask.params, "TargetTableName", required=True, low=3, high=255, pattern=NAME)
        or ""
    )
    definition = dict(backup.definition)
    definition = _override(definition, ask.params)
    rows = await ask.session.execute(
        select(DynamoBackupItem).where(DynamoBackupItem.backup_id == backup.id)
    )
    items = [row.attrs for row in rows.scalars()]
    return await _create_copy(ask, target, definition, items)


UNBUILT_OVERRIDES = (
    "GlobalSecondaryIndexOverride",
    "LocalSecondaryIndexOverride",
    "OnDemandThroughputOverride",
    "SSESpecificationOverride",
)


def _capacity(value: object) -> int:
    """A capacity unit count: a whole number of at least 1, as DynamoDB takes it."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise invalid(
            "One or more parameter values were invalid: capacity must be a whole "
            "number of at least 1"
        )
    return value


def _override(definition: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """The billing and throughput overrides a restore may give. The others are refused, not
    ignored: the restored table would not match what the call asked for."""
    for name in UNBUILT_OVERRIDES:
        if params.get(name) is not None:
            raise invalid(f"{name} is not built on this server.")
    mode = params.get("BillingModeOverride")
    if mode is not None:
        if mode not in ("PROVISIONED", "PAY_PER_REQUEST"):
            raise invalid("Unsupported BillingModeOverride")
        definition["billing_mode"] = mode
    throughput = object_param(params, "ProvisionedThroughputOverride")
    if throughput is not None:
        definition["provisioned"] = {
            "ReadCapacityUnits": _capacity(throughput.get("ReadCapacityUnits", 1)),
            "WriteCapacityUnits": _capacity(throughput.get("WriteCapacityUnits", 1)),
        }
    return definition


async def _create_copy(
    ask: Ask, name: str, definition: dict[str, Any], items: list[dict[str, Any]]
) -> Body:
    """A new table from a definition, filled with the given items and their index entries."""
    if not ask.caller.may_use_table(name):
        raise Refused("AccessDeniedException", "Access denied.", 400)
    await lock_table_creates(ask.session)
    existing = await ask.session.execute(select(DynamoTable.id).where(DynamoTable.name == name))
    if existing.scalar_one_or_none() is not None:
        raise Refused("TableAlreadyExistsException", f"Table already exists: {name}", 400)
    await _limit_tables(ask)
    table = DynamoTable(
        name=name,
        table_id=str(uuid.uuid4()),
        key_schema=definition["key_schema"],
        attribute_definitions=definition["attribute_definitions"],
        billing_mode=definition["billing_mode"],
        provisioned=definition["provisioned"] or {},
        on_demand=definition["on_demand"],
        table_class=definition["table_class"],
        sse=definition["sse"],
        created_at=ask.now,
        updated_at=ask.now,
    )
    ask.session.add(table)
    await ask.session.flush()
    for entry in definition["indexes"]:
        ask.session.add(
            DynamoIndex(
                table_id=table.id,
                name=entry["name"],
                kind=entry["kind"],
                key_schema=entry["key_schema"],
                projection=entry["projection"],
                provisioned=entry["provisioned"],
            )
        )
    await ask.session.flush()
    indexes = await indexes_of(ask.session, table)
    store = Store(ask.session, table, indexes, ask.now)
    for item in items:
        parts = keys.parts_from_item(table, item)
        row = await store.lock_row(parts)
        await store.commit(parts, row, types.check_item(item))
    return {"TableDescription": await describe(ask, table)}


async def _state_at(ask: Ask, table: DynamoTable, when: datetime) -> list[dict[str, Any]]:
    """The items as they were at `when`: the image before the first change after it, or the
    current image when nothing changed after it."""
    changed_count = await ask.session.scalar(
        select(func.count())
        .select_from(DynamoItemChange)
        .where(DynamoItemChange.table_id == table.id, DynamoItemChange.changed_at > when)
    )
    _cap_items(int(changed_count or 0))
    _cap_items((await _sizes(ask, table))[0])
    changed = await ask.session.execute(
        select(DynamoItemChange.hk, DynamoItemChange.rk_key, DynamoItemChange.before)
        .where(DynamoItemChange.table_id == table.id, DynamoItemChange.changed_at > when)
        .order_by(
            DynamoItemChange.hk,
            DynamoItemChange.rk_key,
            DynamoItemChange.changed_at,
            DynamoItemChange.id,
        )
    )
    first: dict[tuple[str, str], dict[str, Any] | None] = {}
    for hk, rk_key, before in changed.all():
        first.setdefault((hk, rk_key), before)
    current = await ask.session.execute(select(DynamoItem).where(DynamoItem.table_id == table.id))
    state: list[dict[str, Any]] = []
    for row in current.scalars():
        key = (row.hk, row.rk_key)
        if key in first:
            continue
        state.append(row.attrs)
    for image in first.values():
        if image:
            state.append(image)
    return state


async def restore_to_point(ask: Ask) -> Body:
    source_name = text_param(ask.params, "SourceTableName", low=3, high=255)
    source_arn = text_param(ask.params, "SourceTableArn", low=1, high=1024)
    given = source_name or source_arn
    if given is None:
        raise invalid("SourceTableName or SourceTableArn is required")
    table = await table_named(ask, given)
    target = (
        text_param(ask.params, "TargetTableName", required=True, low=3, high=255, pattern=NAME)
        or ""
    )
    if not table.pitr_enabled or table.pitr_started is None:
        raise Refused(
            "PointInTimeRecoveryUnavailableException",
            "Point in time recovery is not enabled for this table",
            400,
        )
    when = _restore_time(ask, table)
    items = await _state_at(ask, table, when)
    indexes = await indexes_of(ask.session, table)
    definition = definition_of(table, indexes)
    definition = _override(definition, ask.params)
    return await _create_copy(ask, target, definition, items)


def _restore_time(ask: Ask, table: DynamoTable) -> datetime:
    latest = ask.now - RESTORE_LAG
    earliest = max(
        table.pitr_started or latest,
        ask.now - timedelta(days=min(table.pitr_days, dynamo_settings().history_days)),
    )
    if ask.params.get("UseLatestRestorableTime"):
        return latest
    value = ask.params.get("RestoreDateTime")
    if value is None:
        raise invalid("RestoreDateTime is required unless UseLatestRestorableTime is true")
    when = epoch_time(value)
    if when < earliest or when > latest:
        raise Refused(
            "InvalidRestoreTimeException",
            "Invalid restore time specified. Restore "
            "time must be between the earliest and the latest restorable times.",
            400,
        )
    return when
