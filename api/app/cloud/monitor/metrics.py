"""Metrics and their points: write, read by period with a statistic, and retention with coarser
points for older data.

A metric is named by cloud, scope, namespace, name and labels. Its labels are stored once, with a
hash, so one metric is found by a single key. A point keeps count, sum, minimum and maximum. It
keeps its raw values too when it is made from single values, and percentiles need those values. A
point a client gives as aggregates only has no values, so its percentile is None.
"""

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import ColumnElement, and_, delete, insert, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem, Rule
from app.models import CloudMetric, CloudPoint

PURGE_BATCH = 1000
PURGE_ROUNDS = 20
# The periods a client may ask for, in seconds, from one second up to a day.
MAX_PERIOD = 86_400
STATISTICS = ("Sum", "Average", "Minimum", "Maximum", "SampleCount")


@dataclass(frozen=True)
class Series:
    """A metric as a client names it. `kind` and `unit` are kept as the client gives them."""

    cloud: str
    scope: str
    namespace: str
    name: str
    labels: Mapping[str, str] = field(default_factory=dict)
    unit: str = ""
    kind: str = ""


@dataclass(frozen=True)
class PointIn:
    """A point to write. `values` holds the raw values, or is empty for an aggregate."""

    at: datetime
    count: int
    total: float
    low: float
    high: float
    values: tuple[float, ...] = ()
    period: int = 0


@dataclass(frozen=True)
class PointData:
    """A stored point, as it is read."""

    at: datetime
    count: int
    total: float
    low: float
    high: float
    values: tuple[float, ...]
    period: int


@dataclass(frozen=True)
class Bucket:
    """The points of one period, put together."""

    start: datetime
    count: int
    total: float
    low: float
    high: float
    values: tuple[float, ...]


@dataclass(frozen=True)
class Statistic:
    """A statistic a client asks for: one of STATISTICS, or a percentile such as 99.9."""

    name: str
    percent: float | None = None


def single(at: datetime, value: float, period: int = 0) -> PointIn:
    return PointIn(at, 1, value, value, value, (value,), period)


