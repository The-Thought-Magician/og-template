"""CloudWatch metrics: PutMetricData, GetMetricStatistics, GetMetricData, ListMetrics, and the
stored settings that sit beside them (dashboards, insight rules, tags).

Points are kept on our own tables (app/cloud/monitor/metrics.py). Statistics are made from them
with the base's arithmetic. Not confirmed: the buckets of a read start at StartTime, not at the
period's boundary; and GetMetricData answers one page, with no NextToken.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.monitor import metrics
from app.cloud.monitor.amazon_base import (
    Ctx,
    Handler,
    item_delete,
    item_get,
    item_list,
    item_put,
    tag_list,
    tags_from_list,
    tags_of,
)
from app.cloud.monitor.amazon_ops import finite
from app.cloud.monitor.amazon_store import (
    empty,
    merge_tags,
    names_of,
    resource_name,
    scan_prefix,
    tag_keys,
)
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem
from app.models import CloudMetric

NAME = "amazon"
MAX_METRICS = 1000
MAX_VALUES = 150
MAX_DIMENSIONS = 30
MAX_DATAPOINTS = 1440
MAX_QUERIES = 500
MAX_POINTS = 100_800
PAST = timedelta(days=14)
AHEAD = timedelta(hours=2)
HIGH_RESOLUTION = (1, 5, 10, 30)
# Our limits, not AWS's: the statistics one call may ask for, and the names of the metrics one list
# reads and returns, so a list cannot read the whole table.
EXTENDED_MAX = 10
METRIC_LIMIT = 1000
LIST_ANSWER = 500
BANNED_PREFIX = "AWS/"


def parse_dimensions(raw: Any) -> dict[str, str]:
    """The dimensions of a metric as a map, checked for their count and their shape."""
    if raw is None:
        return {}
    if not isinstance(raw, list) or len(raw) > MAX_DIMENSIONS:
        raise Problem("invalid", f"A metric has at most {MAX_DIMENSIONS} dimensions.")
    out: dict[str, str] = {}
    for item in raw:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("Name"), str)
            or not isinstance(item.get("Value"), str)
        ):
            raise Problem("invalid", "A dimension needs a Name and a Value.")
        out[item["Name"]] = item["Value"]
    return out


def _filters(raw: Any) -> list[tuple[str, str | None]]:
    """The dimension filters of a list: a Name, and a Value when one is given."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_DIMENSIONS:
        raise Problem("invalid", f"A list has at most {MAX_DIMENSIONS} dimension filters.")
    out: list[tuple[str, str | None]] = []
    for item in raw:
        value = item.get("Value") if isinstance(item, dict) else None
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("Name"), str)
            or (value is not None and not isinstance(value, str))
        ):
            raise Problem(
                "invalid", "A dimension filter needs a Name, and a Value when it has one."
            )
        out.append((item["Name"], value))
    return out


def moment_of(value: Any) -> datetime:
    """A time as seconds from the epoch, refused when it is not a number or is out of the range the
    service keeps."""
    number = finite(value)
    try:
        return datetime.fromtimestamp(number, UTC)
    except (OverflowError, OSError, ValueError):
        raise Problem("invalid", "A time is out of the range the service keeps.") from None


def _dimension_view(labels: dict[str, Any]) -> list[dict[str, str]]:
    return [{"Name": str(k), "Value": str(v)} for k, v in sorted(labels.items())]


async def metric_ids(
    session: AsyncSession, scope: str, namespace: str, name: str, dims: dict[str, str]
) -> list[int]:
    """The ids of the metrics with this namespace, name and exact dimensions. The labels' hash is
    unique per metric, so at most one id comes back."""
    statement = (
        select(CloudMetric.id)
        .where(
            CloudMetric.cloud == NAME,
            CloudMetric.scope == scope,
            CloudMetric.namespace == namespace,
            CloudMetric.name == name,
            CloudMetric.labels_hash == metrics.labels_hash(dims),
        )
        .limit(METRIC_LIMIT)
    )
    return list((await session.execute(statement)).scalars().all())


def _resolution(datum: dict[str, Any]) -> int:
    raw = datum.get("StorageResolution", 60)
    if not isinstance(raw, int) or isinstance(raw, bool) or raw not in (1, 60):
        raise Problem("invalid", "StorageResolution is 1 or 60.")
    return raw


def _count(raw: Any) -> int:
    value = finite(raw)
    if value < 0 or not value.is_integer():
        raise Problem("invalid", "A count is a whole number, not less than 0.")
    return int(value)


