"""CloudWatch Logs settings of a group or a resource: retention, deletion protection, the bearer
token flag, and tags. A log group keeps its tags in its own settings; other resources keep them as
items."""

from typing import Any

from app.cloud.monitor.amazon_base import Ctx, item_get, item_put, tags_from_map, tags_of
from app.cloud.monitor.amazon_groups import group_name, group_of
from app.cloud.monitor.amazon_store import merge_tags, resource_name, tag_keys
from app.cloud.monitor.common import Problem

RETENTION_DAYS = (
    1,
    3,
    5,
    7,
    14,
    30,
    60,
    90,
    120,
    150,
    180,
    365,
    400,
    545,
    731,
    1096,
    1827,
    2192,
    2557,
    2922,
    3288,
    3653,
)


# Retention, deletion protection, and the bearer token flag.


async def put_retention(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    days = body["retentionInDays"]
    if days not in RETENTION_DAYS:
        raise Problem("invalid", "The retention period is not one the service allows.")
    group.retention_days = days
    await ctx.session.flush()
    return {}


async def delete_retention(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    group.retention_days = None
    await ctx.session.flush()
    return {}


async def _set_flag(ctx: Ctx, body: dict[str, Any], key: str, value: bool) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body, "logGroupIdentifier"))
    group.settings = {**group.settings, key: value}
    await ctx.session.flush()
    return {}


async def set_deletion_protection(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    return await _set_flag(ctx, body, "deletion_protection", body["deletionProtectionEnabled"])


async def set_bearer(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    return await _set_flag(ctx, body, "bearer", body["bearerTokenAuthenticationEnabled"])


# Tags. A log group keeps its tags in its settings; other Logs resources keep them as items. The
# name of any other resource is checked against the key's prefix, as a group's name is.


def _arn_of(body: dict[str, Any]) -> str:
    arn = body["resourceArn"]
    if not arn.startswith("arn:"):
        raise Problem("invalid", "A resource is named by its ARN.")
    return arn


async def _tags_view(ctx: Ctx, arn: str) -> dict[str, str]:
    if ":log-group:" in arn:
        group = await group_of(ctx, group_name({"logGroupName": arn}))
        return tags_of(group.settings)
    ctx.allow(resource_name(arn))
    item = await item_get(ctx.session, ctx.region, "tags", arn)
    return tags_of(item.settings) if item is not None else {}


async def _tags_write(ctx: Ctx, arn: str, tags: dict[str, str]) -> None:
    if ":log-group:" in arn:
        group = await group_of(ctx, group_name({"logGroupName": arn}))
        group.settings = {**group.settings, "tags": tags}
        await ctx.session.flush()
        return
    ctx.allow(resource_name(arn))
    await item_put(ctx.session, ctx.region, "tags", arn, {"tags": tags}, ctx.now)


async def tag_group(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    tags = merge_tags(tags_of(group.settings), tags_from_map(body["tags"]))
    group.settings = {**group.settings, "tags": tags}
    await ctx.session.flush()
    return {}


async def untag_group(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    drop = tag_keys(body["tags"])
    tags = {k: v for k, v in tags_of(group.settings).items() if k not in drop}
    group.settings = {**group.settings, "tags": tags}
    await ctx.session.flush()
    return {}


async def list_group_tags(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    return {"tags": tags_of(group.settings)}


async def tag_resource(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    arn = _arn_of(body)
    await _tags_write(ctx, arn, merge_tags(await _tags_view(ctx, arn), tags_from_map(body["tags"])))
    return {}


async def untag_resource(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    arn = _arn_of(body)
    drop = tag_keys(body["tagKeys"])
    await _tags_write(
        ctx, arn, {k: v for k, v in (await _tags_view(ctx, arn)).items() if k not in drop}
    )
    return {}


async def list_tags(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    return {"tags": await _tags_view(ctx, _arn_of(body))}
