"""The table operations: CreateTable, DescribeTable, UpdateTable, DeleteTable and ListTables.

A table is one row of `dynamo_tables`, with its indexes, streams and items on related rows. A new
global secondary index is filled from the table's items in the same transaction, so the index
is complete when the call answers; DynamoDB fills it in the background, which is not reproduced.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.data import amazon_keys as keys
from app.cloud.data.amazon_common import (
    Ask,
    Body,
    bool_param,
    list_param,
    lock_table_creates,
    may_use,
    object_param,
    table_arn,
    table_named,
    text_param,
)
from app.cloud.data.amazon_expr import invalid
from app.cloud.data.amazon_shape import (
    MAX_GLOBAL_INDEXES,
    MAX_LOCAL_INDEXES,
    TABLE_CLASSES,
    TABLE_NAME,
    _attribute_names,
    _check_keys,
    _indexes,
    _key_schema,
    _refuse_extras,
    _sse,
    _stream,
    _tags,
    _throughput,
)
from app.cloud.data.settings_amazon import dynamo_settings
from app.cloud.data.tables_amazon import (
    DynamoIndex,
    DynamoIndexItem,
    DynamoItem,
    DynamoStream,
    DynamoTable,
)


def _warm(value: Any) -> dict[str, Any] | None:
    """WarmThroughput as stored: the two whole counts, each at least 1, or none when not given."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise invalid("WarmThroughput is an object.")
    found: dict[str, int] = {}
    for name in ("ReadUnitsPerSecond", "WriteUnitsPerSecond"):
        number = value.get(name)
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise invalid(f"WarmThroughput.{name} is a whole number of at least 1.")
        found[name] = number
    return found


def epoch(when: datetime) -> float:
    return when.timestamp()


async def create_table(ask: Ask) -> Body:
    """Creates a table with its indexes, and answers its description."""
    _refuse_extras(ask.params)
    name = (
        text_param(ask.params, "TableName", required=True, low=3, high=255, pattern=TABLE_NAME)
        or ""
    )
    may_use(ask, name)
    definitions = _attribute_names(
        list_param(ask.params, "AttributeDefinitions", 1, 100, required=True) or []
    )
    schema = _key_schema(ask.params.get("KeySchema"))
    table_hash = schema[0]["AttributeName"]
    globals_ = _indexes(
        ask.params.get("GlobalSecondaryIndexes"), "Global", table_hash, MAX_GLOBAL_INDEXES
    )
    locals_ = _indexes(
        ask.params.get("LocalSecondaryIndexes"), "Local", table_hash, MAX_LOCAL_INDEXES
    )
    _check_keys(definitions, schema, globals_ + locals_)
    billing = ask.params.get("BillingMode", "PROVISIONED")
    if billing not in ("PROVISIONED", "PAY_PER_REQUEST"):
        raise invalid("Unsupported BillingMode")
    provisioned = _throughput(ask.params.get("ProvisionedThroughput"), "Table")
    if billing == "PAY_PER_REQUEST" and provisioned:
        raise invalid(
            "One or more parameter values were invalid: ProvisionedThroughput cannot "
            "be specified when BillingMode is PAY_PER_REQUEST"
        )
    if billing == "PROVISIONED" and not provisioned:
        raise invalid(
            "One or more parameter values were invalid: ReadCapacityUnits and "
            "WriteCapacityUnits must both be specified when BillingMode is PROVISIONED"
        )
    enabled, view = _stream(ask.params.get("StreamSpecification"))
    table_class = ask.params.get("TableClass", "STANDARD")
    if table_class not in TABLE_CLASSES:
        raise invalid("Unsupported TableClass")
    await lock_table_creates(ask.session)
    if await _exists(ask, name):
        raise Refused("ResourceInUseException", f"Table already exists: {name}", 400)
    await _limit_tables(ask)
    table = DynamoTable(
        name=name,
        table_id=str(uuid.uuid4()),
        key_schema=schema,
        attribute_definitions=[{"AttributeName": n, "AttributeType": t} for n, t in definitions],
        billing_mode=billing,
        provisioned=provisioned,
        on_demand=object_param(ask.params, "OnDemandThroughput"),
        warm=_warm(ask.params.get("WarmThroughput")),
        table_class=table_class,
        sse=_sse(ask.params.get("SSESpecification")),
        deletion_protection=bool(bool_param(ask.params, "DeletionProtectionEnabled")),
        stream_enabled=enabled,
        stream_view=view,
        tags=_tags(ask.params.get("Tags")),
        policy=text_param(ask.params, "ResourcePolicy", high=1_000_000),
        policy_revision=None,
        created_at=ask.now,
        updated_at=ask.now,
    )
    ask.session.add(table)
    await ask.session.flush()
    for kind, entries in (("GSI", globals_), ("LSI", locals_)):
        for entry in entries:
            ask.session.add(
                DynamoIndex(
                    table_id=table.id,
                    name=entry["IndexName"],
                    kind=kind,
                    key_schema=entry["KeySchema"],
                    projection=entry["Projection"],
                    provisioned=entry.get("ProvisionedThroughput"),
                )
            )
    await ask.session.flush()
    if enabled:
        await _start_stream(ask, table)
    description = await describe(ask, table)
    return {"TableDescription": description}


