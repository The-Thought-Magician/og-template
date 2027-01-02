"""Table settings and the account calls: time to live, point-in-time recovery settings, tags,
resource policies, limits, endpoints, and the describe and list calls for features this server
does not hold (global tables, bulk operations, Kinesis destinations and Contributor Insights).
Those answer as DynamoDB does when nothing exists, and their changing calls are refused in
amazon_refused.py. Exports and imports are in amazon_files.py.
"""

import uuid
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import delete

from app.cloud.auth import public_url
from app.cloud.call import Refused
from app.cloud.data.amazon_common import (
    Ask,
    Body,
    bool_param,
    int_param,
    list_param,
    object_param,
    table_named,
    text_param,
)
from app.cloud.data.amazon_expr import invalid
from app.cloud.data.settings_amazon import dynamo_settings
from app.cloud.data.tables_amazon import DynamoItemChange, DynamoTable

# Five minutes before now is the latest a point-in-time restore can reach (AWS docs).
RESTORE_LAG = timedelta(minutes=5)
TAG_LIMIT = 50
POLICY_LIMIT = 20_480
# Account and table capacity limits. The docs fetched did not confirm these numbers.
ACCOUNT_READ = 80_000
ACCOUNT_WRITE = 80_000
TABLE_READ = 40_000
TABLE_WRITE = 40_000


def _table_name(ask: Ask) -> str:
    return text_param(ask.params, "TableName", required=True, low=1, high=1024) or ""


async def describe_time_to_live(ask: Ask) -> Body:
    table = await table_named(ask, _table_name(ask))
    status = "ENABLED" if table.ttl_enabled else "DISABLED"
    description: Body = {"TimeToLiveStatus": status}
    if table.ttl_attribute:
        description["AttributeName"] = table.ttl_attribute
    return {"TimeToLiveDescription": description}


async def update_time_to_live(ask: Ask) -> Body:
    table = await table_named(ask, _table_name(ask), lock=True)
    spec = object_param(ask.params, "TimeToLiveSpecification", required=True) or {}
    enabled = bool_param(spec, "Enabled")
    if enabled is None:
        raise invalid("Enabled is required in TimeToLiveSpecification")
    name = text_param(spec, "AttributeName", required=True, low=1, high=255) or ""
    if enabled:
        table.ttl_enabled = True
        table.ttl_attribute = name
    elif table.ttl_attribute != name:
        raise invalid("Time to live is not enabled on this attribute")
    else:
        table.ttl_enabled = False
    await ask.session.flush()
    return {"TimeToLiveSpecification": {"Enabled": enabled, "AttributeName": name}}


async def describe_continuous_backups(ask: Ask) -> Body:
    table = await table_named(ask, _table_name(ask))
    return {"ContinuousBackupsDescription": _continuous(ask, table)}


def _continuous(ask: Ask, table: DynamoTable) -> Body:
    enabled = bool(table.pitr_enabled)
    status = "ENABLED" if enabled else "DISABLED"
    point: Body = {"PointInTimeRecoveryStatus": status, "RecoveryPeriodInDays": table.pitr_days}
    if enabled and table.pitr_started is not None:
        earliest = max(table.pitr_started, ask.now - timedelta(days=table.pitr_days))
        point["EarliestRestorableDateTime"] = earliest.timestamp()
        point["LatestRestorableDateTime"] = (ask.now - RESTORE_LAG).timestamp()
    return {"ContinuousBackupsStatus": status, "PointInTimeRecoveryDescription": point}


async def update_continuous_backups(ask: Ask) -> Body:
    table = await table_named(ask, _table_name(ask), lock=True)
    spec = object_param(ask.params, "PointInTimeRecoverySpecification", required=True) or {}
    enabled = bool_param(spec, "PointInTimeRecoveryEnabled")
    if enabled is None:
        raise invalid("PointInTimeRecoveryEnabled is required")
    days = int_param(spec, "RecoveryPeriodInDays", 1, dynamo_settings().history_days)
    if days is not None:
        table.pitr_days = days
    if enabled and not table.pitr_enabled:
        table.pitr_enabled = True
        table.pitr_started = ask.now
    elif not enabled and table.pitr_enabled:
        table.pitr_enabled = False
        table.pitr_started = None
        await ask.session.execute(
            delete(DynamoItemChange).where(DynamoItemChange.table_id == table.id)
        )
    await ask.session.flush()
    return {"ContinuousBackupsDescription": _continuous(ask, table)}


async def _arn_table(ask: Ask, *, lock: bool = False) -> DynamoTable:
    """The table a ResourceArn names. A change locks it, so two changes to its tags or policy
    run one after the other and neither loses the other's write."""
    arn = text_param(ask.params, "ResourceArn", required=True, low=1, high=1283) or ""
    return await table_named(ask, arn, lock=lock)


