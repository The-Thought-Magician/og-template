"""Monitoring Query Language (MQL), the query of timeSeries:query, as a small subset.

A query is `fetch RESOURCE :: METRIC` followed by stages joined with `|`. The stages this server
runs are `filter` (conditions on labels, joined by `&&`), `within` (how far back), `every` (the
period of the points) and `group_by [labels], REDUCER`. Any other stage is refused in the cloud's
words. PromQL is not run here: its refusal is in the docs. Text from a client never goes into SQL.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.monitor import metrics
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem
from app.cloud.monitor.google_names import page_size, page_tag, rfc3339, take_page
from app.cloud.monitor.google_series import check_cells
from app.models import CloudMetric

MAX_TEXT = 4000
MAX_WITHIN = 30 * 86_400
# Not confirmed: the window and the period of a query that has no `within` or `every` stage.
DEFAULT_WITHIN = 3600
DEFAULT_EVERY = 60
REDUCERS = {
    "mean": "Average",
    "sum": "Sum",
    "min": "Minimum",
    "max": "Maximum",
    "count": "SampleCount",
}
_HEAD = re.compile(r"^fetch\s+([\w.\-/]+)\s*::\s*([\w.\-/]+)$")
_CONDITION = re.compile(r'^(metric|resource)\.label\.([\w.\-]+)\s*(==|!=)\s*"((?:[^"\\]|\\.)*)"$')
_GROUP = re.compile(r"^group_by\s*\[([^\]]*)\]\s*(?:,\s*(\w+))?$")
_DURATION = re.compile(r"^(\d+)(s|m|h|d|w)$")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86_400, "w": 604_800}


@dataclass(frozen=True)
class Query:
    resource: str
    metric: str
    # (flat label key, "=" or "!=", value), as the stored labels name them.
    conditions: tuple[tuple[str, str, str], ...] = ()
    within: int = DEFAULT_WITHIN
    every: int = DEFAULT_EVERY
    group_by: tuple[str, ...] | None = None
    reducer: str = "mean"
    stages: list[str] = field(default_factory=list)


# Metrics one read takes at most, so a name with many label sets cannot read without end.
METRIC_LIMIT = 1000


def _duration(text: str) -> int:
    match = _DURATION.match(text.strip())
    if match is None:
        raise Problem("invalid", f"{text!r} is not a duration such as 30m or 2h.")
    seconds = int(match.group(1)) * _UNITS[match.group(2)]
    if not 0 < seconds <= MAX_WITHIN:
        raise Problem("invalid", "A duration must be more than zero and at most 30 days.")
    return seconds


def _stages(text: str) -> list[str]:
    """The stages of a query, split at `|` outside quotes."""
    parts: list[str] = []
    current: list[str] = []
    quoted = False
    for char in text:
        if char == '"':
            quoted = not quoted
        if char == "|" and not quoted:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    parts.append("".join(current).strip())
    return parts


def _flat(kind: str, label: str) -> str:
    return f"{kind}.labels.{label}"


def _conditions(text: str) -> list[tuple[str, str, str]]:
    found = []
    for part in text.split("&&"):
        match = _CONDITION.match(part.strip())
        if match is None:
            raise Problem(
                "invalid", 'A filter condition must be metric.label.X == "..." or resource.label.X.'
            )
        op = "=" if match.group(3) == "==" else "!="
        value = re.sub(r"\\(.)", r"\1", match.group(4))
        found.append((_flat(match.group(1), match.group(2)), op, value))
    return found


def parse(text: str) -> Query:
    """The query's tree: its fetch and its stages. Refuses anything it does not run."""
    if not text or len(text) > MAX_TEXT:
        raise Problem("invalid", f"The query must be 1 to {MAX_TEXT} characters.")
    stages = _stages(text)
    head = _HEAD.match(stages[0])
    if head is None:
        raise Problem("invalid", "The query must start with fetch RESOURCE :: METRIC.")
    query = Query(resource=head.group(1), metric=head.group(2), stages=stages)
    conditions: list[tuple[str, str, str]] = []
    for stage in stages[1:]:
        if stage.startswith("filter "):
            conditions.extend(_conditions(stage[len("filter ") :]))
        elif stage.startswith("within "):
            query = _with(query, within=_duration(stage[len("within ") :]))
        elif stage.startswith("every "):
            query = _with(query, every=_duration(stage[len("every ") :]))
        elif stage.startswith("group_by"):
            match = _GROUP.match(stage)
            if match is None:
                raise Problem("invalid", "group_by must be group_by [labels], REDUCER.")
            names = tuple(
                _flat(*_split_label(name)) for name in match.group(1).split(",") if name.strip()
            )
            reducer = match.group(2) or "mean"
            if reducer not in REDUCERS:
                raise Problem("invalid", f"The reducer {reducer} is not one this server does.")
            query = _with(query, group_by=names, reducer=reducer)
        else:
            raise Problem("invalid", f"The stage {stage.split()[0]!r} is not one this server runs.")
    return _with(query, conditions=tuple(conditions))