async def _exists(ask: Ask, name: str) -> bool:
    found = await ask.session.execute(select(DynamoTable.id).where(DynamoTable.name == name))
    return found.scalar_one_or_none() is not None


async def _limit_tables(ask: Ask) -> None:
    count = await ask.session.execute(select(func.count()).select_from(DynamoTable))
    if count.scalar_one() >= dynamo_settings().max_tables:
        raise Refused(
            "LimitExceededException",
            "Too many tables for this server. Delete one or raise DYNAMO_MAX_TABLES.",
            400,
        )


async def _start_stream(ask: Ask, table: DynamoTable) -> None:
    """A new stream: its label is the time it starts, in UTC, so a later one sorts after it."""
    label = ask.now.strftime("%Y-%m-%dT%H:%M:%S.%f")
    table.stream_label = label
    table.stream_enabled = True
    ask.session.add(
        DynamoStream(table_id=table.id, label=label, view_type=table.stream_view or "KEYS_ONLY")
    )
    await ask.session.flush()


async def describe(ask: Ask, table: DynamoTable) -> Body:
    """A table's description in DynamoDB's shape, with counts taken from the rows now."""
    count, size = await _counts(ask.session, table.id)
    description: Body = {
        "TableName": table.name,
        "TableStatus": table.status,
        "CreationDateTime": epoch(table.created_at),
        "KeySchema": table.key_schema,
        "AttributeDefinitions": table.attribute_definitions,
        "TableArn": table_arn(ask, table.name),
        "TableId": table.table_id,
        "TableSizeBytes": size,
        "ItemCount": count,
        "DeletionProtectionEnabled": table.deletion_protection,
        "TableClassSummary": {"TableClass": table.table_class},
        "ProvisionedThroughput": {
            "NumberOfDecreasesToday": 0,
            "ReadCapacityUnits": table.provisioned.get("ReadCapacityUnits", 0),
            "WriteCapacityUnits": table.provisioned.get("WriteCapacityUnits", 0),
        },
    }
    if table.billing_mode == "PAY_PER_REQUEST":
        description["BillingModeSummary"] = {"BillingMode": "PAY_PER_REQUEST"}
    if table.on_demand:
        description["OnDemandThroughput"] = table.on_demand
    if table.warm:
        description["WarmThroughput"] = table.warm | {"Status": "ACTIVE"}
    if table.sse:
        description["SSEDescription"] = {
            "Status": table.sse["Status"],
            "SSEType": table.sse["SSEType"],
        }
    if table.stream_label:
        description["StreamSpecification"] = {
            "StreamEnabled": table.stream_enabled,
            "StreamViewType": table.stream_view,
        }
        description["LatestStreamLabel"] = table.stream_label
        description["LatestStreamArn"] = f"{description['TableArn']}/stream/{table.stream_label}"
    indexes = await ask.session.execute(
        select(DynamoIndex).where(DynamoIndex.table_id == table.id).order_by(DynamoIndex.id)
    )
    globals_: list[Body] = []
    locals_: list[Body] = []
    for index in indexes.scalars():
        item = await _index_description(ask, table, index)
        (globals_ if index.kind == "GSI" else locals_).append(item)
    if globals_:
        description["GlobalSecondaryIndexes"] = globals_
    if locals_:
        description["LocalSecondaryIndexes"] = locals_
    return description


async def _counts(session: AsyncSession, table_id: int) -> tuple[int, int]:
    found = await session.execute(
        select(func.count(DynamoItem.id), func.coalesce(func.sum(DynamoItem.size), 0)).where(
            DynamoItem.table_id == table_id
        )
    )
    count, size = found.one()
    return int(count), int(size)


