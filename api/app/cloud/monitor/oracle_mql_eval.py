"""Runs an MQL query over our stored points: it picks the metrics, groups them, puts the points of
each group into periods, takes the statistic of each period, and applies the predicate.

A query with no groupBy is one series over every metric it picks. With a groupBy, each distinct
value of the grouped dimensions is its own series. A series whose period has no point has no
value (None), except for `absent`, which reads 1 when no point is in its window and 0 otherwise.
Compound alarm queries combine their sides per series: `&&` needs both, `||` needs either, and a
missing side is unknown unless the other side settles the answer.
"""

import bisect
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.monitor import metrics
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import LIST_LIMIT
from app.cloud.monitor.oracle_glob import glob_match
from app.cloud.monitor.oracle_mql import Filter, Node, Predicate, Single, Stat
from app.cloud.topics.oracle_shape import stamp
from app.models import CloudMetric

CLOUD = "oracle"
STAT_NAMES = {
    "avg": "Average",
    "mean": "Average",
    "sum": "Sum",
    "count": "SampleCount",
    "min": "Minimum",
    "max": "Maximum",
}
# A series: its dimensions, and its values or flags per period, oldest first.
Flags = list[bool | None]


@dataclass(frozen=True)
class Selector:
    """Which metrics a query reads: a compartment, with or without its sub-compartments, and the
    resource group, where None means the metrics without one. `any_group` takes every group."""

    compartment: str
    resource_group: str | None
    subtree: bool
    any_group: bool = False


def resource_group_of(scope: str) -> str | None:
    """A metric's scope is its compartment, or the compartment and a slash and its group."""
    _, _, group = scope.partition("/")
    return group or None


def _filter_holds(found: Filter, value: str | None) -> bool:
    if value is None:
        return False
    if found.exact:
        return value == found.value
    return any(glob_match(option, value) for option in found.value.split("|"))


async def find_metrics(
    session: AsyncSession, selector: Selector, namespace: str | None, name: str | None
) -> list[CloudMetric]:
    """The metrics of a compartment (and its sub-compartments, when asked), by namespace and name
    when given. A namespace of None takes every namespace."""
    if selector.subtree:
        scope = CloudMetric.scope.startswith(selector.compartment, autoescape=True)
    else:
        scope = or_(
            CloudMetric.scope == selector.compartment,
            CloudMetric.scope.startswith(selector.compartment + "/", autoescape=True),
        )
    statement = select(CloudMetric).where(CloudMetric.cloud == CLOUD, scope)
    if namespace is not None:
        statement = statement.where(CloudMetric.namespace == namespace)
    if name is not None:
        statement = statement.where(CloudMetric.name == name)
    rows = (await session.execute(statement.limit(LIST_LIMIT))).scalars().all()
    if selector.any_group:
        return list(rows)
    return [row for row in rows if resource_group_of(row.scope) == selector.resource_group]


def _groups(
    rows: Sequence[CloudMetric], filters: Sequence[Filter], group_by: Sequence[str]
) -> dict[tuple[str, ...], tuple[dict[str, str], list[int]]]:
    found: dict[tuple[str, ...], tuple[dict[str, str], list[int]]] = {}
    for row in rows:
        labels = dict(row.labels)
        if not all(_filter_holds(item, labels.get(item.name)) for item in filters):
            continue
        key = tuple(str(labels.get(name, "")) for name in group_by)
        dims = {name: str(labels[name]) for name in group_by if name in labels}
        found.setdefault(key, (dims, []))[1].append(row.id)
    if not group_by and found:
        ids = [identifier for _, members in found.values() for identifier in members]
        return {(): ({}, ids)}
    return found


