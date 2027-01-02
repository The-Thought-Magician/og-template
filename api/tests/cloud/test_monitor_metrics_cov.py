"""Metric retention paths that no other test reaches: writing no points stores nothing; a merge that
stops after its rounds keeps the rest for the next run, and a merge of raw values with aggregates
keeps no raw values; and removal that stops after its rounds keeps the rest for the next run."""

from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.monitor import metrics
from app.cloud.monitor.common import Rule
from app.models import CloudPoint

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
MINUTE = timedelta(seconds=60)


async def test_writing_no_points_stores_nothing(app: FastAPI) -> None:
    async with app.state.sessions() as session:
        metric = await metrics.ensure_metric(
            session, metrics.Series("amazon", "", "ns", "empty-write")
        )
        stored = await metrics.write_points(session, metric, [], max_points=10)
        rows = (await session.scalars(select(CloudPoint))).all()
    assert stored == 0
    assert [row for row in rows if row.metric_id == metric.id] == []


async def test_merge_stops_after_its_rounds_and_the_rest_waits(app: FastAPI) -> None:
    rule = Rule("amazon", 300, timedelta(days=63), coarsen_to=300, coarsen_after=timedelta(days=1))
    async with app.state.sessions() as session:
        metric = await metrics.ensure_metric(
            session, metrics.Series("amazon", "", "ns", "merge-rounds")
        )
        points = [
            metrics.single(NOW - timedelta(days=2) + index * MINUTE, float(index + 1))
            for index in range(6)
        ]
        await metrics.write_points(session, metric, points, max_points=10)
        await session.commit()
        metric_id = metric.id
    async with app.state.sessions() as session:
        await metrics.apply_retention(session, NOW, [rule], batch=2, rounds=2)
        await session.commit()
    async with app.state.sessions() as session:
        rows = (
            await session.scalars(select(CloudPoint).where(CloudPoint.metric_id == metric_id))
        ).all()
    merged = [row for row in rows if row.period == 300]
    waiting = [row for row in rows if row.period == 0]
    assert sum(row.count for row in merged) == 4
    assert sum(row.total for row in merged) == 10.0
    assert len(waiting) == 2


async def test_merged_raw_values_are_kept_only_when_every_point_has_them(app: FastAPI) -> None:
    rule = Rule("amazon", 300, timedelta(days=63), coarsen_to=300, coarsen_after=timedelta(days=1))
    async with app.state.sessions() as session:
        metric = await metrics.ensure_metric(session, metrics.Series("amazon", "", "ns", "mixed"))
        raw = metrics.PointIn(NOW - timedelta(days=2), 1, 1.0, 1.0, 1.0, values=(1.0,))
        aggregate = metrics.PointIn(NOW - timedelta(days=2) + MINUTE, 1, 2.0, 2.0, 2.0)
        await metrics.write_points(session, metric, [raw, aggregate], max_points=10)
        await session.commit()
        metric_id = metric.id
    async with app.state.sessions() as session:
        await metrics.apply_retention(session, NOW, [rule])
        await session.commit()
    async with app.state.sessions() as session:
        merged = (
            await session.scalars(select(CloudPoint).where(CloudPoint.metric_id == metric_id))
        ).all()
    assert len(merged) == 1
    assert merged[0].count == 2
    assert merged[0].total == 3.0
    assert merged[0].values is None


async def test_removal_stops_after_its_rounds_and_the_rest_waits(app: FastAPI) -> None:
    rule = Rule("amazon", 300, timedelta(days=1))
    async with app.state.sessions() as session:
        metric = await metrics.ensure_metric(
            session, metrics.Series("amazon", "", "ns", "keep-rounds")
        )
        points = [
            metrics.single(NOW - timedelta(days=3) + index * MINUTE, float(index))
            for index in range(5)
        ]
        await metrics.write_points(session, metric, points, max_points=10)
        await session.commit()
        metric_id = metric.id
    async with app.state.sessions() as session:
        removed = await metrics.apply_retention(session, NOW, [rule], batch=2, rounds=2)
        await session.commit()
    async with app.state.sessions() as session:
        left = (
            await session.scalars(select(CloudPoint).where(CloudPoint.metric_id == metric_id))
        ).all()
    assert removed == 4
    assert len(left) == 1