async def _index_description(ask: Ask, table: DynamoTable, index: DynamoIndex) -> Body:
    found = await ask.session.execute(
        select(func.count(DynamoIndexItem.id)).where(DynamoIndexItem.index_id == index.id)
    )
    item: Body = {
        "IndexName": index.name,
        "KeySchema": index.key_schema,
        "Projection": index.projection,
        "IndexStatus": index.status,
        "IndexArn": f"{table_arn(ask, table.name)}/index/{index.name}",
        "ItemCount": int(found.scalar_one()),
    }
    if index.provisioned:
        item["ProvisionedThroughput"] = {
            "NumberOfDecreasesToday": 0,
            "ReadCapacityUnits": index.provisioned["ReadCapacityUnits"],
            "WriteCapacityUnits": index.provisioned["WriteCapacityUnits"],
        }
    return item


async def describe_table(ask: Ask) -> Body:
    table = await table_named(ask, _name(ask))
    return {"Table": await describe(ask, table)}


def _name(ask: Ask) -> str:
    return text_param(ask.params, "TableName", required=True, low=1, high=1024) or ""


async def update_table(ask: Ask) -> Body:
    """UpdateTable: billing, capacity, the stream, the table class, protection, and indexes.
    Each global index action is one of Create, Update or Delete."""
    _refuse_extras(ask.params)
    table = await table_named(ask, _name(ask), lock=True)
    protection = bool_param(ask.params, "DeletionProtectionEnabled")
    if protection is not None:
        table.deletion_protection = protection
    billing = ask.params.get("BillingMode")
    if billing is not None:
        if billing not in ("PROVISIONED", "PAY_PER_REQUEST"):
            raise invalid("Unsupported BillingMode")
        table.billing_mode = billing
    if ask.params.get("ProvisionedThroughput") is not None:
        table.provisioned = _throughput(ask.params.get("ProvisionedThroughput"), "Table")
    if ask.params.get("TableClass") is not None:
        if ask.params["TableClass"] not in TABLE_CLASSES:
            raise invalid("Unsupported TableClass")
        table.table_class = ask.params["TableClass"]
    if ask.params.get("SSESpecification") is not None:
        table.sse = _sse(ask.params["SSESpecification"])
    if ask.params.get("OnDemandThroughput") is not None:
        table.on_demand = object_param(ask.params, "OnDemandThroughput")
    if ask.params.get("WarmThroughput") is not None:
        table.warm = _warm(ask.params["WarmThroughput"])
    if ask.params.get("StreamSpecification") is not None:
        await _change_stream(ask, table)
    if ask.params.get("AttributeDefinitions") is not None:
        definitions = _attribute_names(ask.params["AttributeDefinitions"])
        table.attribute_definitions = [
            {"AttributeName": n, "AttributeType": t} for n, t in definitions
        ]
    for action in list_param(ask.params, "GlobalSecondaryIndexUpdates", 0, 5) or []:
        await _index_action(ask, table, action)
    await ask.session.flush()
    return {"TableDescription": await describe(ask, table)}


async def _change_stream(ask: Ask, table: DynamoTable) -> None:
    enabled, view = _stream(ask.params["StreamSpecification"])
    if enabled and table.stream_enabled:
        raise invalid("Table already has an enabled stream")
    if enabled:
        table.stream_view = view
        await _start_stream(ask, table)
    else:
        table.stream_enabled = False


async def _index_action(ask: Ask, table: DynamoTable, action: Any) -> None:
    if not isinstance(action, dict) or len(action) != 1:
        raise invalid("Each GlobalSecondaryIndexUpdates entry needs exactly one action")
    ((kind, body),) = action.items()
    if kind in ("Delete", "Update") and not isinstance(body, dict):
        raise invalid(f"The {kind} action of GlobalSecondaryIndexUpdates is an object.")
    if kind == "Create":
        await _create_index(ask, table, body)
    elif kind == "Delete":
        name = text_param(body, "IndexName", required=True, low=3, high=255) or ""
        index = await _index_named(ask, table, name)
        await ask.session.delete(index)
    elif kind == "Update":
        name = text_param(body, "IndexName", required=True, low=3, high=255) or ""
        index = await _index_named(ask, table, name)
        if body.get("ProvisionedThroughput") is None:
            raise invalid("An index Update needs a ProvisionedThroughput.")
        index.provisioned = _throughput(body["ProvisionedThroughput"], "Index")
    else:
        raise invalid("Unsupported GlobalSecondaryIndexUpdates action")
    await ask.session.flush()


