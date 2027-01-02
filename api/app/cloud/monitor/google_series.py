"""Cloud Monitoring's time series: create (and the service form of it), and list with a filter,
an interval, and an aligner and reducer as the client asks for them.

A series is one metric record, named by its metric type within its project, with its labels kept
as `metric.labels.*`, `resource.type` and `resource.labels.*`, so one filter reads it. A point
written with a start time is kept with its period, and a point with only an end time is raw.
"""

import math
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.monitor import google_filter, metrics
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem
from app.cloud.monitor.google_names import moment, page_size, page_tag, rfc3339, take_page
from app.models import CloudMetric

NAME = "google"
PAGE_KEYS = ("pageSize", "pageToken")
# Not confirmed: the discovery text gives no series or point limit for create.
MAX_SERIES = 200
MAX_POINTS = 200
MAX_PERIOD = 104 * 7 * 86_400
VIEWS = ("FULL", "HEADERS")
# Aligners a client may name, as the statistic of the stored points they mean.
ALIGNERS = {
    "ALIGN_MEAN": "Average",
    "ALIGN_SUM": "Sum",
    "ALIGN_MIN": "Minimum",
    "ALIGN_MAX": "Maximum",
    "ALIGN_COUNT": "SampleCount",
    "ALIGN_DELTA": "Sum",
    "ALIGN_RATE": "Sum",
}
REDUCERS = ("REDUCE_NONE", "REDUCE_SUM", "REDUCE_MEAN", "REDUCE_MIN", "REDUCE_MAX", "REDUCE_COUNT")


# Metrics one read takes at most, so a name with many label sets cannot read without end.
METRIC_LIMIT = 1000
# Periods one read may build, summed over the series it reads. A read past it is refused, not cut.
# Not confirmed: the facts file gives no limit on the points of one read.
MAX_CELLS = 200_000


def check_cells(start: datetime, end: datetime, period: int, series_count: int) -> None:
    """Refuses a read whose periods, over every series it may read, are more than MAX_CELLS."""
    slots = math.ceil((end - start).total_seconds() / period)
    if slots * max(1, series_count) > MAX_CELLS:
        raise Problem(
            "invalid", "The read has too many periods: use a longer period or a shorter interval."
        )


