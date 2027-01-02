"""The operations that only store a setting and read it back: policies, lookup tables, dashboards,
insight rules, query definitions and the like. The monitor does not act on these; it keeps what
the client sent, so a client that writes a setting and reads it back gets it again.

Each operation is one of four verbs over a kind of stored item: put, get, list and remove. The
key of an item is a member of the request (an ARN is cut to its name). Nothing here reads the
key's monitor prefix except through `Ctx.allow`, so a key only sees names it may use. The name a
prefix is checked against is the last member of a joined key, so a policy type is never checked.
"""

import uuid
from collections.abc import Callable
from typing import Any

from app.cloud.monitor.amazon_base import (
    Ctx,
    Handler,
    item_delete,
    item_get,
    item_list,
    item_put,
    key_of,
)
from app.cloud.monitor.common import Problem

Key = Callable[[dict[str, Any]], str]
# Our limits, not AWS's: the tags one resource keeps, and the names one call may name.
MAX_TAGS = 50
MAX_NAMES = 100


def checked_name(name: str) -> str:
    """The part of a stored key that a monitor prefix is checked against: the last member of a
    joined key, and the whole key of any other."""
    return name.rsplit(":", 1)[-1]


def resource_name(arn: str) -> str:
    """The name at the end of a resource ARN: after its last colon, and after its last slash."""
    return arn.rsplit(":", 1)[-1].rsplit("/", 1)[-1]


def scan_prefix(ctx: Ctx, asked: str) -> str | None:
    """The name prefix a read may use in the query: the one asked for, or the key's own when that
    is longer and starts with the one asked for. None when the two do not agree, so the key sees
    nothing it asked for. A key without a monitor prefix sees nothing at all."""
    own = ctx.caller.monitor_prefix
    if own is None:
        return None
    if asked.startswith(own):
        return asked
    if own.startswith(asked):
        return own
    return None


def names_of(raw: Any, limit: int = MAX_NAMES) -> list[str]:
    """A list of names, each a string, with at least one and at most `limit` of them."""
    if (
        not isinstance(raw, list)
        or not 1 <= len(raw) <= limit
        or not all(isinstance(item, str) and item for item in raw)
    ):
        raise Problem("invalid", f"A list of names holds 1 to {limit} names.")
    return list(raw)


def tag_keys(raw: Any) -> set[str]:
    """A list of tag keys, checked for its type and its size."""
    if (
        not isinstance(raw, list)
        or len(raw) > MAX_TAGS
        or not all(isinstance(item, str) for item in raw)
    ):
        raise Problem("invalid", f"Tag keys are a list of at most {MAX_TAGS} strings.")
    return set(raw)


def merge_tags(current: dict[str, str], new: dict[str, str]) -> dict[str, str]:
    """The tags a resource keeps after a tag call, refused when they would be more than allowed."""
    merged = {**current, **new}
    if len(merged) > MAX_TAGS:
        raise Problem("invalid", f"A resource keeps at most {MAX_TAGS} tags.")
    return merged


def _name_of(value: str) -> str:
    """The name a reference stands for: an ARN is cut to its last part, and the ':*' that ends a log
    group ARN is dropped first."""
    return key_of(value.removesuffix(":*"))


def member(name: str) -> Key:
    """The key is a member of the request. An ARN is cut to its last part."""

    def key(body: dict[str, Any]) -> str:
        value = body.get(name)
        if not isinstance(value, str) or not value:
            raise Problem("invalid", f"The member {name} is required.")
        return _name_of(value)

    return key


def joined(*names: str) -> Key:
    """A key made of several members, joined with a colon. No member may hold a colon."""

    def key(body: dict[str, Any]) -> str:
        parts = [str(body.get(name, "")) for name in names]
        if any(":" in part for part in parts):
            raise Problem("invalid", "A key member may not hold a colon.")
        return ":".join(parts)

    return key


