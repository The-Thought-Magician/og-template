"""Oracle's metrics: PostMetricData (write), ListMetrics (list) and SummarizeMetricsData (query).

A metric's scope is its compartment, with the resource group after a slash when it has one, so
the compartment and the group are both kept. A datapoint with a count is one average of that many
samples: its sum is value times count, and its low and high are the value. Not confirmed in the
facts file, and chosen here. Metadata is checked, and not kept.
"""

import re
from datetime import timedelta
from typing import Any

from app.cloud.monitor import metrics
from app.cloud.monitor import oracle_mql as mql
from app.cloud.monitor import oracle_mql_eval as summary
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem, Reply
from app.cloud.monitor.oracle_base import CLOUD, allowed, moment, paged, required_query
from app.cloud.topics.oracle_shape import Req, dict_of, text_of

NAMESPACE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
NAME = re.compile(r"[A-Za-z][A-Za-z0-9._\-$]*")
DIMENSION_KEY = re.compile(r"[\x21-\x7e]{1,256}")
RESERVED = ("oci_", "oracle_")
MAX_STREAMS = 50
MAX_DIMENSIONS = 20
# Datapoints per metric stream in a call. Not confirmed in the facts file.
MAX_POINTS = 1000
PAST = timedelta(hours=2)
FUTURE = timedelta(minutes=10)
DEFAULT_WINDOW = timedelta(hours=3)
KEYS: dict[str, Any] = {
    "NAMESPACE": lambda view: view["namespace"],
    "NAME": lambda view: view["name"],
    "RESOURCEGROUP": lambda view: view["resourceGroup"] or "",
}


def scope_of(compartment: str, resource_group: str | None) -> str:
    return compartment if resource_group is None else f"{compartment}/{resource_group}"


def max_range(period: int) -> timedelta:
    """How far back a summary may reach, by its resolution: 7 days at 1m, 30 at 5m, else 90."""
    if period <= 60:
        return timedelta(days=7)
    if period <= 300:
        return timedelta(days=30)
    return timedelta(days=90)


def _text(raw: dict[str, Any], name: str) -> str:
    return text_of(raw, name, required=True) or ""


def _dimensions(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict) or not 1 <= len(raw) <= MAX_DIMENSIONS:
        raise Problem("invalid", f"dimensions must be 1 to {MAX_DIMENSIONS} named values.")
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not DIMENSION_KEY.fullmatch(key):
            raise Problem(
                "invalid",
                "A dimension name is printable ASCII without spaces, up to 256 characters.",
            )
        if not isinstance(value, str) or not 0 < len(value) <= 512:
            raise Problem("invalid", "A dimension value is a text of 1 to 512 characters.")
        out[key] = value
    return out


def _metadata(raw: object) -> None:
    if not isinstance(raw, dict):
        raise Problem("invalid", "metadata must be an object.")
    for key, value in raw.items():
        if len(key) > 256 or not isinstance(value, str) or len(value) > 256:
            raise Problem("invalid", "A metadata key and value are texts of up to 256 characters.")


def _point(raw: object, now: Any) -> metrics.PointIn:
    if not isinstance(raw, dict):
        raise Problem("invalid", "Each datapoint must be an object.")
    at = moment(raw.get("timestamp"), "timestamp")
    if not now - PAST <= at <= now + FUTURE:
        raise Problem(
            "invalid",
            "A datapoint must be less than two hours old and less than ten minutes ahead.",
        )
    value = raw.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise Problem("invalid", "A datapoint value must be a number.")
    count = raw.get("count", 1)
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        raise Problem("invalid", "A datapoint count must be a whole number above zero.")
    number = float(value)
    return metrics.PointIn(
        at,
        count,
        number * count,
        number,
        number,
        (number,) if count == 1 else (),
    )