def _labels(value: Any, name: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
        raise Problem("invalid", f"{name} must map names to text.")
    return {str(k): str(v) for k, v in value.items()}


def stored_labels(body: Mapping[str, Any]) -> dict[str, str]:
    """The labels of a series as they are stored: flat keys, so one key finds one series."""
    metric = body.get("metric")
    resource = body.get("resource")
    if (
        not isinstance(metric, dict)
        or not isinstance(metric.get("type"), str)
        or not metric["type"]
    ):
        raise Problem("invalid", "A time series needs a metric with a type.")
    if not isinstance(resource, dict) or not isinstance(resource.get("type"), str):
        raise Problem("invalid", "A time series needs a resource with a type.")
    flat = {f"metric.labels.{k}": v for k, v in _labels(metric.get("labels"), "labels").items()}
    flat.update(
        {f"resource.labels.{k}": v for k, v in _labels(resource.get("labels"), "labels").items()}
    )
    flat["resource.type"] = resource["type"]
    return flat


def metric_view(metric: CloudMetric) -> dict[str, Any]:
    """The series as a dict in the shape of a TimeSeries, so the filter reads it by path."""
    labels = dict(metric.labels or {})
    return {
        "metric": {
            "type": metric.name,
            "labels": {
                k[len("metric.labels.") :]: v
                for k, v in labels.items()
                if k.startswith("metric.labels.")
            },
        },
        "resource": {
            "type": labels.get("resource.type", ""),
            "labels": {
                k[len("resource.labels.") :]: v
                for k, v in labels.items()
                if k.startswith("resource.labels.")
            },
        },
    }


def _points_in(body: Mapping[str, Any], points: Sequence[Any]) -> list[metrics.PointIn]:
    out: list[metrics.PointIn] = []
    for point in points:
        if not isinstance(point, dict):
            raise Problem("invalid", "A point must be an object.")
        interval = point.get("interval") or {}
        if not isinstance(interval, dict) or "endTime" not in interval:
            raise Problem("invalid", "A point needs an interval with an endTime.")
        end = moment(interval["endTime"])
        start = moment(interval["startTime"]) if interval.get("startTime") else end
        if start > end:
            raise Problem("invalid", "A point's startTime is after its endTime.")
        period = int((end - start).total_seconds())
        out.append(_point(point.get("value") or {}, end, period))
    return out


def _point(value: Mapping[str, Any], at: datetime, period: int) -> metrics.PointIn:
    """One TypedValue. A distribution is kept as its count and mean, with no raw values."""
    kinds = [
        k
        for k in ("boolValue", "int64Value", "doubleValue", "stringValue", "distributionValue")
        if k in value
    ]
    if len(kinds) != 1:
        raise Problem("invalid", "A point needs exactly one value.")
    kind = kinds[0]
    if kind == "stringValue":
        raise Problem("invalid", "String points are not stored.")
    if kind == "distributionValue":
        dist = value["distributionValue"]
        count = int(dist.get("count", 0))
        mean = float(dist.get("mean", 0.0))
        return metrics.PointIn(at, count, mean * count, mean, mean, (), period)
    if kind == "boolValue":
        number = 1.0 if value["boolValue"] else 0.0
    elif kind == "int64Value":
        try:
            number = float(int(value["int64Value"]))
        except (TypeError, ValueError):
            raise Problem("invalid", "int64Value must be a whole number in text.") from None
    else:
        try:
            number = float(value["doubleValue"])
        except (TypeError, ValueError):
            raise Problem("invalid", "doubleValue must be a number.") from None
    return metrics.single(at, number, period)


async def create(
    call: Call, caller: Caller, parent: str, body: Mapping[str, Any]
) -> dict[str, Any]:
    """Writes one point to each series. Each series may have one point per request."""
    items = body.get("timeSeries")
    if not isinstance(items, list) or not items:
        raise Problem("invalid", "timeSeries must hold at least one series.")
    if len(items) > MAX_SERIES:
        raise Problem("too_large", f"A request writes at most {MAX_SERIES} series.")
    batches: dict[tuple[str, str], tuple[metrics.Series, list[metrics.PointIn]]] = {}
    for item in items:
        if not isinstance(item, dict):
            raise Problem("invalid", "Each time series must be an object.")
        labels = stored_labels(item)
        kind = str(item.get("metricKind", ""))
        name = item["metric"]["type"]
        if not caller.may_use_monitor(f"{parent}/metricDescriptors/{name}"):
            raise Problem("denied", "This key may not write that metric.")
        points = item.get("points") or []
        if not isinstance(points, list) or len(points) > 1:
            raise Problem("invalid", "Each time series may have one point per request.")
        key = (name, metrics.labels_hash(labels))
        series = metrics.Series(NAME, parent, "", name, labels, str(item.get("unit", "")), kind)
        batch = batches.setdefault(key, (series, []))
        batch[1].extend(_points_in(item, points))
    for series, points in batches.values():
        metric = await metrics.ensure_metric(call.session, series)
        await metrics.write_points(call.session, metric, points, max_points=MAX_POINTS)
    return {}


def _tree_type(tree: tuple[Any, ...] | None) -> str:
    """The one metric type a filter must name: a restriction `metric.type = "..."` at its top."""
    stack = [tree] if tree is not None else []
    names: list[str] = []
    while stack:
        node = stack.pop()
        if node[0] == "and":
            stack.extend(node[1])
        elif node[0] == "cmp" and node[1] == "metric.type" and node[2] == "=":
            names.append(node[3])
    if len(names) != 1:
        raise Problem("invalid", 'The filter must name one metric type, as metric.type = "...".')
    return names[0]


def duration(text: str | None, name: str, *, limit: int) -> int:
    """Seconds from a duration such as `60s`, refused when it is not one or is over the limit."""
    if not text:
        return 0
    if not text.endswith("s"):
        raise Problem("invalid", f"{name} must be a duration in seconds, such as 60s.")
    try:
        seconds = float(text[:-1])
    except ValueError:
        raise Problem("invalid", f"{name} must be a duration in seconds, such as 60s.") from None
    if not 0 <= seconds <= limit:
        raise Problem("invalid", f"{name} is out of range.")
    return int(seconds)


def _aligned(stat: metrics.Statistic, period: int, aligner: str) -> metrics.Statistic:
    if aligner == "ALIGN_NONE" or period == 0:
        return stat
    if aligner.startswith("ALIGN_PERCENTILE_"):
        return metrics.Statistic("percentile", float(aligner.rsplit("_", 1)[1]))
    if aligner not in ALIGNERS:
        raise Problem("invalid", f"The aligner {aligner} is not one this server does.")
    return metrics.Statistic(ALIGNERS[aligner])


def _value(
    bucket: metrics.Bucket | None, stat: metrics.Statistic, period: int, aligner: str
) -> float | None:
    value = metrics.value_of(bucket, stat)
    if value is not None and aligner == "ALIGN_RATE" and period:
        value = value / period
    return value


def _reduce(values: Sequence[float | None], reducer: str) -> float | None:
    present = [v for v in values if v is not None]
    if not present:
        return None
    if reducer == "REDUCE_SUM":
        return sum(present)
    if reducer == "REDUCE_MEAN":
        return sum(present) / len(present)
    if reducer == "REDUCE_MIN":
        return min(present)
    if reducer == "REDUCE_MAX":
        return max(present)
    if reducer == "REDUCE_COUNT":
        return float(len(present))
    raise Problem("invalid", f"The reducer must be one of {', '.join(REDUCERS)}.")


def _group_key(view: Mapping[str, Any], fields: Sequence[str]) -> tuple[str, ...]:
    return tuple(str(google_filter.field(view, field) or "") for field in fields)


async def _series_points(
    session: AsyncSession, metric: CloudMetric, start: datetime, end: datetime, budget: Budget
) -> list[metrics.PointData]:
    return await metrics.points(session, [metric.id], start=start, end=end, budget=budget)


async def list_series(
    session: AsyncSession,
    caller: Caller,
    parent: str,
    query: Mapping[str, list[str]],
    now: datetime,
) -> dict[str, Any]:
    """Lists the series of one metric type, aligned and reduced as the query asks."""
    text = _one(query, "filter")
    tree = google_filter.parse(text or "")
    wanted = _tree_type(tree)
    view_mode = _one(query, "view") or "HEADERS"
    if view_mode not in VIEWS:
        raise Problem("invalid", "view must be FULL or HEADERS.")
    if _one(query, "orderBy"):
        raise Problem("invalid", "orderBy is not supported for time series.")
    end = moment(_one(query, "interval.endTime")) if _one(query, "interval.endTime") else now
    if not _one(query, "interval.startTime"):
        raise Problem("invalid", "interval.startTime is required.")
    start = moment(_one(query, "interval.startTime"))
    if start >= end:
        raise Problem("invalid", "The interval must end after it starts.")
    period = duration(
        _one(query, "aggregation.alignmentPeriod"), "alignmentPeriod", limit=MAX_PERIOD
    )
    aligner = _one(query, "aggregation.perSeriesAligner") or (
        "ALIGN_MEAN" if period else "ALIGN_NONE"
    )
    reducer = _one(query, "aggregation.crossSeriesReducer") or "REDUCE_NONE"
    if reducer not in REDUCERS:
        raise Problem("invalid", "crossSeriesReducer is not one this server does.")
    if reducer != "REDUCE_NONE" and not period:
        raise Problem("invalid", "A crossSeriesReducer needs an alignmentPeriod.")
    by = query.get("aggregation.groupByFields") or []
    stat = _aligned(metrics.parse_statistic("Average"), period, aligner)
    if period:
        start = _floor(start, period)
    if not caller.may_use_monitor(f"{parent}/metricDescriptors/{wanted}"):
        raise Problem("denied", "This key may not read that metric.")
    found = (
        (
            await session.execute(
                select(CloudMetric)
                .where(
                    CloudMetric.cloud == NAME,
                    CloudMetric.scope == parent,
                    CloudMetric.name == wanted,
                )
                .limit(METRIC_LIMIT)
            )
        )
        .scalars()
        .all()
    )
    if period:
        check_cells(start, end, period, len(found))
    budget = Budget()
    matched = [m for m in found if await _keeps(tree, m, budget)]
    rows: list[tuple[CloudMetric, list[float | None] | list[metrics.PointData]]] = []
    for metric in matched:
        data = await _series_points(session, metric, start, end, budget)
        if period:
            slots = metrics.series(data, period, start, end)
            rows.append((metric, [_value(b, stat, period, aligner) for b in slots]))
        else:
            rows.append((metric, data))
    out = _timeseries(rows, period, by, reducer, view_mode, start, end)
    # The page counts series. The token is for this same request, without its page size and token.
    size = page_size(_one(query, "pageSize"))
    tag = page_tag({key: value for key, value in query.items() if key not in PAGE_KEYS})
    page, token = take_page(list(out), size, _one(query, "pageToken"), tag)
    result: dict[str, Any] = {"timeSeries": page, "unit": matched[0].unit if matched else ""}
    if token is not None:
        result["nextPageToken"] = token
    return result


def _one(query: Mapping[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    return values[0] if values else None


def _floor(at: datetime, period: int) -> datetime:
    return metrics.bucket_start(at, period)


async def _keeps(tree: tuple[Any, ...] | None, metric: CloudMetric, budget: Budget) -> bool:
    flags = await google_filter.evaluate(tree, [metric_view(metric)], budget)
    return flags[0]


def _timeseries(
    rows: list[tuple[CloudMetric, Any]],
    period: int,
    by: Sequence[str],
    reducer: str,
    view_mode: str,
    start: datetime,
    end: datetime,
) -> list[dict[str, Any]]:
    """The TimeSeries objects: one per series, or per group when a reducer joins them."""
    if reducer == "REDUCE_NONE":
        return [_one_series(metric, data, period, start, view_mode) for metric, data in rows]
    groups: dict[tuple[str, ...], list[tuple[CloudMetric, Any]]] = {}
    for metric, data in rows:
        groups.setdefault(_group_key(metric_view(metric), by), []).append((metric, data))
    out: list[dict[str, Any]] = []
    for key, members in groups.items():
        slots = len(members[0][1])
        joined: list[float | None] = []
        for index in range(slots):
            joined.append(_reduce([data[index] for _, data in members], reducer))
        first = members[0][0]
        view = metric_view(first)
        for name, value in zip(by, key, strict=False):
            path = name.split(".")
            target = view
            for step in path[:-1]:
                target = target.setdefault(step, {})
            target[path[-1]] = value
        out.append(_joined_series(first, joined, period, start, view_mode, view))
    return out


def _one_series(
    metric: CloudMetric, data: Any, period: int, start: datetime, mode: str
) -> dict[str, Any]:
    view = metric_view(metric)
    if period:
        joined = data
        return _joined_series(metric, joined, period, start, mode, view)
    points = []
    if mode == "FULL":
        for point in sorted(data, key=lambda p: p.at, reverse=True):
            value = point.total / point.count if point.count else 0.0
            points.append(
                {"interval": {"endTime": rfc3339(point.at)}, "value": {"doubleValue": value}}
            )
    return _envelope(metric, view, points)


def _joined_series(
    metric: CloudMetric,
    values: Sequence[float | None],
    period: int,
    start: datetime,
    mode: str,
    view: Mapping[str, Any],
) -> dict[str, Any]:
    points: list[dict[str, Any]] = []
    if mode == "FULL":
        for index in reversed(range(len(values))):
            value = values[index]
            if value is None:
                continue
            slot = start + timedelta(seconds=index * period)
            points.append(
                {
                    "interval": {
                        "startTime": rfc3339(slot),
                        "endTime": rfc3339(slot + timedelta(seconds=period)),
                    },
                    "value": {"doubleValue": value},
                }
            )
    return _envelope(metric, view, points)


def _envelope(
    metric: CloudMetric, view: Mapping[str, Any], points: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "metric": {"type": metric.name, "labels": dict(view["metric"]["labels"])},
        "resource": {"type": view["resource"]["type"], "labels": dict(view["resource"]["labels"])},
        "metricKind": metric.kind,
        "valueType": "DOUBLE",
        "unit": metric.unit,
        "points": points,
    }