def put(kind: str, key: Key, mode: str = "put") -> Handler:
    """Stores the request as the item. `create` refuses an item that exists, `update` refuses one
    that does not, and `put` does either."""

    async def run(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
        name = key(body)
        ctx.allow(checked_name(name))
        current = await item_get(ctx.session, ctx.region, kind, name)
        if mode == "create" and current is not None:
            raise Problem("exists", "The item already exists.")
        if mode == "update" and current is None:
            raise Problem("missing", "The item does not exist.")
        # An update keeps what the request does not name, such as the name a listing shows.
        settings = (
            {**current.settings, **body} if mode == "update" and current is not None else dict(body)
        )
        await item_put(ctx.session, ctx.region, kind, name, settings, ctx.now)
        return {}

    return run


def put_with_new_id(kind: str, key: Key) -> Handler:
    """Like put, but a request without its id gets a new one, and the answer gives it back."""
    store = put(kind, key)

    async def run(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
        if not body.get("queryDefinitionId"):
            body = {**body, "queryDefinitionId": str(uuid.uuid4())}
        await store(ctx, body)
        return {"queryDefinitionId": body["queryDefinitionId"]}

    return run


def get(kind: str, key: Key, wrap: str | None = None) -> Handler:
    async def run(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
        name = key(body)
        ctx.allow(checked_name(name))
        item = await item_get(ctx.session, ctx.region, kind, name)
        if item is None:
            raise Problem("missing", "The item does not exist.")
        stored = dict(item.settings)
        return {wrap: stored} if wrap else stored

    return run


def listing(kind: str, wrap: str, prefix: str | None = None, field: str | None = None) -> Handler:
    """Lists the items the key may see, at most the store's limit. `prefix` is a member of the
    request
    that the names (or, with `field`, that field of each item) must start with."""

    async def run(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
        asked = str(body.get(prefix) or "") if prefix else ""
        items = await item_list(ctx.session, ctx.region, kind, "" if field else asked)
        visible: list[dict[str, Any]] = []
        for item in items:
            if not ctx.caller.may_use_monitor(checked_name(item.name)):
                continue
            if field and not str(item.settings.get(field, "")).startswith(asked):
                continue
            visible.append(dict(item.settings))
        return {wrap: visible}

    return run


def remove(kind: str, key: Key) -> Handler:
    async def run(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
        name = key(body)
        ctx.allow(checked_name(name))
        if not await item_delete(ctx.session, ctx.region, kind, name):
            raise Problem("missing", "The item does not exist.")
        return {}

    return run


def empty(wrap: str) -> Handler:
    """A listing the monitor never fills: an empty list, for an AWS feature this server does not
    compute (field indexes, configuration templates)."""

    async def run(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
        return {wrap: []}

    return run


LOGS: dict[str, Handler] = {
    "PutAccountPolicy": put("account_policy", joined("policyType", "policyName")),
    "DescribeAccountPolicies": listing("account_policy", "accountPolicies", "policyType"),
    "DeleteAccountPolicy": remove("account_policy", joined("policyType", "policyName")),
    "PutResourcePolicy": put("resource_policy", member("policyName")),
    "DescribeResourcePolicies": listing("resource_policy", "resourcePolicies"),
    "DeleteResourcePolicy": remove("resource_policy", member("policyName")),
    "PutDataProtectionPolicy": put("data_protection", member("logGroupIdentifier")),
    "GetDataProtectionPolicy": get("data_protection", member("logGroupIdentifier")),
    "DeleteDataProtectionPolicy": remove("data_protection", member("logGroupIdentifier")),
    "PutIndexPolicy": put("index_policy", member("logGroupIdentifier")),
    "DescribeIndexPolicies": listing("index_policy", "indexPolicies"),
    "DeleteIndexPolicy": remove("index_policy", member("logGroupIdentifier")),
    "PutTransformer": put("transformer", member("logGroupIdentifier")),
    "GetTransformer": get("transformer", member("logGroupIdentifier")),
    "DeleteTransformer": remove("transformer", member("logGroupIdentifier")),
    "PutStorageTierPolicy": put("storage_tier", lambda body: "account"),
    "GetStorageTierPolicy": get("storage_tier", lambda body: "account"),
    "PutQueryDefinition": put_with_new_id("query_definition", member("queryDefinitionId")),
    "DescribeQueryDefinitions": listing(
        "query_definition", "queryDefinitions", "queryDefinitionNamePrefix", "name"
    ),
    "DeleteQueryDefinition": remove("query_definition", member("queryDefinitionId")),
    "CreateLookupTable": put("lookup_table", member("lookupTableName"), "create"),
    "GetLookupTable": get("lookup_table", member("lookupTableArn")),
    "DescribeLookupTables": listing("lookup_table", "lookupTables", "lookupTableNamePrefix"),
    "UpdateLookupTable": put("lookup_table", member("lookupTableArn"), "update"),
    "DeleteLookupTable": remove("lookup_table", member("lookupTableArn")),
    "DescribeFieldIndexes": empty("fieldIndexes"),
    "DescribeConfigurationTemplates": empty("configurationTemplates"),
}

METRICS: dict[str, Handler] = {
    "PutAlarmMuteRule": put("mute_rule", member("Name")),
    "GetAlarmMuteRule": get("mute_rule", member("AlarmMuteRuleName")),
    "ListAlarmMuteRules": listing("mute_rule", "AlarmMuteRuleSummaries"),
    "DeleteAlarmMuteRule": remove("mute_rule", member("AlarmMuteRuleName")),
    "PutMetricDataQueryDefinition": put("metric_query", member("Id")),
    "GetMetricDataQueryDefinition": get("metric_query", member("Id")),
    "ListMetricDataQueryDefinitions": listing("metric_query", "Items"),
    "DeleteMetricDataQueryDefinition": remove("metric_query", member("Id")),
    "CreateResourceMetricsConfiguration": put("resource_metrics", member("ResourceArn"), "create"),
    "GetResourceMetricsConfiguration": get(
        "resource_metrics", member("ResourceArn"), "ResourceMetricsConfiguration"
    ),
    "UpdateResourceMetricsConfiguration": put("resource_metrics", member("ResourceArn"), "update"),
    "DeleteResourceMetricsConfiguration": remove("resource_metrics", member("ResourceArn")),
    "GetOTelEnrichment": get("otel", lambda body: "enrichment"),
    "StartOTelEnrichment": put("otel", lambda body: "enrichment"),
    "UpdateOTelEnrichment": put("otel", lambda body: "enrichment", "update"),
    "StopOTelEnrichment": remove("otel", lambda body: "enrichment"),
}
