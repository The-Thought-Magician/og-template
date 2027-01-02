"""Azure's metrics: the custom metric push of one resource, and the batch read of metrics for many
resources at once.

A push is stored by resource, namespace, metric name and dimensions, as one point a minute that
keeps the minute's count, sum, minimum and maximum (a push gives aggregates, so no raw values are
kept). The read takes the resources and the metric names of one subscription, aggregates the points
into intervals, and answers in the metrics batch shape. Dimensions are split as the filter and the
rollup ask, and a timeseries is sorted and cut as `orderby` and `top` ask.
"""

import re
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.monitor import metrics
from app.cloud.monitor.azure_auth import allow
from app.cloud.monitor.azure_common import MAX_RESOURCES, first, list_of, object_body, text_of
from app.cloud.monitor.azure_time import duration_text, moment, seconds_of, stamp
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import LIST_LIMIT, Problem, Reply
from app.models import CloudMetric

NAME = "azure"
# A push is one point a minute (facts: one-minute granularity, at most 10 dimensions).
PERIOD = 60
MAX_DIMENSIONS = 10
MAX_SERIES = 1000
MAX_NAMES = 20
# A push's time is within 20 minutes in the past and 5 minutes in the future (facts).
PAST = timedelta(minutes=20)
FUTURE = timedelta(minutes=5)
# A read with no start takes the last five minutes (not confirmed, the facts give no default).
DEFAULT_SPAN = timedelta(minutes=5)
# The most points one timeseries may have in a read, so a short interval over a long span is refused
# before any point is read (not confirmed: the facts give no limit for the batch read).
MAX_INTERVALS = 10_000
# The aggregation names a read takes: the name, the statistic it reads and the field it answers.
AGGREGATIONS = {
    "Average": ("Average", "average"),
    "Count": ("SampleCount", "count"),
    "Minimum": ("Minimum", "minimum"),
    "Maximum": ("Maximum", "maximum"),
    "Total": ("Sum", "total"),
}
ORDER_FIELDS = {
    "average": "Average",
    "count": "SampleCount",
    "minimum": "Minimum",
    "maximum": "Maximum",
    "total": "Sum",
    "sum": "Sum",
}
FILTER_TERM = re.compile(r"\s*(\w+)\s+eq\s+'([^']*)'\s*", re.IGNORECASE)
Labels = tuple[tuple[str, str], ...]