def _split_label(name: str) -> tuple[str, str]:
    match = re.match(r"^\s*(metric|resource)\.label\.([\w.\-]+)\s*$", name)
    if match is None:
        raise Problem("invalid", "A group_by label must be metric.label.X or resource.label.X.")
    return match.group(1), match.group(2)


def _with(query: Query, **changes: Any) -> Query:
    values = {**query.__dict__, **changes}
    return Query(**values)


def _keeps(labels: Mapping[str, str], query: Query) -> bool:
    if labels.get("resource.type") != query.resource:
        return False
    for key, op, value in query.conditions:
        found = labels.get(key, "")
        if (op == "=") != (found == value):
            return False
    return True


async def run(
    session: AsyncSession,
    caller: Caller,
    parent: str,
    text: str,
    now: datetime,
    *,
    size: Any = None,
    token: Any = None,
) -> dict[str, Any]:
    """Runs the query over the stored points and returns the QueryTimeSeriesResponse object, one
    page of its series at a time (`size` series, from the position in `token`)."""
    query = parse(text)
    if not caller.may_use_monitor(f"{parent}/metricDescriptors/{query.metric}"):
        raise Problem("denied", "This key may not read that metric.")
    end = now
    start = end - timedelta(seconds=query.within)
    period = query.every
    found = (
        (
            await session.execute(
                select(CloudMetric)
                .where(
                    CloudMetric.cloud == "google",
                    CloudMetric.scope == parent,
                    CloudMetric.name == query.metric,
                )
                .limit(METRIC_LIMIT)
            )
        )
        .scalars()
        .all()
    )
    check_cells(start, end, period, len(found))
    budget = Budget()
    groups: dict[tuple[str, ...], list[list[float | None]]] = {}
    for metric in found:
        labels = dict(metric.labels or {})
        if not _keeps(labels, query):
            continue
        data = await metrics.points(session, [metric.id], start=start, end=end, budget=budget)
        slots = metrics.series(data, period, start, end)
        values = [metrics.value_of(bucket, metrics.Statistic("Average")) for bucket in slots]
        key = (
            tuple(labels.get(name, "") for name in query.group_by or ())
            if query.group_by is not None
            else (str(metric.id),)
        )
        groups.setdefault(key, []).append(values)
    out = []
    for key, members in groups.items():
        points = []
        for index in reversed(range(max(len(m) for m in members) if members else 0)):
            cell = [m[index] for m in members if index < len(m) and m[index] is not None]
            if not cell:
                continue
            value = _combine(cell, query.reducer)
            slot = start + timedelta(seconds=index * period)
            points.append(
                {
                    "timeInterval": {
                        "startTime": rfc3339(slot),
                        "endTime": rfc3339(slot + timedelta(seconds=period)),
                    },
                    "values": [{"doubleValue": value}],
                }
            )
        out.append(
            {
                "labelValues": [{"stringValue": v} for v in key[: len(query.group_by or ())]],
                "pointData": points,
            }
        )
    page, next_token = take_page(out, page_size(size), token, page_tag(text))
    result: dict[str, Any] = {
        "timeSeriesDescriptor": {
            "pointDescriptors": [{"key": "value", "valueType": "DOUBLE", "metricKind": "GAUGE"}],
            "labelDescriptors": [
                {"key": name, "valueType": "STRING"} for name in query.group_by or ()
            ],
        },
        "timeSeriesData": page,
        "partialErrors": [],
    }
    if next_token is not None:
        result["nextPageToken"] = next_token
    return result


def _combine(cell: list[float | None], reducer: str) -> float:
    numbers = [value for value in cell if value is not None]
    if reducer == "sum":
        return sum(numbers)
    if reducer == "min":
        return min(numbers)
    if reducer == "max":
        return max(numbers)
    if reducer == "count":
        return float(len(numbers))
    return sum(numbers) / len(numbers)
