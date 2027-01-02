"""CloudWatch Logs queries: StartQuery runs a Logs Insights query over our entries at once, and
keeps its rows as an item until it is read. GetQueryResults pages through the kept rows.

A query is answered in full by StartQuery; the service would run it in the background. Not
confirmed: the official client only reads the result after StartQuery, so the result is the same.
"""

import uuid
from typing import Any

from sqlalchemy import false, select, text

from app.cloud.call import Refused
from app.cloud.monitor import amazon_insights as insights
from app.cloud.monitor import logs
from app.cloud.monitor.amazon_base import Ctx, epoch_ms, from_seconds, item_get, item_put
from app.cloud.monitor.amazon_groups import group_name, group_of
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem
from app.models import CloudLogEntry, CloudLogGroup, CloudMonitorItem

NAME = "amazon"
# Groups one summary reads at most.
GROUP_LIMIT = 1000
MAX_QUERIES_READ = 1000
MAX_QUERIES = 1000
MAX_RESULTS = 10_000
MAX_GROUPS = 50
QUERY_KIND = "query"


def _names(body: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for member in ("logGroupNames", "logGroupIdentifiers"):
        for item in body.get(member) or []:
            names.append(group_name({"logGroupName": item}))
    if body.get("logGroupName"):
        names.append(group_name(body))
    if not names:
        raise Problem("invalid", "A query needs a log group.")
    if len(names) > MAX_GROUPS:
        raise Problem("invalid", f"A query reads at most {MAX_GROUPS} log groups.")
    return sorted(set(names))


async def start_query(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    if body.get("queryLanguage", "CWLI") != "CWLI":
        raise Problem(
            "invalid", "Only the CloudWatch Logs Insights language is built on this server."
        )
    start, end = body["startTime"], body["endTime"]
    if start >= end:
        raise Problem("invalid", "startTime must be before endTime.")
    try:
        query = insights.parse(body["queryString"])
    except insights.Malformed as error:
        raise Refused("MalformedQueryException", error.message, 400) from None
    names = _names(body)
    groups: list[CloudLogGroup] = [await group_of(ctx, name) for name in names]
    budget = Budget()
    rows, stats = await insights.run(
        ctx.session, groups, query, start=from_seconds(start), end=from_seconds(end), budget=budget
    )
    if len(rows) > MAX_RESULTS:
        rows = rows[:MAX_RESULTS]
    query_id = str(uuid.uuid4())
    settings = {
        "queryId": query_id,
        "queryString": body["queryString"],
        "logGroupNames": names,
        "status": "Complete",
        "createTime": epoch_ms(ctx.now),
        "results": [[list(pair) for pair in row] for row in rows],
        "statistics": stats,
        "logGroupsScanned": len(groups),
    }
    await item_put(ctx.session, ctx.region, QUERY_KIND, query_id, settings, ctx.now)
    return {"queryId": query_id}


async def _query(ctx: Ctx, query_id: str) -> dict[str, Any]:
    item = await item_get(ctx.session, ctx.region, QUERY_KIND, query_id)
    if item is None:
        raise Problem("missing", "The query does not exist.")
    for name in item.settings["logGroupNames"]:
        if not ctx.caller.may_use_monitor(name):
            raise Problem("missing", "The query does not exist.")
    return dict(item.settings)


async def stop_query(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    settings = await _query(ctx, body["queryId"])
    return {"success": settings["status"] != "Complete"}


def _page_of(body: dict[str, Any]) -> tuple[int, int]:
    """The offset and size of a page. A token is our own number, and a size is 1 to MAX_RESULTS."""
    token = body.get("nextToken")
    if token and (not isinstance(token, str) or not (token.isascii() and token.isdigit())):
        raise Problem("invalid", "The next token is not one this server gives.")
    offset = int(token) if token else 0
    size = MAX_RESULTS if body.get("maxItems") is None else body["maxItems"]
    if not isinstance(size, int) or not 1 <= size <= MAX_RESULTS:
        raise Problem("invalid", f"A page holds 1 to {MAX_RESULTS} results.")
    return offset, size


async def get_results(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    settings = await _query(ctx, body["queryId"])
    offset, size = _page_of(body)
    rows = settings["results"]
    page = rows[offset : offset + size]
    results = [[{"field": field, "value": value} for field, value in row] for row in page]
    statistics = settings["statistics"]
    out: dict[str, Any] = {
        "queryLanguage": "CWLI",
        "results": results,
        "statistics": {
            "recordsMatched": statistics.get("recordsMatched", 0.0),
            "recordsScanned": statistics.get("recordsScanned", 0.0),
            "bytesScanned": statistics.get("bytesScanned", 0.0),
            "estimatedRecordsSkipped": 0.0,
            "estimatedBytesSkipped": 0.0,
            "logGroupsScanned": float(settings["logGroupsScanned"]),
        },
        "status": settings["status"],
    }
    if offset + size < len(rows):
        out["nextToken"] = str(offset + size)
    return out


async def describe_queries(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    wanted_max = body.get("maxResults")
    if wanted_max is not None and not (
        isinstance(wanted_max, int) and 1 <= wanted_max <= MAX_QUERIES
    ):
        raise Problem("invalid", f"maxResults is 1 to {MAX_QUERIES}.")
    prefix = ctx.caller.monitor_prefix
    if prefix is None:
        return {"queries": []}
    # The key's prefix and the other filters are in the query, so the limit counts only this key's
    # rows.
    statement = select(CloudMonitorItem).where(
        CloudMonitorItem.cloud == NAME,
        CloudMonitorItem.scope == ctx.region,
        CloudMonitorItem.kind == QUERY_KIND,
        text(
            "NOT EXISTS (SELECT 1 "
            "FROM jsonb_array_elements_text(cloud_monitor_items.settings -> 'logGroupNames') "
            "AS g(name) WHERE LEFT(g.name, :size) <> :prefix)"
        ).bindparams(prefix=prefix, size=len(prefix)),
    )
    wanted_group = group_name(body) if body.get("logGroupName") else None
    if wanted_group:
        statement = statement.where(
            CloudMonitorItem.settings["logGroupNames"].contains([wanted_group])
        )
    status = body.get("status")
    if status:
        statement = statement.where(CloudMonitorItem.settings["status"].astext == status)
    items = (
        (
            await ctx.session.execute(
                statement.order_by(CloudMonitorItem.name).limit(MAX_QUERIES_READ)
            )
        )
        .scalars()
        .all()
    )
    out = []
    for item in items:
        settings = item.settings
        out.append(
            {
                "queryId": settings["queryId"],
                "queryString": settings["queryString"],
                "status": settings["status"],
                "createTime": settings["createTime"],
                "logGroupName": settings["logGroupNames"][0],
                "queryLanguage": "CWLI",
            }
        )
    return {"queries": out[: wanted_max or MAX_QUERIES]}


async def groups_for_query(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    settings = await _query(ctx, body["queryId"])
    return {"logGroupIdentifiers": settings["logGroupNames"]}


async def group_fields(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    """The field names of the newest entries of a group, and the share of entries that has each."""
    group = await group_of(ctx, group_name(body))
    counts: dict[str, int] = {}
    total = 0
    newest = await logs.page(ctx.session, group, limit=1000, newest_first=True)
    for entry in newest:
        total += 1
        for field in _fields_of(group, entry):
            counts[field] = counts.get(field, 0) + 1
    fields = [
        {"name": name, "percent": int(round(100 * count / total))}
        for name, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
    ]
    return {"logGroupFields": fields}


def _fields_of(group: CloudLogGroup, entry: CloudLogEntry) -> list[str]:
    row = insights.row_of(group, entry, "")
    return [name for name in row if not name.startswith("@")]


async def aggregate_summaries(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    """Counts of the groups by their class. Not confirmed: the service also groups by data
    source."""
    statement = select(CloudLogGroup).where(
        CloudLogGroup.cloud == NAME, CloudLogGroup.scope == ctx.region
    )
    # The key's prefix is applied in the query, and the read is cut at a limit, so a key reads only
    # its own groups.
    if ctx.caller.monitor_prefix is None:
        statement = statement.where(false())
    else:
        statement = statement.where(
            CloudLogGroup.name.startswith(ctx.caller.monitor_prefix, autoescape=True)
        )
    statement = statement.limit(GROUP_LIMIT)
    groups = [
        g
        for g in (await ctx.session.execute(statement)).scalars().all()
        if ctx.caller.may_use_monitor(g.name)
    ]
    by_class: dict[str, int] = {}
    for group in groups:
        cls = str((group.settings or {}).get("class", "STANDARD"))
        if body.get("logGroupClass") and cls != body["logGroupClass"]:
            continue
        by_class[cls] = by_class.get(cls, 0) + 1
    summaries = [
        {"logGroupCount": count, "groupingIdentifiers": [{"key": "logGroupClass", "value": cls}]}
        for cls, count in sorted(by_class.items())
    ]
    return {"aggregateLogGroupSummaries": summaries}
