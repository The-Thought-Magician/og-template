"""Tags of RDS and ElastiCache resources, found by their ARN.

An ARN names the service, region, account and resource type, such as
`arn:aws:rds:<region>:<account>:db:<name>` or
`arn:aws:elasticache:<region>:<account>:cluster:<name>`.
The region and account must be this server's, or the call is refused. A key may tag only what it
may see: for another key's name, the answer is not-found.
"""

from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.sql.amazon_common import Ask, may_use, tag_list
from app.cloud.sql.amazon_query import MAX_TAGS
from app.cloud.sql.tables_sql_amazon import (
    CloudSqlInstance,
    CloudSqlParameterGroup,
    CloudSqlSnapshot,
)

# The resource types each kind names in its ARNs, and the table that holds each one.
TYPES: dict[str, dict[str, type]] = {
    "rds": {"db": CloudSqlInstance, "snapshot": CloudSqlSnapshot, "pg": CloudSqlParameterGroup},
    "elasticache": {
        "cluster": CloudSqlInstance,
        "snapshot": CloudSqlSnapshot,
        "parametergroup": CloudSqlParameterGroup,
    },
}
BAD_ARN = {"rds": "InvalidParameterValue", "elasticache": "InvalidARN"}


async def _resource(ask: Ask, arn: str, lock: bool = False) -> Any:
    """The row an ARN names. A writer takes the row lock, so two tag calls on one resource run one
    after the other and neither loses the other's tags."""
    parts = arn.split(":", 6)
    if len(parts) != 7 or parts[0] != "arn" or parts[1] != "aws" or parts[2] != ask.kind:
        raise Refused(BAD_ARN[ask.kind], f"{arn} is not an ARN of this service.", 400)
    region, account, kind_name, name = parts[3], parts[4], parts[5], parts[6]
    if region != ask.settings.cloud_region or account != ask.settings.cloud_account_id:
        raise Refused(BAD_ARN[ask.kind], "The ARN's region or account is not this server's.", 400)
    table = TYPES[ask.kind].get(kind_name)
    if table is None:
        raise Refused(BAD_ARN[ask.kind], f"{kind_name} is not a resource this service has.", 400)
    statement = select(table).where(table.kind == ask.kind, table.name == name)  # type: ignore[attr-defined]
    if lock:
        statement = statement.with_for_update()
    row = await ask.session.scalar(statement)
    if row is None or not may_use(ask, name):
        raise Refused("ResourceNotFound", f"{arn} was not found.", 404)
    return row


async def add_tags(ask: Ask) -> None:
    p = ask.params
    p.reject({"ResourceName", "Tags"}, {})
    row = await _resource(ask, p.text("ResourceName", required=True) or "", lock=True)
    merged = dict(row.tags) | p.tags()
    if len(merged) > MAX_TAGS:
        raise Refused(
            "TagQuotaPerResourceExceeded", f"A resource holds at most {MAX_TAGS} tags.", 400
        )
    row.tags = merged
    return None


async def remove_tags(ask: Ask) -> None:
    p = ask.params
    p.reject({"ResourceName", "TagKeys"}, {})
    row = await _resource(ask, p.text("ResourceName", required=True) or "", lock=True)
    keys = p.texts("TagKeys")
    row.tags = {key: value for key, value in row.tags.items() if key not in keys}
    return None


async def list_tags(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject({"ResourceName", "Filters"}, {"Filters": "filters are not run on this server."})
    row = await _resource(ask, p.text("ResourceName", required=True) or "")
    return {"TagList": tag_list(row.tags)}
