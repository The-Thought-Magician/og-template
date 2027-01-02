"""CloudWatch Logs metric filters and subscription filters. A metric filter turns each accepted
event its pattern matches into a point of its metric, at once. Subscription filters send to
services this server does not have, so they are only stored empty and answered as none."""

import json
import math
from typing import Any

from app.cloud.monitor import metrics
from app.cloud.monitor.amazon_base import Ctx, epoch_ms, item_delete, item_get, item_list, item_put
from app.cloud.monitor.amazon_filter import compile_pattern
from app.cloud.monitor.amazon_groups import group_name, group_of
from app.cloud.monitor.common import Problem
from app.models import CloudLogGroup

NAME = "amazon"
MAX_FILTERS = 100
MAX_EVENTS = 10_000


# Metric filters.


def _filter_name(group: str, name: str) -> str:
    return f"{group}:{name}"


def _finite(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _check_transform(transform: Any) -> None:
    """Refuses a metric transformation that would fail when a message is written. The value is a
    number, or a `$.path` into the message's JSON; the default is a number."""
    if not isinstance(transform, dict):
        raise Problem("invalid", "A metric transformation must be an object.")
    for key in ("metricName", "metricNamespace"):
        if not isinstance(transform.get(key), str) or not transform[key]:
            raise Problem("invalid", "A metric transformation needs a metric name and a namespace.")
    if transform.get("unit") is not None and not isinstance(transform["unit"], str):
        raise Problem("invalid", "A metric unit is text.")
    dimensions = transform.get("dimensions")
    if dimensions is not None:
        if not isinstance(dimensions, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in dimensions.items()
        ):
            raise Problem("invalid", "Dimensions are a map of text to text.")
    if transform.get("defaultValue") is not None and not _finite(transform["defaultValue"]):
        raise Problem("invalid", "A default value is a number.")
    raw = transform.get("metricValue")
    if raw is None:
        return
    if not isinstance(raw, str):
        raise Problem("invalid", "A metric value is a number or a $.path.")
    if raw.startswith("$") and not raw.startswith("$."):
        raise Problem("invalid", "A metric value path starts with $.")
    if not raw.startswith("$") and not _finite(raw):
        raise Problem("invalid", "A metric value is a number or a $.path.")


async def put_metric_filter(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    compile_pattern(body["filterPattern"])
    transformations = body["metricTransformations"]
    if not isinstance(transformations, list) or len(transformations) != 1:
        raise Problem("invalid", "A metric filter has exactly one metric transformation.")
    _check_transform(transformations[0])
    key = _filter_name(group.name, body["filterName"])
    existing = await item_get(ctx.session, ctx.region, "metric_filter", key)
    if existing is None:
        count = len(
            await item_list(
                ctx.session, ctx.region, "metric_filter", group.name + ":", limit=MAX_FILTERS + 1
            )
        )
        if count >= MAX_FILTERS:
            raise Problem("limit", "A log group has at most 100 metric filters.")
    settings = {
        "filterName": body["filterName"],
        "filterPattern": body["filterPattern"],
        "metricTransformations": transformations,
        "logGroupName": group.name,
        "creationTime": epoch_ms(ctx.now),
        "applyOnTransformedLogs": bool(body.get("applyOnTransformedLogs", False)),
    }
    await item_put(ctx.session, ctx.region, "metric_filter", key, settings, ctx.now)
    return {}


async def delete_metric_filter(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    if not await item_delete(
        ctx.session, ctx.region, "metric_filter", _filter_name(group.name, body["filterName"])
    ):
        raise Problem("missing", "The specified metric filter does not exist.")
    return {}


async def describe_metric_filters(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    prefix = str(body.get("filterNamePrefix") or "")
    items = await item_list(
        ctx.session, ctx.region, "metric_filter", group.name + ":" + prefix, limit=MAX_FILTERS
    )
    return {"metricFilters": [dict(item.settings) for item in items]}


async def check_metric_filter(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    test = compile_pattern(body["filterPattern"])
    messages = body["logEventMessages"]
    if not isinstance(messages, list) or not 1 <= len(messages) <= 50:
        raise Problem("invalid", "A test takes 1 to 50 messages.")
    matches = [
        {"eventNumber": number, "eventMessage": message, "extractedValues": {}}
        for number, message in enumerate(messages, start=1)
        if isinstance(message, str) and test(message)
    ]
    return {"matches": matches}


async def emit_points(ctx: Ctx, group: CloudLogGroup, accepted: list[Any]) -> None:
    """Turns each accepted event that a metric filter matches into a point of its metric."""
    if not accepted:
        return
    items = await item_list(
        ctx.session, ctx.region, "metric_filter", group.name + ":", limit=MAX_FILTERS
    )
    for item in items:
        test = compile_pattern(item.settings["filterPattern"])
        for transform in item.settings["metricTransformations"]:
            for event in accepted:
                if not test(event.body):
                    continue
                value = _metric_value(transform, event.body)
                if value is None:
                    continue
                series = metrics.Series(
                    cloud=NAME,
                    scope=ctx.region,
                    namespace=str(transform["metricNamespace"]),
                    name=str(transform["metricName"]),
                    labels={str(k): str(v) for k, v in (transform.get("dimensions") or {}).items()},
                    unit=str(transform.get("unit") or ""),
                )
                metric = await metrics.ensure_metric(ctx.session, series)
                await metrics.write_points(
                    ctx.session, metric, [metrics.single(event.at, value)], max_points=MAX_EVENTS
                )


def _metric_value(transform: dict[str, Any], body: str) -> float | None:
    raw = transform.get("metricValue")
    if raw is None:
        return (
            float(transform["defaultValue"]) if transform.get("defaultValue") is not None else None
        )
    if isinstance(raw, str) and raw.startswith("$"):
        try:
            document = json.loads(body)
        except ValueError:
            return None
        node: Any = document
        for part in raw.removeprefix("$.").split("."):
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        raw = node
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


async def describe_subscriptions(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    await group_of(ctx, group_name(body))
    return {"subscriptionFilters": []}


async def delete_subscription(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    await group_of(ctx, group_name(body))
    raise Problem("missing", "The specified subscription filter does not exist.")
