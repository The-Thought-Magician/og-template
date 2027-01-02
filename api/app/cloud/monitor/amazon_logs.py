"""CloudWatch Logs: log groups, streams, events, retention, tags, and metric filters.

Events are written and read on our own tables (app/cloud/monitor/logs.py). A metric filter turns
each accepted event that its pattern matches into a point of its metric, at once. Queries are in
amazon_queries.py, the stored settings in amazon_store.py, and the refused calls at the end here.
"""

import base64
import binascii
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.monitor import logs
from app.cloud.monitor.amazon_base import (
    Ctx,
    Handler,
    epoch_ms,
    from_ms,
    item_delete_prefix,
    item_list,
    tags_from_map,
)
from app.cloud.monitor.amazon_filter import compile_pattern
from app.cloud.monitor.amazon_filters import (
    check_metric_filter,
    delete_metric_filter,
    delete_subscription,
    describe_metric_filters,
    describe_subscriptions,
    emit_points,
    put_metric_filter,
)
from app.cloud.monitor.amazon_groups import group_name, group_of, stream_of, streams_of
from app.cloud.monitor.amazon_settings import (
    delete_retention,
    list_group_tags,
    list_tags,
    put_retention,
    set_bearer,
    set_deletion_protection,
    tag_group,
    tag_resource,
    untag_group,
    untag_resource,
)
from app.cloud.monitor.amazon_store import empty
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import LIST_LIMIT, Problem
from app.models import CloudLogEntry, CloudLogGroup, CloudLogStream

NAME = "amazon"
MAX_EVENTS = 10_000
MAX_BATCH = 1_048_576
PER_EVENT = 26
MAX_SPAN = timedelta(hours=24)
MAX_AGE = timedelta(days=14)
MAX_AHEAD = timedelta(hours=2)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def encode_token(direction: str, entry: CloudLogEntry) -> str:
    micros = (entry.at.replace(tzinfo=UTC) - EPOCH) // timedelta(microseconds=1)
    return base64.urlsafe_b64encode(f"{direction}/{micros}/{entry.id}".encode()).decode()


def decode_token(token: str | None) -> tuple[str, tuple[datetime, int] | None]:
    """(direction, cursor). An empty token starts from the end asked for."""
    if not token:
        return "", None
    try:
        direction, micros, entry_id = base64.urlsafe_b64decode(token.encode()).decode().split("/")
        return direction, (EPOCH + timedelta(microseconds=int(micros)), int(entry_id))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise Problem("invalid", "The nextToken is not one this server gave.") from None


def _events_out(entries: list[CloudLogEntry], names: dict[int, str]) -> list[dict[str, Any]]:
    return [
        {
            "timestamp": epoch_ms(entry.at.replace(tzinfo=UTC)),
            "message": entry.body,
            "ingestionTime": epoch_ms(entry.received_at.replace(tzinfo=UTC)),
            "logStreamName": names.get(entry.stream_id, ""),
        }
        for entry in entries
    ]


# Groups and streams.


