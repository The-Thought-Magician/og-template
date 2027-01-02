"""SearchLogs: runs a Logging query over the logs its streams name, in a time range, and pages
the rows it makes.

A stream names a compartment, and optionally a log group and a log, by OCID or by display name.
Only the logs the key may use are searched. The leading `where` filters run while the entries are
read, so the rows kept are few; the operators after them run over the kept rows. The whole answer
is built in one read, and a page is a slice of it, so a next page runs the query again inside the
same budget.
"""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.cloud.monitor import logs
from app.cloud.monitor import oracle_lql as lql
from app.cloud.monitor import oracle_lql_eval as evaluate
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import LIST_LIMIT, Problem, Reply
from app.cloud.monitor.oracle_base import CLOUD, GROUP, item_rows, moment, offset_of, visible
from app.cloud.topics.oracle_shape import Req, bounded, flag_of, stamp
from app.models import CloudLogEntry, CloudLogGroup

# The longest time range one search covers. The facts file does not give Oracle's limit.
MAX_RANGE = timedelta(days=31)
# Entries read per step of the scan.
CAP = 10_000
# A row is (time, id, document). The id breaks ties, and it is unique across all logs.
Found = tuple[datetime, int, dict[str, Any]]


async def _group_ids(req: Req, compartment: str, name: str) -> set[str]:
    rows = await item_rows(req.session, req.scope, GROUP)
    return {
        row.name
        for row in rows
        if row.settings.get("compartmentId") == compartment
        and name in (row.name, row.settings.get("displayName"))
    }


async def _logs_of(req: Req, stream: str) -> list[CloudLogGroup]:
    """The logs a stream names, which the key may use. A stream that names no log is refused."""
    parts = stream.split("/")
    # The root compartment of a tenancy has the tenancy's OCID, and its groups are searched too.
    if len(parts) > 3 or not parts[0].startswith(("ocid1.compartment.", "ocid1.tenancy.")):
        raise Problem("invalid", 'A stream is "<compartment>[/<log group>[/<log>]]".')
    compartment = parts[0]
    statement = (
        select(CloudLogGroup)
        .where(
            CloudLogGroup.cloud == CLOUD,
            CloudLogGroup.scope == req.scope,
            CloudLogGroup.settings["compartmentId"].astext == compartment,
        )
        .limit(LIST_LIMIT)
    )
    found = list((await req.session.execute(statement)).scalars().all())
    if len(parts) >= 2:
        groups = await _group_ids(req, compartment, parts[1])
        found = [row for row in found if row.settings.get("logGroupId") in groups]
    if len(parts) == 3:
        found = [row for row in found if parts[2] in (row.name, row.settings.get("displayName"))]
    found = visible(req, found, lambda row: str(row.settings.get("displayName", "")))
    if not found:
        raise Problem("missing", "A stream names no log that exists, or the key may not use it.")
    return found


def _doc(entry: CloudLogEntry, log: CloudLogGroup, scope: str) -> dict[str, Any]:
    """The document a filter and an operator read: the time, the content, the id, the log's
    place, and the fields the batch gave (source, type, subject)."""
    return {
        "datetime": stamp(entry.at),
        "logContent": entry.body,
        "id": entry.insert_id or "",
        "oracle": {
            "tenancyId": scope,
            "compartmentId": log.settings.get("compartmentId"),
            "logGroupId": log.settings.get("logGroupId"),
            "logId": log.name,
        },
        **dict(entry.fields or {}),
    }


async def _scan(
    req: Req,
    log: CloudLogGroup,
    leading: list[tuple[Any, ...]],
    budget: Budget,
    start: datetime,
    end: datetime,
) -> list[Found]:
    """The entries of one log in the range that the leading filters accept, with their order key."""

    async def keep(rows: list[CloudLogEntry]) -> list[bool]:
        if not leading:
            return [True] * len(rows)
        docs = [_doc(row, log, req.scope) for row in rows]
        return [all(evaluate.value(expr, doc) is True for expr in leading) for doc in docs]

    found: list[Found] = []
    after = None
    while True:
        kept, after = await logs.scan(
            req.session, log, keep, budget, limit=CAP, start=start, end=end, after=after
        )
        found.extend((row.at, row.id, _doc(row, log, req.scope)) for row in kept)
        if after is None:
            return found


def _type_of(item: Any) -> str:
    if isinstance(item, bool):
        return "BOOLEAN"
    if isinstance(item, (int, float)):
        return "NUMBER"
    if isinstance(item, str):
        return "STRING"
    if isinstance(item, list):
        return "ARRAY"
    return "UNKNOWN_ENUM_VALUE"


def _fields(rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The field names of the rows, each with the type of its first value that is not null."""
    types: dict[str, str] = {}
    for row in rows:
        for name, item in row.items():
            if types.get(name, "UNKNOWN_ENUM_VALUE") == "UNKNOWN_ENUM_VALUE" and item is not None:
                types[name] = _type_of(item)
            types.setdefault(name, "UNKNOWN_ENUM_VALUE")
    return [{"fieldName": name, "fieldType": kind} for name, kind in types.items()]


async def search_logs(req: Req) -> Reply:
    body = req.body
    start = moment(body.get("timeStart"), "timeStart")
    end = moment(body.get("timeEnd"), "timeEnd")
    if end <= start:
        raise Problem("invalid", "timeEnd must be after timeStart.")
    if end - start > MAX_RANGE:
        raise Problem("invalid", "The time range is longer than a search may cover.")
    text = body.get("searchQuery")
    if not isinstance(text, str):
        raise Problem("invalid", "searchQuery is required.")
    want_fields = flag_of(body, "isReturnFieldInfo", False)
    query = lql.parse(text)
    leading, rest = lql.split_filter(query)
    budget = Budget()
    chosen: dict[str, CloudLogGroup] = {}
    for stream in query.streams:
        for log in await _logs_of(req, stream):
            chosen.setdefault(log.name, log)
    found: list[Found] = []
    for log in chosen.values():
        found.extend(await _scan(req, log, leading, budget, start, end))
    found.sort(key=lambda item: (item[0], item[1]))
    rows = evaluate.run(rest, [doc for _, _, doc in found], budget)
    first = offset_of(req)
    limit = bounded(req.query, "limit", 1, 1000, 100)
    shown = rows[first : first + limit]
    headers = {"opc-next-page": str(first + limit)} if first + limit < len(rows) else {}
    answer: dict[str, Any] = {
        "results": [{"data": row} for row in shown],
        "summary": {"resultCount": len(rows), "fieldCount": 0},
    }
    if want_fields:
        fields = _fields(rows)
        answer["fields"] = fields
        answer["summary"]["fieldCount"] = len(fields)
    return Reply(200, answer, headers)