def _point(datum: dict[str, Any], at: datetime, period: int) -> metrics.PointIn:
    if "StatisticValues" in datum:
        stats = datum["StatisticValues"]
        if not isinstance(stats, dict):
            raise Problem("invalid", "StatisticValues holds SampleCount, Sum, Minimum and Maximum.")
        return metrics.PointIn(
            at,
            _count(stats.get("SampleCount")),
            finite(stats.get("Sum")),
            finite(stats.get("Minimum")),
            finite(stats.get("Maximum")),
            (),
            period,
        )
    if "Values" in datum:
        raw = datum["Values"]
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_VALUES:
            raise Problem("invalid", f"Values holds 1 to {MAX_VALUES} numbers.")
        values = [finite(v) for v in raw]
        raw_counts = datum.get("Counts")
        if raw_counts is None:
            counts = [1.0] * len(values)
        else:
            if not isinstance(raw_counts, list) or len(raw_counts) != len(values):
                raise Problem("invalid", "Counts has one number for each value.")
            counts = [finite(c) for c in raw_counts]
            if any(c < 0 for c in counts):
                raise Problem("invalid", "A count is not less than 0.")
        total = sum(v * c for v, c in zip(values, counts, strict=True))
        return metrics.PointIn(
            at, int(sum(counts)), total, min(values), max(values), tuple(values), period
        )
    return metrics.single(at, finite(datum.get("Value")), period)