def labels_hash(labels: Mapping[str, str]) -> str:
    canonical = json.dumps(sorted(labels.items()), separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_statistic(text: str) -> Statistic:
    """Reads a statistic name. Percentiles are written `p` and a number from 0 to 100."""
    if text in STATISTICS:
        return Statistic(text)
    if text.startswith("p"):
        try:
            percent = float(text[1:])
        except ValueError:
            percent = -1.0
        if 0 <= percent <= 100:
            return Statistic("percentile", percent)
    raise Problem("invalid", f"The statistic {text!r} is not one the service knows.")


def percentile(values: Sequence[float], percent: float) -> float | None:
    """Nearest-rank percentile of the values, None when there are none."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(percent / 100 * len(ordered)))
    return ordered[rank - 1]


def bucket_start(at: datetime, period: int) -> datetime:
    """The start of the period that holds `at`, counted from the Unix epoch."""
    seconds = math.floor(at.timestamp() / period) * period
    return datetime.fromtimestamp(seconds, UTC)


def value_of(bucket: Bucket | None, statistic: Statistic) -> float | None:
    """The statistic of one bucket, None when the bucket is empty or has no raw values."""
    if bucket is None or bucket.count == 0:
        return None
    if statistic.name == "percentile":
        return percentile(bucket.values, statistic.percent or 0.0)
    return {
        "Sum": bucket.total,
        "Average": bucket.total / bucket.count,
        "Minimum": bucket.low,
        "Maximum": bucket.high,
        "SampleCount": float(bucket.count),
    }[statistic.name]


def series(
    points: Sequence[PointData], period: int, start: datetime, end: datetime
) -> list[Bucket | None]:
    """The points put into periods of `period` seconds from `start` to `end` (exclusive). Each
    slot is a Bucket, or None when no point fell in it."""
    slots = max(0, math.ceil((end - start).total_seconds() / period))
    merged: list[Bucket | None] = [None] * slots
    for point in points:
        index = math.floor((point.at - start).total_seconds() / period)
        if not 0 <= index < slots:
            continue
        current = merged[index]
        if current is None:
            merged[index] = Bucket(
                start + timedelta(seconds=index * period),
                point.count,
                point.total,
                point.low,
                point.high,
                point.values,
            )
        else:
            merged[index] = _joined(current, point)
    return merged


def _joined(bucket: Bucket, point: PointData) -> Bucket:
    values = bucket.values + point.values if bucket.values and point.values else ()
    return Bucket(
        bucket.start,
        bucket.count + point.count,
        bucket.total + point.total,
        min(bucket.low, point.low),
        max(bucket.high, point.high),
        values,
    )


async def ensure_metric(session: AsyncSession, series_: Series) -> CloudMetric:
    """The metric, made if it is not there. Its labels are kept as the first writer gave them."""
    digest = labels_hash(series_.labels)
    statement = select(CloudMetric).where(
        CloudMetric.cloud == series_.cloud,
        CloudMetric.scope == series_.scope,
        CloudMetric.namespace == series_.namespace,
        CloudMetric.name == series_.name,
        CloudMetric.labels_hash == digest,
    )
    metric = (await session.execute(statement)).scalar_one_or_none()
    if metric is None:
        metric = CloudMetric(
            cloud=series_.cloud,
            scope=series_.scope,
            namespace=series_.namespace,
            name=series_.name,
            labels=dict(series_.labels),
            labels_hash=digest,
            unit=series_.unit,
            kind=series_.kind,
        )
        session.add(metric)
        await session.flush()
    return metric


async def write_points(
    session: AsyncSession, metric: CloudMetric, points: Sequence[PointIn], *, max_points: int
) -> int:
    """Stores the points in one statement. Refuses more than `max_points`."""
    if len(points) > max_points:
        raise Problem("limit", f"A call may write at most {max_points} points.")
    rows = [
        {
            "metric_id": metric.id,
            "at": point.at,
            "period": point.period,
            "count": point.count,
            "total": point.total,
            "low": point.low,
            "high": point.high,
            "values": list(point.values) or None,
        }
        for point in points
    ]
    if rows:
        await session.execute(insert(CloudPoint), rows)
    return len(rows)


async def points(
    session: AsyncSession,
    metric_ids: Sequence[int],
    *,
    start: datetime,
    end: datetime,
    budget: Budget,
) -> list[PointData]:
    """Stored points of the metrics between `start` and `end` (exclusive), oldest first. Refuses
    a read of more rows than the budget allows."""
    statement = (
        select(CloudPoint)
        .where(
            CloudPoint.metric_id.in_(list(metric_ids)),
            CloudPoint.at >= start,
            CloudPoint.at < end,
        )
        .order_by(CloudPoint.at, CloudPoint.id)
        .limit(max(1, budget.rows - budget.read + 1))
    )
    rows = (await session.execute(statement)).scalars().all()
    budget.read_rows(len(rows))
    return [
        PointData(
            row.at,
            row.count,
            row.total,
            row.low,
            row.high,
            tuple(row.values or ()),
            row.period,
        )
        for row in rows
    ]


def _band(rule: Rule, lower: int) -> ColumnElement[bool]:
    """The points of one rule: their period is from `lower` up to the rule's `period_below`, and
    their metric is of the rule's cloud."""
    cloud_metrics = select(CloudMetric.id).where(CloudMetric.cloud == rule.cloud)
    return and_(
        CloudPoint.period >= lower,
        CloudPoint.period < rule.period_below,
        CloudPoint.metric_id.in_(cloud_metrics),
    )


async def _coarsen(
    session: AsyncSession, rule: Rule, lower: int, now: datetime, batch: int, rounds: int
) -> int:
    """Merges old points into periods of `coarsen_to` seconds. A period split across two batches
    is kept as two points, and the next read adds them up."""
    cutoff = now - rule.coarsen_after
    moved = 0
    for _ in range(rounds):
        statement = (
            select(CloudPoint)
            .where(
                _band(rule, lower),
                CloudPoint.period < rule.coarsen_to,
                CloudPoint.at < cutoff,
            )
            .order_by(CloudPoint.id)
            .limit(batch)
        )
        rows = (await session.execute(statement)).scalars().all()
        if not rows:
            break
        merged: dict[tuple[int, datetime], list[CloudPoint]] = {}
        for row in rows:
            key = (row.metric_id, bucket_start(row.at, rule.coarsen_to))
            merged.setdefault(key, []).append(row)
        new_rows = [_merged(key, group, rule) for key, group in merged.items()]
        await session.execute(insert(CloudPoint), new_rows)
        await session.execute(delete(CloudPoint).where(CloudPoint.id.in_([r.id for r in rows])))
        moved += len(rows)
        if len(rows) < batch:
            break
    return moved


def _merged(key: tuple[int, datetime], group: list[CloudPoint], rule: Rule) -> dict[str, object]:
    values: list[float] | None = None
    if all(row.values for row in group):
        values = [value for row in group for value in row.values or []]
    return {
        "metric_id": key[0],
        "at": key[1],
        "period": rule.coarsen_to,
        "count": sum(row.count for row in group),
        "total": sum(row.total for row in group),
        "low": min(row.low for row in group),
        "high": max(row.high for row in group),
        "values": values,
    }


async def _keep(
    session: AsyncSession, rule: Rule, lower: int, now: datetime, batch: int, rounds: int
) -> int:
    cutoff = now - rule.keep
    removed = 0
    for _ in range(rounds):
        oldest = (
            select(CloudPoint.id).where(_band(rule, lower), CloudPoint.at < cutoff).limit(batch)
        )
        result = cast(
            CursorResult[Any],
            await session.execute(delete(CloudPoint).where(CloudPoint.id.in_(oldest))),
        )
        count = result.rowcount or 0
        removed += count
        if count < batch:
            break
    return removed


async def apply_retention(
    session: AsyncSession,
    now: datetime,
    rules: Sequence[Rule],
    *,
    batch: int = PURGE_BATCH,
    rounds: int = PURGE_ROUNDS,
) -> int:
    """Runs one cloud's rules in order of their period. Each point is kept by the first rule whose
    `period_below` is larger than the point's period. Coarsening runs before removal. The caller
    passes the rules of one cloud only, because the bands of two clouds would overlap."""
    removed = 0
    lower = 0
    for rule in sorted(rules, key=lambda item: item.period_below):
        if rule.coarsen_to:
            await _coarsen(session, rule, lower, now, batch, rounds)
        removed += await _keep(session, rule, lower, now, batch, rounds)
        lower = rule.period_below
    return removed