def _stream(raw: object, req: Req) -> tuple[metrics.Series, list[metrics.PointIn]]:
    """One metric stream of a write, checked. Raises Problem with the reason it is refused."""
    if not isinstance(raw, dict):
        raise Problem("invalid", "Each metric must be an object.")
    namespace = _text(raw, "namespace")
    if not NAMESPACE.fullmatch(namespace) or namespace.startswith(RESERVED):
        raise Problem(
            "invalid",
            "A namespace starts with a letter, has letters, digits and underscores, "
            "and is not oci_ or oracle_.",
        )
    name = _text(raw, "name")
    if not NAME.fullmatch(name):
        raise Problem(
            "invalid",
            "A metric name starts with a letter, and has letters, digits, dots, dashes, "
            "underscores and dollars.",
        )
    compartment = _text(raw, "compartmentId")
    # The root compartment has the tenancy's OCID.
    if not compartment.startswith(("ocid1.compartment.", "ocid1.tenancy.")):
        raise Problem("invalid", "compartmentId must be a compartment OCID.")
    resource_group = raw.get("resourceGroup") or None
    if resource_group is not None and not isinstance(resource_group, str):
        raise Problem("invalid", "resourceGroup must be a text.")
    labels = _dimensions(raw.get("dimensions"))
    _metadata(raw.get("metadata", {}))
    datapoints = raw.get("datapoints")
    if not isinstance(datapoints, list) or not datapoints:
        raise Problem("invalid", "A metric needs at least one datapoint.")
    allowed(req, namespace)
    series = metrics.Series(
        CLOUD, scope_of(compartment, resource_group), namespace, name, labels=labels
    )
    return series, [_point(item, req.now) for item in datapoints]


async def post_data(req: Req) -> Reply:
    """Writes the metric streams of a call. ATOMIC writes all or none; NON_ATOMIC writes the ones
    that pass and lists the rest in failedMetrics."""
    body = req.body
    items = body.get("metricData")
    if not isinstance(items, list) or not items:
        raise Problem("invalid", "metricData needs at least one metric.")
    if len(items) > MAX_STREAMS:
        raise Problem("limit", f"A call may send at most {MAX_STREAMS} metric streams.")
    atomic = body.get("batchAtomicity", "NON_ATOMIC")
    if atomic not in ("ATOMIC", "NON_ATOMIC"):
        raise Problem("invalid", "batchAtomicity is ATOMIC or NON_ATOMIC.")
    written = 0
    failed: list[dict[str, Any]] = []
    for raw in items:
        try:
            series, points = _stream(raw, req)
        except Problem as problem:
            if atomic == "ATOMIC":
                raise
            failed.append({"message": problem.message, "metricData": raw})
            continue
        metric = await metrics.ensure_metric(req.session, series)
        await metrics.write_points(req.session, metric, points, max_points=MAX_POINTS)
        written += 1
    if written == 0:
        raise Problem("invalid", "No metric passed the checks, so none was written.")
    return Reply(200, {"failedMetricsCount": len(failed), "failedMetrics": failed}, {})


async def list_metrics(req: Req) -> Reply:
    compartment = required_query(req, "compartmentId")
    body = req.body
    subtree = req.query.get("compartmentIdInSubtree", "false") == "true"
    any_group = "resourceGroup" not in body
    group = body.get("resourceGroup") or None
    selector = summary.Selector(compartment, group, subtree, any_group)
    namespace = text_of(body, "namespace")
    name = text_of(body, "name")
    wanted = dict_of(body, "dimensionFilters")
    rows = await summary.find_metrics(req.session, selector, namespace, name)
    views: list[dict[str, Any]] = []
    for row in rows:
        labels = dict(row.labels)
        if not all(str(labels.get(key)) == str(value) for key, value in wanted.items()):
            continue
        if not req.caller.may_use_monitor(row.namespace):
            continue
        views.append(
            {
                "name": row.name,
                "namespace": row.namespace,
                "resourceGroup": summary.resource_group_of(row.scope),
                "compartmentId": row.scope.partition("/")[0],
                "dimensions": labels,
            }
        )
    return paged(req, views, KEYS)


async def summarize(req: Req) -> Reply:
    compartment = required_query(req, "compartmentId")
    body = req.body
    namespace = _text(body, "namespace")
    allowed(req, namespace)
    group = body.get("resourceGroup") or None
    single = mql.single_of(mql.parse(_text(body, "query")))
    end = moment(body["endTime"], "endTime") if body.get("endTime") else req.now
    start = (
        moment(body["startTime"], "startTime") if body.get("startTime") else end - DEFAULT_WINDOW
    )
    period = mql.interval_seconds(str(body.get("resolution") or "1m"))
    if period > single.interval:
        raise Problem("invalid", "resolution must be equal to or less than the query interval.")
    if end <= start:
        raise Problem("invalid", "endTime must be after startTime.")
    if end - start > max_range(period):
        raise Problem("invalid", "The time range is longer than this resolution may cover.")
    selector = summary.Selector(
        compartment, group, req.query.get("compartmentIdInSubtree") == "true"
    )
    data = await summary.summarize(
        req.session, selector, namespace, single, start, end, period, Budget()
    )
    return Reply(200, data, {})