async def put_metric_data(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    namespace = body["Namespace"]
    ctx.allow(namespace)
    if namespace.startswith(BANNED_PREFIX):
        raise Problem("invalid", "The namespace AWS/ is reserved.")
    data = body.get("MetricData") or []
    if not isinstance(data, list) or len(data) > MAX_METRICS:
        raise Problem("invalid", f"A call puts at most {MAX_METRICS} metrics.")
    by_metric: dict[tuple[str, str, str], tuple[dict[str, str], list[metrics.PointIn]]] = {}
    for datum in data:
        if not isinstance(datum, dict) or not isinstance(datum.get("MetricName"), str):
            raise Problem("invalid", "A metric datum needs a MetricName.")
        if not 1 <= len(datum["MetricName"]) <= 255:
            raise Problem("invalid", "A MetricName is 1 to 255 characters.")
        dims = parse_dimensions(datum.get("Dimensions"))
        at = moment_of(datum["Timestamp"]) if "Timestamp" in datum else ctx.now
        if at < ctx.now - PAST or at > ctx.now + AHEAD:
            raise Problem(
                "invalid", "A timestamp is at most 2 weeks in the past and 2 hours in the future."
            )
        point = _point(datum, at, _resolution(datum))
        unit = str(datum.get("Unit", "None"))
        key = (datum["MetricName"], unit, repr(sorted(dims.items())))
        if key not in by_metric:
            by_metric[key] = (dims, [])
        by_metric[key][1].append(point)
    for (name, unit, _), (dims, points) in by_metric.items():
        series = metrics.Series(
            cloud=NAME, scope=ctx.region, namespace=namespace, name=name, labels=dims, unit=unit
        )
        metric = await metrics.ensure_metric(ctx.session, series)
        await metrics.write_points(ctx.session, metric, points, max_points=MAX_METRICS * MAX_VALUES)
    return {}


def _texts(raw: Any) -> list[str]:
    if raw is None:
        return []
    if (
        not isinstance(raw, list)
        or len(raw) > EXTENDED_MAX
        or not all(isinstance(item, str) for item in raw)
    ):
        raise Problem("invalid", f"A list of statistics holds at most {EXTENDED_MAX} names.")
    return list(raw)


def _period_of(raw: Any) -> int:
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 1:
        raise Problem("invalid", "A period is a whole number of seconds, at least 1.")
    return raw


async def get_metric_statistics(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    namespace, name = body["Namespace"], body["MetricName"]
    ctx.allow(namespace)
    period = _period_of(body["Period"])
    if period not in HIGH_RESOLUTION and (period < 60 or period % 60 != 0):
        raise Problem("invalid", "The period must be a multiple of 60 seconds, or 1, 5, 10 or 30.")
    start, end = moment_of(body["StartTime"]), moment_of(body["EndTime"])
    if start >= end:
        raise Problem("invalid", "StartTime must be before EndTime.")
    if (end - start).total_seconds() / period > MAX_DATAPOINTS:
        raise Problem("invalid", f"A call returns at most {MAX_DATAPOINTS} datapoints.")
    names = _texts(body.get("Statistics"))
    extended = _texts(body.get("ExtendedStatistics"))
    if bool(names) == bool(extended):
        raise Problem("invalid", "Give Statistics or ExtendedStatistics, not both and not neither.")
    wanted = [metrics.parse_statistic(text) for text in (names or extended)]
    ids = await metric_ids(
        ctx.session, ctx.region, namespace, name, parse_dimensions(body.get("Dimensions"))
    )
    data = await metrics.points(ctx.session, ids, start=start, end=end, budget=Budget())
    slots = metrics.series(data, period, start, end)
    out = []
    for index, bucket in enumerate(slots):
        if bucket is None:
            continue
        moment = start + timedelta(seconds=index * period)
        row: dict[str, Any] = {
            "Timestamp": moment.timestamp(),
            "Unit": str(body.get("Unit", "None")),
        }
        extended_values: dict[str, float] = {}
        for stat in wanted:
            value = metrics.value_of(bucket, stat)
            if value is None:
                continue
            if stat.name == "percentile":
                extended_values[text_of(stat)] = value
            else:
                row[stat.name] = value
        if extended_values:
            row["ExtendedStatistics"] = extended_values
        out.append(row)
    return {"Label": name, "Datapoints": out}


def text_of(stat: metrics.Statistic) -> str:
    """The name of a percentile, as the client wrote it: `p` and its number."""
    return f"p{stat.percent:g}"


def _query_of(raw: Any) -> dict[str, Any]:
    """One query of GetMetricData, read and checked. Metric math is refused."""
    if not isinstance(raw, dict) or not isinstance(raw.get("Id"), str) or not raw["Id"]:
        raise Problem("invalid", "Each query needs an Id.")
    if raw.get("Expression"):
        raise Problem("invalid", "Metric math expressions are not built on this server.")
    stat = raw.get("MetricStat")
    metric = stat.get("Metric") if isinstance(stat, dict) else None
    if (
        not isinstance(stat, dict)
        or not isinstance(metric, dict)
        or not isinstance(metric.get("Namespace"), str)
        or not isinstance(metric.get("MetricName"), str)
    ):
        raise Problem(
            "invalid", "Each query needs a MetricStat with a Metric, a Namespace and a MetricName."
        )
    if not isinstance(stat.get("Stat"), str):
        raise Problem("invalid", "A MetricStat needs a Stat.")
    return {
        "Id": raw["Id"],
        "Namespace": metric["Namespace"],
        "MetricName": metric["MetricName"],
        "Dimensions": parse_dimensions(metric.get("Dimensions")),
        "Stat": stat["Stat"],
        "Period": _period_of(stat.get("Period", raw.get("Period", 60))),
        "ReturnData": raw.get("ReturnData", True) is not False,
    }


async def get_metric_data(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    queries = body["MetricDataQueries"]
    if not isinstance(queries, list) or not 1 <= len(queries) <= MAX_QUERIES:
        raise Problem("invalid", f"A call has 1 to {MAX_QUERIES} queries.")
    start, end = moment_of(body["StartTime"]), moment_of(body["EndTime"])
    if start >= end:
        raise Problem("invalid", "StartTime must be before EndTime.")
    limit = int(body.get("MaxDatapoints", MAX_POINTS))
    if not 1 <= limit <= MAX_POINTS:
        raise Problem("invalid", f"MaxDatapoints is 1 to {MAX_POINTS}.")
    descending = body.get("ScanBy", "TimestampDescending") == "TimestampDescending"
    budget = Budget()
    results: list[dict[str, Any]] = []
    spent = 0
    for raw in queries:
        query = _query_of(raw)
        ctx.allow(query["Namespace"])
        if not query["ReturnData"]:
            continue
        if (end - start).total_seconds() / query["Period"] > MAX_POINTS:
            raise Problem("invalid", f"A query has at most {MAX_POINTS} periods in its range.")
        ids = await metric_ids(
            ctx.session, ctx.region, query["Namespace"], query["MetricName"], query["Dimensions"]
        )
        data = await metrics.points(ctx.session, ids, start=start, end=end, budget=budget)
        slots = metrics.series(data, query["Period"], start, end)
        parsed = metrics.parse_statistic(query["Stat"])
        stamps: list[float] = []
        values: list[float] = []
        for index, bucket in enumerate(slots):
            value = metrics.value_of(bucket, parsed)
            if value is None:
                continue
            stamps.append((start + timedelta(seconds=index * query["Period"])).timestamp())
            values.append(value)
        pairs = sorted(zip(stamps, values, strict=True), reverse=descending)
        spent += len(pairs)
        status = "Complete"
        if spent > limit:
            pairs = pairs[: max(0, len(pairs) - (spent - limit))]
            status = "PartialData"
        results.append(
            {
                "Id": query["Id"],
                "Label": query["MetricName"],
                "Timestamps": [p[0] for p in pairs],
                "Values": [p[1] for p in pairs],
                "StatusCode": status,
            }
        )
    return {"MetricDataResults": results, "Messages": []}


async def list_metrics(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    namespace = body.get("Namespace")
    if namespace:
        ctx.allow(namespace)
    own = ctx.caller.monitor_prefix
    if own is None:
        return {"Metrics": [], "OwningAccounts": []}
    statement = select(CloudMetric).where(
        CloudMetric.cloud == NAME,
        CloudMetric.scope == ctx.region,
        CloudMetric.namespace.startswith(own, autoescape=True),
    )
    if namespace:
        statement = statement.where(CloudMetric.namespace == namespace)
    if body.get("MetricName"):
        statement = statement.where(CloudMetric.name == body["MetricName"])
    found = (
        (
            await ctx.session.execute(
                statement.order_by(CloudMetric.namespace, CloudMetric.name, CloudMetric.id).limit(
                    METRIC_LIMIT
                )
            )
        )
        .scalars()
        .all()
    )
    wanted = _filters(body.get("Dimensions"))
    out = []
    for metric in found:
        labels = {str(k): str(v) for k, v in metric.labels.items()}
        if any(
            name not in labels or (value is not None and labels[name] != value)
            for name, value in wanted
        ):
            continue
        out.append(
            {
                "Namespace": metric.namespace,
                "MetricName": metric.name,
                "Dimensions": _dimension_view(labels),
            }
        )
    return {"Metrics": out[:LIST_ANSWER], "OwningAccounts": []}


# Dashboards: a client writes the body and reads it back. Nothing is drawn.


async def put_dashboard(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    name = body["DashboardName"]
    ctx.allow(name)
    await item_put(ctx.session, ctx.region, "dashboard", name, dict(body), ctx.now)
    return {"DashboardValidationMessages": []}


async def get_dashboard(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    name = body["DashboardName"]
    ctx.allow(name)
    item = await item_get(ctx.session, ctx.region, "dashboard", name)
    if item is None:
        raise Problem("missing", "The dashboard does not exist.")
    return {
        "DashboardArn": ctx.arn("dashboard/", name),
        "DashboardBody": item.settings["DashboardBody"],
        "DashboardName": name,
    }


async def list_dashboards(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    start = scan_prefix(ctx, str(body.get("DashboardNamePrefix") or ""))
    if start is None:
        return {"DashboardEntries": []}
    items = await item_list(ctx.session, ctx.region, "dashboard", start)
    entries = [
        {
            "DashboardName": item.name,
            "DashboardArn": ctx.arn("dashboard/", item.name),
            "LastModified": item.updated_at.timestamp(),
            "Size": len(str(item.settings.get("DashboardBody", ""))),
        }
        for item in items
        if ctx.caller.may_use_monitor(item.name)
    ]
    return {"DashboardEntries": entries}


async def delete_dashboards(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    for name in names_of(body["DashboardNames"]):
        ctx.allow(name)
        if not await item_delete(ctx.session, ctx.region, "dashboard", name):
            raise Problem("missing", "A dashboard does not exist.")
    return {}


# Insight rules: stored and listed; their reports are not built.


def _rule_failure(name: str) -> dict[str, str]:
    return {
        "FailureResource": name,
        "ExceptionType": "ResourceNotFound",
        "FailureCode": "404",
        "FailureDescription": "The rule does not exist.",
    }


async def _set_rule_state(ctx: Ctx, names: list[str], state: str) -> dict[str, Any]:
    failures = []
    for name in names:
        ctx.allow(name)
        item = await item_get(ctx.session, ctx.region, "insight_rule", name)
        if item is None:
            failures.append(_rule_failure(name))
            continue
        await item_put(
            ctx.session,
            ctx.region,
            "insight_rule",
            name,
            {**item.settings, "State": state},
            ctx.now,
        )
    return {"Failures": failures}


async def delete_insight_rules(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    failures = []
    for name in names_of(body["RuleNames"]):
        ctx.allow(name)
        if not await item_delete(ctx.session, ctx.region, "insight_rule", name):
            failures.append(_rule_failure(name))
    return {"Failures": failures}


async def enable_insight_rules(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    return await _set_rule_state(ctx, names_of(body["RuleNames"]), "ENABLED")


async def disable_insight_rules(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    return await _set_rule_state(ctx, names_of(body["RuleNames"]), "DISABLED")


async def put_insight_rule(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    name = body["RuleName"]
    ctx.allow(name)
    rule = {
        "Name": name,
        "State": body["RuleState"],
        "Schema": "CloudWatchLogRule",
        "Definition": body["RuleDefinition"],
        "ManagedRule": False,
        "ApplyOnTransformedLogs": bool(body.get("ApplyOnTransformedLogs", False)),
    }
    await item_put(ctx.session, ctx.region, "insight_rule", name, rule, ctx.now)
    return {}


async def describe_insight_rules(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    start = scan_prefix(ctx, "")
    if start is None:
        return {"InsightRules": []}
    items = await item_list(ctx.session, ctx.region, "insight_rule", start)
    return {
        "InsightRules": [
            dict(item.settings) for item in items if ctx.caller.may_use_monitor(item.name)
        ]
    }


# Tags of CloudWatch resources, kept by their ARN and checked against the key's prefix by the name
# at the end of the ARN.


async def _tags(ctx: Ctx, arn: str) -> dict[str, str]:
    if not arn.startswith("arn:"):
        raise Problem("invalid", "A resource is named by its ARN.")
    ctx.allow(resource_name(arn))
    item = await item_get(ctx.session, ctx.region, "tags", arn)
    return tags_of(item.settings) if item is not None else {}


async def tag_resource(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    arn = body["ResourceARN"]
    merged = merge_tags(await _tags(ctx, arn), tags_from_list(body["Tags"]))
    await item_put(ctx.session, ctx.region, "tags", arn, {"tags": merged}, ctx.now)
    return {}


async def untag_resource(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    arn = body["ResourceARN"]
    drop = tag_keys(body["TagKeys"])
    tags = {k: v for k, v in (await _tags(ctx, arn)).items() if k not in drop}
    await item_put(ctx.session, ctx.region, "tags", arn, {"tags": tags}, ctx.now)
    return {}


async def list_tags(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    return {"Tags": tag_list(await _tags(ctx, body["ResourceARN"]))}


def refused(message: str) -> Handler:
    async def run(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
        raise Problem("invalid", message)

    return run


ANOTHER = "This call needs another AWS service, which this server does not have."
NOT_BUILT = "This call is not built on this server."


def _missing(message: str) -> Handler:
    async def run(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
        raise Problem("missing", message)

    return run


HANDLERS: dict[str, Handler] = {
    "PutMetricData": put_metric_data,
    "GetMetricStatistics": get_metric_statistics,
    "GetMetricData": get_metric_data,
    "ListMetrics": list_metrics,
    "PutDashboard": put_dashboard,
    "GetDashboard": get_dashboard,
    "ListDashboards": list_dashboards,
    "DeleteDashboards": delete_dashboards,
    "PutInsightRule": put_insight_rule,
    "DescribeInsightRules": describe_insight_rules,
    "DeleteInsightRules": delete_insight_rules,
    "EnableInsightRules": enable_insight_rules,
    "DisableInsightRules": disable_insight_rules,
    "GetInsightRuleReport": refused(NOT_BUILT),
    "PutManagedInsightRules": refused(NOT_BUILT),
    "ListManagedInsightRules": empty("ManagedRules"),
    "PutAnomalyDetector": refused(NOT_BUILT),
    "DescribeAnomalyDetectors": refused(NOT_BUILT),
    "DeleteAnomalyDetector": refused(NOT_BUILT),
    "AssociateDatasetKmsKey": refused(ANOTHER),
    "DisassociateDatasetKmsKey": refused(ANOTHER),
    "GetDataset": refused(ANOTHER),
    "GetMetricWidgetImage": refused(NOT_BUILT),
    "PutMetricStream": refused(ANOTHER),
    "GetMetricStream": _missing("The metric stream does not exist."),
    "ListMetricStreams": empty("Entries"),
    "DeleteMetricStream": _missing("The metric stream does not exist."),
    "StartMetricStreams": _missing("The metric stream does not exist."),
    "StopMetricStreams": _missing("The metric stream does not exist."),
    "TagResource": tag_resource,
    "UntagResource": untag_resource,
    "ListTagsForResource": list_tags,
}