def _number(value: Any, what: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise Problem("invalid", f"The {what} must be a number.")
    return float(value)


def _push_time(value: Any, now: Any) -> Any:
    """The time of a push: required, and within 20 minutes before and 5 minutes after now."""
    if value is None:
        raise Problem("invalid", "The time is required.")
    at = moment(value, "time")
    if at < now - PAST or at > now + FUTURE:
        raise Problem(
            "invalid", "The time must be within 20 minutes before and 5 minutes after now."
        )
    return at


def _push_series(base: Mapping[str, Any], at: Any) -> list[tuple[dict[str, str], metrics.PointIn]]:
    """One (dimensions, point) for each series of a push."""
    dims = list_of(base.get("dimNames", []), "dimNames")
    if len(dims) > MAX_DIMENSIONS or not all(isinstance(name, str) and name for name in dims):
        raise Problem("invalid", f"The dimNames must be up to {MAX_DIMENSIONS} names.")
    series = list_of(base.get("series"), "series")
    if not series or len(series) > MAX_SERIES:
        raise Problem("invalid", f"A push holds 1 to {MAX_SERIES} series.")
    found: list[tuple[dict[str, str], metrics.PointIn]] = []
    for item in series:
        if not isinstance(item, dict):
            raise Problem("invalid", "Each series must be an object.")
        values = list_of(item.get("dimValues", []), "dimValues")
        if len(values) != len(dims) or not all(isinstance(value, str) for value in values):
            raise Problem("invalid", "Each series needs one text value for each dimension name.")
        count = item.get("count")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise Problem("invalid", "The count of a series must be a whole number of at least 1.")
        point = metrics.PointIn(
            at=at,
            count=count,
            total=_number(item.get("sum"), "sum"),
            low=_number(item.get("min"), "min"),
            high=_number(item.get("max"), "max"),
            period=PERIOD,
        )
        found.append((dict(zip(dims, values, strict=True)), point))
    return found


async def push(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> Reply:
    """POST /{resource}/metrics: stores the pushed series, and answers 200 with no body."""
    resource = "/" + names["resource"]
    allow(caller, resource.lower())
    body = object_body(call.request)
    at = _push_time(body.get("time"), call.now)
    data = body.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("baseData"), dict):
        raise Problem("invalid", "The data.baseData object is required.")
    base = data["baseData"]
    metric_name = text_of(base.get("metric"), "metric name")
    namespace = text_of(base.get("namespace"), "namespace")
    scope = resource.lower()
    for labels, point in _push_series(base, at):
        found = await metrics.ensure_metric(
            call.session,
            metrics.Series(
                cloud=NAME, scope=scope, namespace=namespace, name=metric_name, labels=labels
            ),
        )
        await metrics.write_points(call.session, found, [point], max_points=MAX_SERIES)
    return Reply(200)


def _filters(text: str | None) -> dict[str, str]:
    """A dimension filter: terms `name eq 'value'` joined by `and`. The value `*` means any
    value."""
    if not text:
        return {}
    found: dict[str, str] = {}
    for term in re.split(r"\s+and\s+", text.strip(), flags=re.IGNORECASE):
        match = FILTER_TERM.fullmatch(term)
        if match is None:
            raise Problem("invalid", "The filter must be name eq 'value' terms joined by and.")
        found[match.group(1)] = match.group(2)
    return found


def _wanted(labels: Mapping[str, str], filters: Mapping[str, str]) -> bool:
    for name, wanted in filters.items():
        if name not in labels or (wanted != "*" and labels[name] != wanted):
            return False
    return True


def _order_of(text: str | None) -> tuple[str, bool] | None:
    """`orderby` as (statistic, descending), such as `maximum desc`. The default order is
    descending."""
    if not text:
        return None
    parts = text.split()
    if not 1 <= len(parts) <= 2:
        raise Problem("invalid", "The orderby must be an aggregation, and asc or desc.")
    field = parts[0].lower()
    if field not in ORDER_FIELDS:
        raise Problem("invalid", "The orderby aggregation is not one this server reads.")
    direction = parts[1].lower() if len(parts) == 2 else "desc"
    if direction not in ("asc", "desc"):
        raise Problem("invalid", "The orderby direction must be asc or desc.")
    return ORDER_FIELDS[field], direction == "desc"


async def _metrics_named(
    session: AsyncSession, scope: str, namespace: str, name: str, filters: Mapping[str, str]
) -> list[CloudMetric]:
    found = (
        (
            await session.execute(
                select(CloudMetric)
                .where(
                    CloudMetric.cloud == NAME,
                    CloudMetric.scope == scope,
                    CloudMetric.namespace == namespace,
                    CloudMetric.name == name,
                )
                .limit(LIST_LIMIT)
            )
        )
        .scalars()
        .all()
    )
    return [metric for metric in found if _wanted(metric.labels or {}, filters)]


def _split_key(labels: Mapping[str, str], split: list[str]) -> Labels:
    return tuple((name, labels.get(name, "")) for name in split)


def _bucket_values(
    buckets: list[metrics.Bucket | None], fields: list[tuple[str, str]]
) -> list[dict[str, Any]]:
    """The points of one timeseries: one for each interval that has data, with its fields."""
    data: list[dict[str, Any]] = []
    for bucket in buckets:
        if bucket is None:
            continue
        point: dict[str, Any] = {"timeStamp": stamp(bucket.start)}
        for statistic, field in fields:
            point[field] = metrics.value_of(bucket, metrics.Statistic(statistic))
        data.append(point)
    return data


async def _timeseries(
    session: AsyncSession,
    scope: str,
    namespace: str,
    name: str,
    filters: Mapping[str, str],
    split: list[str],
    span: tuple[Any, Any, int],
    fields: list[tuple[str, str]],
    sort_by: str,
    budget: Budget,
) -> tuple[str, list[tuple[float, dict[str, Any]]]]:
    """The unit and the timeseries of one metric on one resource, each with its sort key: the sum of
    the `sort_by` statistic over its intervals."""
    start, end, period = span
    found = await _metrics_named(session, scope, namespace, name, filters)
    unit = next((metric.unit for metric in found if metric.unit), "Unspecified")
    groups: dict[Labels, list[int]] = {}
    for metric in found:
        groups.setdefault(_split_key(metric.labels or {}, split), []).append(metric.id)
    series: list[tuple[float, dict[str, Any]]] = []
    for key, ids in groups.items():
        points = await metrics.points(session, ids, start=start, end=end, budget=budget)
        buckets = metrics.series(points, period, start, end)
        data = _bucket_values(buckets, fields)
        total = sum(
            (metrics.value_of(bucket, metrics.Statistic(sort_by)) or 0.0)
            for bucket in buckets
            if bucket is not None
        )
        series.append(
            (
                total,
                {
                    "metadatavalues": [
                        {"name": {"value": dim, "localizedValue": dim}, "value": value}
                        for dim, value in key
                    ],
                    "data": data,
                },
            )
        )
    return unit, series


def _span_of(query: Mapping[str, list[str]], now: Any) -> tuple[Any, Any, int]:
    """The start, the end and the interval in seconds of a read. FULL is one interval for the
    span."""
    end_text = first(query, "endtime")
    end = moment(end_text, "endtime") if end_text else now
    start_text = first(query, "starttime")
    start = moment(start_text, "starttime") if start_text else end - DEFAULT_SPAN
    if end <= start:
        raise Problem("invalid", "The end must be after the start.")
    interval = first(query, "interval")
    if interval is None or interval == "":
        period = PERIOD
    elif interval == "FULL":
        period = max(1, int((end - start).total_seconds()))
    else:
        period = seconds_of(interval, "interval")
    if (end - start).total_seconds() / period > MAX_INTERVALS:
        raise Problem(
            "invalid", f"The span has more than {MAX_INTERVALS} intervals; use a longer interval."
        )
    return start, end, period


def _fields(query: Mapping[str, list[str]]) -> list[tuple[str, str]]:
    """The statistics asked for, as (statistic, field). Average is the default."""
    text = first(query, "aggregation")
    names = [part.strip() for part in text.split(",")] if text else ["Average"]
    fields: list[tuple[str, str]] = []
    for name in names:
        if name not in AGGREGATIONS:
            raise Problem("invalid", f"The aggregation {name!r} is not one this server reads.")
        fields.append(AGGREGATIONS[name])
    return fields


def _names_of(query: Mapping[str, list[str]]) -> list[str]:
    text = first(query, "metricnames")
    if not text:
        raise Problem("invalid", "The metricnames parameter is required.")
    names = [part.replace("%2", ",") for part in text.split(",")]
    if len(names) > MAX_NAMES:
        raise Problem("invalid", f"A read names at most {MAX_NAMES} metrics.")
    return names


async def batch_read(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    """POST /subscriptions/{sub}/metrics:getBatch: the metrics of each resource in the body."""
    subscription = names["sub"].lower()
    body = object_body(call.request)
    resource_ids = list_of(body.get("resourceids"), "resourceids")
    if (
        not resource_ids
        or len(resource_ids) > MAX_RESOURCES
        or not all(isinstance(rid, str) and rid for rid in resource_ids)
    ):
        raise Problem("invalid", f"A read names 1 to {MAX_RESOURCES} resource IDs.")
    namespace = first(query, "metricnamespace")
    if not namespace:
        raise Problem("invalid", "The metricnamespace parameter is required.")
    metric_names = _names_of(query)
    start, end, period = _span_of(query, call.now)
    fields = _fields(query)
    filters = _filters(first(query, "filter"))
    split = sorted(
        set(re.findall(r"\w+", first(query, "rollupby") or ""))
        | {n for n, v in filters.items() if v == "*"}
    )
    order = _order_of(first(query, "orderby"))
    sort_by = order[0] if order is not None else "Sum"
    top_text = first(query, "top")
    if top_text is not None and (not top_text.isdigit() or len(top_text) > 6 or int(top_text) < 1):
        raise Problem("invalid", "The top must be a whole number of at least 1.")
    budget = Budget()
    values: list[dict[str, Any]] = []
    for resource_id in resource_ids:
        scope = resource_id.lower()
        if not scope.startswith(f"/subscriptions/{subscription}/"):
            raise Problem("invalid", "Each resource must be in the subscription named in the path.")
        allow(caller, scope)
        answers = []
        for metric_name in metric_names:
            unit, series = await _timeseries(
                call.session,
                scope,
                namespace,
                metric_name,
                filters,
                split,
                (start, end, period),
                fields,
                sort_by,
                budget,
            )
            if order is not None:
                series.sort(key=lambda item: item[0], reverse=order[1])
            if top_text is not None:
                series = series[: int(top_text)]
            answers.append(
                {
                    "id": f"{resource_id}/providers/Microsoft.Insights/metrics/{metric_name}",
                    "type": "Microsoft.Insights/metrics",
                    "name": {"value": metric_name, "localizedValue": metric_name},
                    "displayDescription": "",
                    "errorCode": "Success",
                    "errorMessage": "",
                    "unit": unit,
                    "timeseries": [item for _, item in series],
                }
            )
        values.append(
            {
                "starttime": stamp(start),
                "endtime": stamp(end),
                "interval": duration_text(period),
                "namespace": namespace,
                "resourceregion": call.settings.cloud_region,
                "resourceid": resource_id,
                "value": answers,
            }
        )
    return {"values": values}