async def _index_named(ask: Ask, table: DynamoTable, name: str) -> DynamoIndex:
    found = await ask.session.execute(
        select(DynamoIndex).where(DynamoIndex.table_id == table.id, DynamoIndex.name == name)
    )
    index = found.scalar_one_or_none()
    if index is None:
        raise Refused("ResourceNotFoundException", "Requested resource not found", 400)
    return index


async def _create_index(ask: Ask, table: DynamoTable, body: Any) -> None:
    if not isinstance(body, dict):
        raise invalid("Invalid Create action")
    entry = _indexes([body], "Global", keys.key_names(table)[0], MAX_GLOBAL_INDEXES)[0]
    existing = await ask.session.execute(
        select(DynamoIndex.id).where(
            DynamoIndex.table_id == table.id, DynamoIndex.name == entry["IndexName"]
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise Refused("ResourceInUseException", "Index already exists", 400)
    definitions = {a["AttributeName"]: a["AttributeType"] for a in table.attribute_definitions}
    for attribute in entry["KeySchema"]:
        if attribute["AttributeName"] not in definitions:
            raise invalid(
                "One or more parameter values were invalid: Attribute name "
                f"{attribute['AttributeName']} is not defined in the attribute "
                "definitions"
            )
    index = DynamoIndex(
        table_id=table.id,
        name=entry["IndexName"],
        kind="GSI",
        key_schema=entry["KeySchema"],
        projection=entry["Projection"],
        provisioned=entry.get("ProvisionedThroughput"),
    )
    ask.session.add(index)
    await ask.session.flush()
    await _backfill(ask, table, index)


def _backfill_fits(count: int) -> None:
    """A new index is filled in the same transaction, so a table past the item limit is refused."""
    cap = dynamo_settings().file_max_items
    if count > cap:
        raise Refused(
            "LimitExceededException",
            f"The table holds more items than the {cap} this server can index at once.",
            400,
        )


async def _backfill(ask: Ask, table: DynamoTable, index: DynamoIndex) -> None:
    """Fills a new index from the items that already exist."""
    count = await ask.session.scalar(
        select(func.count()).select_from(DynamoItem).where(DynamoItem.table_id == table.id)
    )
    _backfill_fits(int(count or 0))
    rows = await ask.session.execute(select(DynamoItem).where(DynamoItem.table_id == table.id))
    for row in rows.scalars():
        parts = keys.parts_from_item(table, row.attrs)
        entry = keys.index_entry(table, index, row.attrs, parts)
        if entry is None:
            continue
        ask.session.add(
            DynamoIndexItem(
                index_id=index.id,
                table_id=table.id,
                base_id=row.id,
                hk=entry["hk"],
                base_hk=entry["base_hk"],
                base_rk_key=entry["base_rk_key"],
                projected=entry["projected"],
                **entry["rk_cols"],
            )
        )
    await ask.session.flush()


async def delete_table(ask: Ask) -> Body:
    table = await table_named(ask, _name(ask), lock=True)
    if table.deletion_protection:
        raise invalid("Resource cannot be deleted as it has deletion protection enabled.")
    description = await describe(ask, table)
    description["TableStatus"] = "DELETING"
    await ask.session.delete(table)
    await ask.session.flush()
    return {"TableDescription": description}


async def list_tables(ask: Ask) -> Body:
    """The tables this key may use, by name, from the start name given."""
    start = text_param(ask.params, "ExclusiveStartTableName", low=3, high=255, pattern=TABLE_NAME)
    limit = ask.params.get("Limit", 100)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise invalid("Limit must be between 1 and 100")
    prefix = ask.caller.table_prefix
    if prefix is None:
        # A key with no table prefix may use no table, so it lists none.
        return {"TableNames": []}
    query = select(DynamoTable.name).where(DynamoTable.name.startswith(prefix, autoescape=True))
    if start is not None:
        query = query.where(DynamoTable.name > start)
    names = list(
        (await ask.session.execute(query.order_by(DynamoTable.name).limit(limit + 1))).scalars()
    )
    body: Body = {"TableNames": names[:limit]}
    if len(names) > limit:
        body["LastEvaluatedTableName"] = names[limit - 1]
    return body