def _increment(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return sum(max(0.0, later - earlier) for earlier, later in pairwise(values))


def _absent(
    times: Sequence[datetime], start: datetime, period: int, slots: int, span: int
) -> list[float | None]:
    """1 for each period with no point in the `span` seconds up to its end, else 0."""
    out: list[float | None] = []
    for index in range(slots):
        low = start + timedelta(seconds=index * period - span)
        high = start + timedelta(seconds=(index + 1) * period)
        out.append(0.0 if bisect.bisect_left(times, high) > bisect.bisect_left(times, low) else 1.0)
    return out


def _statistic(
    stat: Stat, buckets: Sequence[metrics.Bucket | None], period: int
) -> list[float | None]:
    out: list[float | None] = []
    for bucket in buckets:
        values = bucket.values if bucket is not None else ()
        if stat.name in STAT_NAMES:
            found = metrics.value_of(bucket, metrics.Statistic(STAT_NAMES[stat.name]))
        elif stat.name == "percentile":
            found = metrics.value_of(
                bucket, metrics.Statistic("percentile", float(stat.arg or 0.0) * 100)
            )
        elif stat.name == "first":
            found = values[0] if values else None
        elif stat.name == "last":
            found = values[-1] if values else None
        elif stat.name == "increment":
            found = _increment(values)
        else:
            gained = _increment(values)
            found = None if gained is None else gained / period
        out.append(found)
    return out


def holds(value: float, predicate: Predicate) -> bool:
    """Whether a value passes a predicate. A text predicate is never met by a number."""
    numbers = [float(item) for item in predicate.values if isinstance(item, (int, float))]
    if predicate.op == "in":
        return value in numbers
    if predicate.op == "notin":
        return value not in numbers
    if not numbers:
        return False
    target = numbers[0]
    compare = {
        ">": value > target,
        ">=": value >= target,
        "<": value < target,
        "<=": value <= target,
        "==": value == target,
        "!=": value != target,
        "=~": abs(value - target) <= 0.01 * max(1.0, abs(target)),
    }
    return compare[predicate.op]


def flag_of(value: float | None, predicate: Predicate | None) -> bool | None:
    """The flag of one period: None when the period has no value, which `absent` reads as a hit."""
    if predicate is None:
        return None if value is None else True
    if predicate.op == "absent":
        return value is None
    if value is None:
        return None
    return holds(value, predicate)


async def _values(
    session: AsyncSession,
    selector: Selector,
    namespace: str,
    single: Single,
    start: datetime,
    end: datetime,
    period: int,
    budget: Budget,
) -> dict[tuple[str, ...], tuple[dict[str, str], list[float | None]]]:
    """The dimensions and the values per period of each series, by its group key."""
    rows = await find_metrics(session, selector, namespace, single.metric)
    grouped = _groups(rows, single.filters, single.group_by)
    span = int(single.stat.arg or 0) if single.stat.name == "absent" else 0
    out: dict[tuple[str, ...], tuple[dict[str, str], list[float | None]]] = {}
    for key, (dims, ids) in grouped.items():
        budget.check_time()
        data = await metrics.points(
            session, ids, start=start - timedelta(seconds=span), end=end, budget=budget
        )
        slots = metrics.series(data, period, start, end)
        if single.stat.name == "absent":
            values: list[float | None] = _absent(
                [point.at for point in data], start, period, len(slots), span
            )
        else:
            values = _statistic(single.stat, slots, period)
        out[key] = (dims, values)
    return out


async def summarize(
    session: AsyncSession,
    selector: Selector,
    namespace: str,
    single: Single,
    start: datetime,
    end: datetime,
    period: int,
    budget: Budget,
) -> list[dict[str, Any]]:
    """The MetricData of a summary: one for each series, with its non-empty datapoints."""
    out: list[dict[str, Any]] = []
    series = await _values(session, selector, namespace, single, start, end, period, budget)
    for dims, values in series.values():
        points: list[dict[str, Any]] = []
        for index, value in enumerate(values):
            flag = flag_of(value, single.predicate)
            if not flag:
                continue
            shown = (
                1.0 if single.predicate is not None and single.predicate.op == "absent" else value
            )
            at = start + timedelta(seconds=index * period)
            points.append({"timestamp": stamp(at), "value": shown})
        if points:
            out.append(
                {
                    "namespace": namespace,
                    "resourceGroup": selector.resource_group,
                    "compartmentId": selector.compartment,
                    "name": single.metric,
                    "dimensions": dims,
                    "metadata": {},
                    "resolution": interval_text(period),
                    "aggregatedDatapoints": points,
                }
            )
    return out


def interval_text(seconds: int) -> str:
    if seconds % 86400 == 0:
        return f"{seconds // 86400}d"
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    return f"{seconds // 60}m"


def _and(left: bool | None, right: bool | None) -> bool | None:
    if left is False or right is False:
        return False
    if left is True and right is True:
        return True
    return None


def _or(left: bool | None, right: bool | None) -> bool | None:
    if left is True or right is True:
        return True
    if left is False and right is False:
        return False
    return None


async def flags(
    session: AsyncSession,
    selector: Selector,
    namespace: str,
    node: Node,
    start: datetime,
    end: datetime,
    period: int,
    budget: Budget,
) -> dict[tuple[str, ...], tuple[dict[str, str], Flags]]:
    """The flags per series of a query tree. Each side is taken by its own group keys, and a series
    that one side does not have is unknown on that side."""
    if isinstance(node, Single):
        series = await _values(session, selector, namespace, node, start, end, period, budget)
        return {
            key: (dims, [flag_of(value, node.predicate) for value in values])
            for key, (dims, values) in series.items()
        }
    left = await flags(session, selector, namespace, node.left, start, end, period, budget)
    right = await flags(session, selector, namespace, node.right, start, end, period, budget)
    slots = max([len(item[1]) for item in [*left.values(), *right.values()]] or [0])
    combine = _and if node.op == "&&" else _or
    out = {}
    for key in set(left) | set(right):
        left_dims, left_flags = left.get(key, ({}, [None] * slots))
        right_dims, right_flags = right.get(key, ({}, [None] * slots))
        out[key] = (
            left_dims or right_dims,
            [combine(a, b) for a, b in zip(left_flags, right_flags, strict=True)],
        )
    return out