def _tags_in(ask: Ask) -> dict[str, str]:
    tags = list_param(ask.params, "Tags", 1, TAG_LIMIT, required=True) or []
    found: dict[str, str] = {}
    for tag in tags:
        key = text_param(tag, "Key", required=True, low=1, high=128) or ""
        found[key] = text_param(tag, "Value", required=True, low=0, high=256) or ""
    return found


async def tag_resource(ask: Ask) -> Body:
    table = await _arn_table(ask, lock=True)
    merged = dict(table.tags or {}) | _tags_in(ask)
    if len(merged) > TAG_LIMIT:
        raise Refused("LimitExceededException", "Too many tags on this resource", 400)
    table.tags = merged
    await ask.session.flush()
    return {}


async def untag_resource(ask: Ask) -> Body:
    table = await _arn_table(ask, lock=True)
    keys_ = list_param(ask.params, "TagKeys", 1, TAG_LIMIT, required=True) or []
    table.tags = {k: v for k, v in (table.tags or {}).items() if k not in keys_}
    await ask.session.flush()
    return {}


async def list_tags_of_resource(ask: Ask) -> Body:
    table = await _arn_table(ask)
    tags = [{"Key": k, "Value": v} for k, v in (table.tags or {}).items()]
    return {"Tags": tags}


async def put_resource_policy(ask: Ask) -> Body:
    table = await _arn_table(ask, lock=True)
    policy = text_param(ask.params, "Policy", required=True, low=1, high=POLICY_LIMIT) or ""
    expected = text_param(ask.params, "ExpectedRevisionId", low=1, high=255)
    if expected is not None and table.policy_revision != expected:
        raise invalid("The provided expected revision ID does not match the current policy")
    table.policy = policy
    table.policy_revision = str(uuid.uuid4())
    await ask.session.flush()
    return {"RevisionId": table.policy_revision}


async def get_resource_policy(ask: Ask) -> Body:
    table = await _arn_table(ask)
    if table.policy is None:
        raise Refused("PolicyNotFoundException", "Policy not found", 400)
    return {"Policy": table.policy, "RevisionId": table.policy_revision}


async def delete_resource_policy(ask: Ask) -> Body:
    table = await _arn_table(ask, lock=True)
    if table.policy is None:
        raise Refused("PolicyNotFoundException", "Policy not found", 400)
    expected = text_param(ask.params, "ExpectedRevisionId", low=1, high=255)
    if expected is not None and table.policy_revision != expected:
        raise invalid("The provided expected revision ID does not match the current policy")
    table.policy = None
    table.policy_revision = None
    await ask.session.flush()
    return {}


async def describe_limits(ask: Ask) -> Body:
    return {
        "AccountMaxReadCapacityUnits": ACCOUNT_READ,
        "AccountMaxWriteCapacityUnits": ACCOUNT_WRITE,
        "TableMaxReadCapacityUnits": TABLE_READ,
        "TableMaxWriteCapacityUnits": TABLE_WRITE,
    }


async def describe_endpoints(ask: Ask) -> Body:
    host = urlsplit(public_url(ask.settings)).netloc
    return {"Endpoints": [{"Address": host, "CachePeriodInMinutes": 1440}]}


async def describe_contributor_insights(ask: Ask) -> Body:
    table = await table_named(ask, _table_name(ask))
    return {
        "TableName": table.name,
        "ContributorInsightsStatus": "DISABLED",
        "ContributorInsightsRuleList": [],
    }


async def list_contributor_insights(ask: Ask) -> Body:
    name = text_param(ask.params, "TableName", low=1, high=1024)
    if name is not None:
        await table_named(ask, name)
    return {"ContributorInsightsSummaries": []}


async def describe_replica_auto_scaling(ask: Ask) -> Body:
    table = await table_named(ask, _table_name(ask))
    return {
        "TableAutoScalingDescription": {
            "TableName": table.name,
            "TableStatus": "ACTIVE",
            "Replicas": [],
        }
    }


async def describe_kinesis(ask: Ask) -> Body:
    table = await table_named(ask, _table_name(ask))
    return {"TableName": table.name, "KinesisDataStreamDestinations": []}


async def describe_global_table(ask: Ask) -> Body:
    raise Refused("GlobalTableNotFoundException", "Global table not found", 400)


async def list_global_tables(ask: Ask) -> Body:
    return {"GlobalTables": []}


async def describe_bulk(ask: Ask) -> Body:
    """DescribeBulkOperation: no bulk operation exists on this server, so the arn is not found."""
    text_param(ask.params, "BulkOperationArn", required=True, low=37, high=1024)
    raise Refused("ResourceNotFoundException", "Requested resource not found", 400)


async def cancel_bulk(ask: Ask) -> Body:
    """CancelBulkOperation: as describe_bulk, since no bulk operation can be cancelled here."""
    text_param(ask.params, "BulkOperationArn", required=True, low=37, high=1024)
    raise Refused("ResourceNotFoundException", "Requested resource not found", 400)


async def list_bulk(ask: Ask) -> Body:
    return {"BulkOperationSummaries": []}