async def create_group(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    name = group_name(body)
    ctx.allow(name)
    if name.startswith("aws/"):
        raise Problem("invalid", "A log group name may not start with aws/.")
    settings = {
        "class": body.get("logGroupClass") or "STANDARD",
        "tags": tags_from_map(body.get("tags")),
        "deletion_protection": bool(body.get("deletionProtectionEnabled", False)),
        "bearer": False,
    }
    _, created = await logs.ensure_group(ctx.session, NAME, ctx.region, name, settings=settings)
    if not created:
        raise Problem("exists", "The specified log group already exists.")
    return {}


async def delete_group(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    if (group.settings or {}).get("deletion_protection"):
        raise Problem("invalid", "Deletion protection is on for this log group.")
    await item_delete_prefix(ctx.session, ctx.region, "metric_filter", group.name + ":")
    await ctx.session.delete(group)
    await ctx.session.flush()
    return {}


def _group_view(group: CloudLogGroup, ctx: Ctx, stored: dict[str, int]) -> dict[str, Any]:
    settings = group.settings or {}
    view: dict[str, Any] = {
        "logGroupName": group.name,
        "creationTime": epoch_ms(group.created_at.replace(tzinfo=UTC)),
        "metricFilterCount": stored.get(group.name, 0),
        "arn": ctx.arn("log-group:", group.name) + ":*",
        "logGroupArn": ctx.arn("log-group:", group.name) + ":*",
        "logGroupClass": settings.get("class", "STANDARD"),
        "deletionProtectionEnabled": bool(settings.get("deletion_protection", False)),
        "bearerTokenAuthenticationEnabled": bool(settings.get("bearer", False)),
        "storedBytes": 0,
    }
    if group.retention_days is not None:
        view["retentionInDays"] = group.retention_days
    return view


async def _filter_counts(ctx: Ctx) -> dict[str, int]:
    items = await item_list(ctx.session, ctx.region, "metric_filter", "", limit=100_000)
    counts: dict[str, int] = {}
    for item in items:
        owner = item.name.split(":", 1)[0]
        counts[owner] = counts.get(owner, 0) + 1
    return counts


async def describe_groups(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    prefix = str(body.get("logGroupNamePrefix") or "")
    wanted = body.get("logGroupIdentifiers")
    wanted_names = {group_name({"logGroupName": item}) for item in wanted} if wanted else None
    limit = min(max(1, int(body.get("limit", 50))), 50)
    statement = (
        select(CloudLogGroup)
        .where(
            CloudLogGroup.cloud == NAME,
            CloudLogGroup.scope == ctx.region,
            CloudLogGroup.name.startswith(prefix, autoescape=True),
        )
        .order_by(CloudLogGroup.name)
    )
    token = body.get("nextToken")
    if token:
        statement = statement.where(CloudLogGroup.name > str(token))
    groups = [
        g
        for g in (await ctx.session.execute(statement.limit(500))).scalars().all()
        if ctx.caller.may_use_monitor(g.name)
    ]
    if wanted_names is not None:
        groups = [g for g in groups if g.name in wanted_names]
    page = groups[:limit]
    counts = await _filter_counts(ctx)
    out: dict[str, Any] = {"logGroups": [_group_view(g, ctx, counts) for g in page]}
    if len(groups) > limit:
        out["nextToken"] = page[-1].name
    return out


async def create_stream(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    name = body["logStreamName"]
    if await stream_of(ctx.session, group, name) is not None:
        raise Problem("exists", "The specified log stream already exists.")
    ctx.session.add(CloudLogStream(group_id=group.id, name=name))
    await ctx.session.flush()
    return {}


async def delete_stream(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    stream = await stream_of(ctx.session, group, body["logStreamName"])
    if stream is None:
        raise Problem("missing", "The specified log stream does not exist.")
    await ctx.session.delete(stream)
    await ctx.session.flush()
    return {}


async def describe_streams(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    prefix = str(body.get("logStreamNamePrefix") or "")
    statement = select(CloudLogStream).where(
        CloudLogStream.group_id == group.id, CloudLogStream.name.startswith(prefix, autoescape=True)
    )
    # At most LIST_LIMIT streams are read, and their spans only; a group with more is read in part.
    statement = statement.order_by(CloudLogStream.name).limit(LIST_LIMIT)
    streams = list((await ctx.session.execute(statement)).scalars().all())
    spans = await _spans(ctx.session, group, [stream.id for stream in streams])
    descending = bool(body.get("descending", False))
    last = body.get("orderBy") == "LastEventTime"
    key = (
        (lambda s: spans.get(s.id, (None, None, None))[1] or EPOCH) if last else (lambda s: s.name)
    )
    streams.sort(key=key, reverse=descending)
    limit = min(max(1, int(body.get("limit", 50))), 50)
    out = []
    for stream in streams[:limit]:
        first, latest, stored = spans.get(stream.id, (None, None, None))
        view: dict[str, Any] = {
            "logStreamName": stream.name,
            "creationTime": epoch_ms(stream.created_at.replace(tzinfo=UTC)),
            "storedBytes": stored or 0,
            "arn": ctx.arn("log-group:", group.name) + f":log-stream:{stream.name}",
        }
        if first is not None and latest is not None:
            view["firstEventTimestamp"] = epoch_ms(first.replace(tzinfo=UTC))
            view["lastEventTimestamp"] = epoch_ms(latest.replace(tzinfo=UTC))
            view["lastIngestionTime"] = epoch_ms(latest.replace(tzinfo=UTC))
        out.append(view)
    return {"logStreams": out}


async def _spans(
    session: AsyncSession, group: CloudLogGroup, stream_ids: list[int]
) -> dict[int, tuple[Any, Any, int]]:
    if not stream_ids:
        return {}
    statement = (
        select(
            CloudLogEntry.stream_id,
            func.min(CloudLogEntry.at),
            func.max(CloudLogEntry.at),
            func.sum(func.octet_length(CloudLogEntry.body)),
        )
        .where(CloudLogEntry.group_id == group.id, CloudLogEntry.stream_id.in_(stream_ids))
        .group_by(CloudLogEntry.stream_id)
    )
    return {
        row[0]: (row[1], row[2], int(row[3] or 0))
        for row in (await session.execute(statement)).all()
    }


# Events.


async def put_events(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    stream_name = body["logStreamName"]
    stream = await stream_of(ctx.session, group, stream_name)
    if stream is None:
        raise Problem("missing", "The specified log stream does not exist.")
    now = ctx.now
    expired = now - timedelta(days=group.retention_days) if group.retention_days else None
    accepted, rejected = _accept(body["logEvents"], now, expired, stream_name)
    if accepted:
        moments = [event.at for event in accepted]
        if max(moments) - min(moments) > MAX_SPAN:
            raise Problem("invalid", "The events in a batch span more than 24 hours.")
    await logs.write(
        ctx.session,
        group,
        accepted,
        now=now,
        max_event=MAX_BATCH - PER_EVENT,
        max_batch=MAX_BATCH,
        per_event=PER_EVENT,
    )
    await emit_points(ctx, group, accepted)
    return {"rejectedLogEventsInfo": rejected} if rejected else {}


def _accept(
    events: list[Any], now: datetime, expired: datetime | None, stream: str
) -> tuple[list[logs.Event], dict[str, int]]:
    """The events to keep, with the indexes of those rejected, as the service reports them."""
    keep: list[logs.Event] = []
    rejected: dict[str, int] = {}
    for index, item in enumerate(events):
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("message"), str)
            or not item["message"]
        ):
            raise Problem("invalid", "An event needs a timestamp and a message.")
        if not isinstance(item.get("timestamp"), (int, float)) or isinstance(
            item.get("timestamp"), bool
        ):
            raise Problem("invalid", "An event needs a timestamp in milliseconds.")
        at = from_ms(item["timestamp"])
        if at < now - MAX_AGE:
            rejected["tooOldLogEventEndIndex"] = index
        elif expired is not None and at < expired:
            rejected["expiredLogEventEndIndex"] = index
        elif at > now + MAX_AHEAD:
            rejected.setdefault("tooNewLogEventStartIndex", index)
        else:
            keep.append(logs.Event(at=at, body=item["message"], stream=stream))
    return keep, rejected


async def get_events(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    stream = await stream_of(ctx.session, group, body["logStreamName"])
    if stream is None:
        raise Problem("missing", "The specified log stream does not exist.")
    limit = min(int(body.get("limit", MAX_EVENTS)), MAX_EVENTS)
    start = from_ms(body["startTime"]) if "startTime" in body else None
    end = from_ms(body["endTime"]) if "endTime" in body else None
    direction, cursor = decode_token(body.get("nextToken"))
    from_head = bool(body.get("startFromHead", False))
    newest_first = (direction == "b") if direction else not from_head

    async def keep(rows: list[CloudLogEntry]) -> list[bool]:
        return [row.stream_id == stream.id for row in rows]

    entries, _ = await logs.scan(
        ctx.session,
        group,
        keep,
        Budget(),
        limit=limit,
        start=start,
        end=end,
        after=cursor,
        newest_first=newest_first,
    )
    if not entries:
        token = body.get("nextToken") or ""
        return {"events": [], "nextForwardToken": token, "nextBackwardToken": token}
    if newest_first:
        entries = list(reversed(entries))
    names = {stream.id: stream.name}
    first, last = entries[0], entries[-1]
    return {
        "events": _events_out(entries, names),
        "nextForwardToken": encode_token("f", last),
        "nextBackwardToken": encode_token("b", first),
    }


async def filter_events(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    group = await group_of(ctx, group_name(body))
    if body.get("logStreamNames") and body.get("logStreamNamePrefix"):
        raise Problem("invalid", "Give logStreamNames or logStreamNamePrefix, not both.")
    names = await streams_of(ctx.session, group)
    wanted = None
    if body.get("logStreamNames"):
        wanted = {name for name in body["logStreamNames"]}
    elif body.get("logStreamNamePrefix"):
        prefix = str(body["logStreamNamePrefix"])
        wanted = {name for name in names.values() if name.startswith(prefix)}
    allowed = None if wanted is None else {sid for sid, name in names.items() if name in wanted}
    test = compile_pattern(str(body.get("filterPattern") or ""))
    limit = min(int(body.get("limit", MAX_EVENTS)), MAX_EVENTS)
    start = from_ms(body["startTime"]) if "startTime" in body else None
    end = from_ms(body["endTime"]) if "endTime" in body else None
    direction, cursor = decode_token(body.get("nextToken"))
    newest_first = (direction == "b") if direction else not bool(body.get("startFromHead", True))

    async def keep(rows: list[CloudLogEntry]) -> list[bool]:
        return [(allowed is None or row.stream_id in allowed) and test(row.body) for row in rows]

    found, after = await logs.scan(
        ctx.session,
        group,
        keep,
        Budget(),
        limit=limit,
        start=start,
        end=end,
        after=cursor,
        newest_first=newest_first,
    )
    events = _events_out(found, names)
    for view, entry in zip(events, found, strict=True):
        view["eventId"] = str(entry.id)
    out: dict[str, Any] = {"events": events, "searchedLogStreams": []}
    if after is not None and found:
        out["nextToken"] = encode_token("b" if newest_first else "f", found[-1])
    return out


def refused(message: str) -> Handler:
    """A call that needs another service, or a feature this server does not have."""

    async def run(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
        raise Problem("invalid", message)

    return run


ANOTHER = "This call needs another AWS service, which this server does not have."
NOT_BUILT = "This call is not built on this server."


HANDLERS: dict[str, Handler] = {
    "CreateLogGroup": create_group,
    "DeleteLogGroup": delete_group,
    "DescribeLogGroups": describe_groups,
    "CreateLogStream": create_stream,
    "DeleteLogStream": delete_stream,
    "DescribeLogStreams": describe_streams,
    "PutLogEvents": put_events,
    "GetLogEvents": get_events,
    "FilterLogEvents": filter_events,
    "PutRetentionPolicy": put_retention,
    "DeleteRetentionPolicy": delete_retention,
    "PutLogGroupDeletionProtection": set_deletion_protection,
    "PutBearerTokenAuthentication": set_bearer,
    "TagLogGroup": tag_group,
    "UntagLogGroup": untag_group,
    "ListTagsLogGroup": list_group_tags,
    "TagResource": tag_resource,
    "UntagResource": untag_resource,
    "ListTagsForResource": list_tags,
    "PutMetricFilter": put_metric_filter,
    "DeleteMetricFilter": delete_metric_filter,
    "DescribeMetricFilters": describe_metric_filters,
    "TestMetricFilter": check_metric_filter,
    "DescribeSubscriptionFilters": describe_subscriptions,
    "DeleteSubscriptionFilter": delete_subscription,
    "DescribeDestinations": empty("destinations"),
    "PutSubscriptionFilter": refused(ANOTHER),
    "PutDestination": refused(ANOTHER),
    "PutDestinationPolicy": refused(ANOTHER),
    "DeleteDestination": refused(NOT_BUILT),
    "AssociateKmsKey": refused(ANOTHER),
    "DisassociateKmsKey": refused(ANOTHER),
    "AssociateSourceToS3TableIntegration": refused(ANOTHER),
    "DisassociateSourceFromS3TableIntegration": refused(ANOTHER),
    "ListSourcesForS3TableIntegration": refused(ANOTHER),
    "CreateExportTask": refused(ANOTHER),
    "CancelExportTask": refused(ANOTHER),
    "DescribeExportTasks": refused(ANOTHER),
    "CreateImportTask": refused(ANOTHER),
    "CancelImportTask": refused(ANOTHER),
    "DescribeImportTasks": refused(ANOTHER),
    "DescribeImportTaskBatches": refused(ANOTHER),
    "CreateDelivery": refused(ANOTHER),
    "DeleteDelivery": refused(ANOTHER),
    "DescribeDeliveries": refused(ANOTHER),
    "GetDelivery": refused(ANOTHER),
    "UpdateDeliveryConfiguration": refused(ANOTHER),
    "DeleteDeliveryDestination": refused(ANOTHER),
    "DescribeDeliveryDestinations": refused(ANOTHER),
    "GetDeliveryDestination": refused(ANOTHER),
    "PutDeliveryDestination": refused(ANOTHER),
    "DeleteDeliveryDestinationPolicy": refused(ANOTHER),
    "GetDeliveryDestinationPolicy": refused(ANOTHER),
    "PutDeliveryDestinationPolicy": refused(ANOTHER),
    "DeleteDeliverySource": refused(ANOTHER),
    "DescribeDeliverySources": refused(ANOTHER),
    "GetDeliverySource": refused(ANOTHER),
    "PutDeliverySource": refused(ANOTHER),
    "PutIntegration": refused(ANOTHER),
    "GetIntegration": refused(ANOTHER),
    "ListIntegrations": refused(ANOTHER),
    "DeleteIntegration": refused(ANOTHER),
    "PutSyslogConfiguration": refused(ANOTHER),
    "DeleteSyslogConfiguration": refused(ANOTHER),
    "ListSyslogConfigurations": refused(ANOTHER),
    "GetLogObject": refused(ANOTHER),
    "GetLogRecord": refused(ANOTHER),
    "GetLogFields": refused(ANOTHER),
    "CreateLogAnomalyDetector": refused(NOT_BUILT),
    "GetLogAnomalyDetector": refused(NOT_BUILT),
    "ListLogAnomalyDetectors": refused(NOT_BUILT),
    "UpdateLogAnomalyDetector": refused(NOT_BUILT),
    "DeleteLogAnomalyDetector": refused(NOT_BUILT),
    "ListAnomalies": refused(NOT_BUILT),
    "UpdateAnomaly": refused(NOT_BUILT),
    "CreateScheduledQuery": refused(NOT_BUILT),
    "GetScheduledQuery": refused(NOT_BUILT),
    "GetScheduledQueryHistory": refused(NOT_BUILT),
    "UpdateScheduledQuery": refused(NOT_BUILT),
    "DeleteScheduledQuery": refused(NOT_BUILT),
    "ListScheduledQueries": refused(NOT_BUILT),
    "TestTransformer": refused(NOT_BUILT),
}
