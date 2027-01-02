"""What Oracle's monitor handlers share: the stored items a client keeps and reads back, the lookups
of log groups and logs, the times of the wire, the durations, and the pages of a list.

Handlers take the topics' `Req` (the call, its caller, the path names, the query and the JSON
body), so a call is read the same way in both services. A handler answers a JSON value or a
Reply, and raises Problem (a base refusal) or Refused (Oracle's own words).
"""

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.monitor.common import LIST_LIMIT, Problem, Reply
from app.cloud.topics.oracle_shape import Req, bounded, stamp
from app.models import CloudLogGroup, CloudMonitorItem

CLOUD = "oracle"
# The list sizes. The facts file does not give Oracle's defaults, so these are this server's.
DEFAULT_LIMIT = 100
MAX_LIMIT = 1000
# The kinds of stored item, as the `kind` column names them.
GROUP = "loggroup"
SAVED = "savedsearch"
AGENT = "agent"
SUPPRESSION = "suppression"
# Log retention is in 30-day steps, up to 180 days.
RETENTION_STEP = 30
RETENTION_MAX = 180
DURATION = re.compile(r"^P(?:(\d{1,4})D)?(?:T(?:(\d{1,4})H)?(?:(\d{1,4})M)?(?:(\d{1,4})S)?)?$")

T = TypeVar("T")


def allowed(req: Req, name: str) -> None:
    """Refuses a name the key's monitor prefix does not cover."""
    if not req.caller.may_use_monitor(name):
        raise Problem("denied", "The key may not use this name.")


def visible[T](req: Req, views: Sequence[T], name_of: Callable[[T], str]) -> list[T]:
    """The rows the key may use. A list shows only these."""
    return [view for view in views if req.caller.may_use_monitor(name_of(view))]


def required_query(req: Req, name: str) -> str:
    value = req.query.get(name, "")
    if not value:
        raise Problem("invalid", f"The query parameter {name} is required.")
    return value


def moment(value: object, name: str) -> datetime:
    """An RFC 3339 time with a zone, as Oracle sends them. Stored in UTC."""
    if not isinstance(value, str) or not value:
        raise Problem("invalid", f"{name} must be an RFC 3339 time.")
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        raise Problem("invalid", f"{name} must be an RFC 3339 time.") from None
    if when.tzinfo is None:
        raise Problem("invalid", f"{name} must name a time zone.")
    return when.astimezone(UTC)


def duration(value: object, name: str) -> int:
    """An ISO 8601 duration such as PT5M, as seconds. Only days, hours, minutes and seconds."""
    match = DURATION.fullmatch(value) if isinstance(value, str) else None
    if match is None or value in ("P", "PT"):
        raise Problem("invalid", f"{name} must be an ISO 8601 duration such as PT5M.")
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    total = int(timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds).total_seconds())
    if total <= 0:
        raise Problem("invalid", f"{name} must be longer than zero.")
    return total


def offset_of(req: Req) -> int:
    """The page token is the position of the next row. Oracle's token form is not in the facts."""
    token = req.query.get("page", "")
    if token == "":
        return 0
    if not token.isdigit() or len(token) > 9:
        raise Problem("invalid", "The page is not valid.")
    return int(token)


def _ordered(
    req: Req, views: Sequence[dict[str, Any]], keys: Mapping[str, Callable[[Any], Any]]
) -> list[dict[str, Any]]:
    by = req.query.get("sortBy")
    if by is None:
        return list(views)
    if by not in keys:
        raise Problem("invalid", f"sortBy must be one of: {', '.join(keys)}.")
    order = req.query.get("sortOrder", "ASC").upper()
    if order not in ("ASC", "DESC"):
        raise Problem("invalid", "sortOrder must be ASC or DESC.")
    return sorted(views, key=lambda view: keys[by](view), reverse=order == "DESC")


def paged(
    req: Req,
    views: Sequence[dict[str, Any]],
    keys: Mapping[str, Callable[[Any], Any]] | None = None,
) -> Reply:
    """One page of a list, sorted by the query's sortBy when it has one. The next page's token is
    in the opc-next-page header, and only when rows are left."""
    ordered = _ordered(req, views, keys or {})
    start = offset_of(req)
    limit = bounded(req.query, "limit", 1, MAX_LIMIT, DEFAULT_LIMIT)
    headers = {"opc-next-page": str(start + limit)} if start + limit < len(ordered) else {}
    return Reply(200, ordered[start : start + limit], headers)


def no_conditions(req: Req) -> None:
    """Conditional calls (if-match) are refused and never ignored. Oracle's name for a failed
    if-match is NoEtagMatch, with status 412 (Oracle's common error page)."""
    if "if-match" in req.call.request.headers:
        raise Refused("NoEtagMatch", "A conditional call (if-match) is not built.", 412)


def retention_days(value: int | None) -> int | None:
    """Checks a retention: 30-day steps up to 180. None keeps the entries for ever."""
    if value is None:
        return None
    if value % RETENTION_STEP or not RETENTION_STEP <= value <= RETENTION_MAX:
        raise Problem("invalid", "retentionDuration must be 30, 60, 90 ... up to 180 days.")
    return value


def now_text(req: Req) -> str:
    return stamp(req.now)


def no_body(status: int = 204) -> Reply:
    return Reply(status, None, {})


async def item_get(
    session: AsyncSession, scope: str, kind: str, name: str
) -> CloudMonitorItem | None:
    statement = select(CloudMonitorItem).where(
        CloudMonitorItem.cloud == CLOUD,
        CloudMonitorItem.scope == scope,
        CloudMonitorItem.kind == kind,
        CloudMonitorItem.name == name,
    )
    return (await session.execute(statement)).scalar_one_or_none()


async def item_rows(session: AsyncSession, scope: str, kind: str) -> list[CloudMonitorItem]:
    statement = (
        select(CloudMonitorItem)
        .where(
            CloudMonitorItem.cloud == CLOUD,
            CloudMonitorItem.scope == scope,
            CloudMonitorItem.kind == kind,
        )
        .order_by(CloudMonitorItem.name)
        .limit(LIST_LIMIT)
    )
    return list((await session.execute(statement)).scalars().all())


async def item_put(
    session: AsyncSession, scope: str, kind: str, name: str, view: dict[str, Any]
) -> None:
    row = await item_get(session, scope, kind, name)
    if row is None:
        session.add(CloudMonitorItem(cloud=CLOUD, scope=scope, kind=kind, name=name, settings=view))
    else:
        row.settings = view
    await session.flush()


async def item_remove(session: AsyncSession, scope: str, kind: str, name: str) -> None:
    row = await item_get(session, scope, kind, name)
    if row is not None:
        await session.delete(row)
        await session.flush()


async def item_of(req: Req, kind: str, name: str) -> dict[str, Any]:
    """The stored view of one item. Missing, or not usable by the key, is refused alike. A saved
    search is named by `name`, and the others by `displayName`, so the prefix is checked on that."""
    row = await item_get(req.session, req.scope, kind, name)
    if row is None:
        raise Problem("missing", "The resource does not exist, or you cannot use it.")
    shown = row.settings.get("displayName") or row.settings.get("name") or ""
    allowed(req, str(shown))
    return dict(row.settings)


async def log_row(session: AsyncSession, scope: str, ocid: str) -> CloudLogGroup | None:
    """A log is a row of the log store: its name is its OCID, and its settings are its view."""
    statement = select(CloudLogGroup).where(
        CloudLogGroup.cloud == CLOUD, CloudLogGroup.scope == scope, CloudLogGroup.name == ocid
    )
    return (await session.execute(statement)).scalar_one_or_none()


async def log_of(req: Req, ocid: str) -> CloudLogGroup:
    row = await log_row(req.session, req.scope, ocid)
    if row is None:
        raise Problem("missing", "The log does not exist, or you cannot use it.")
    allowed(req, str(row.settings.get("displayName", "")))
    return row


async def logs_in(session: AsyncSession, scope: str, group_ocid: str) -> list[CloudLogGroup]:
    statement = (
        select(CloudLogGroup)
        .where(
            CloudLogGroup.cloud == CLOUD,
            CloudLogGroup.scope == scope,
            CloudLogGroup.settings["logGroupId"].astext == group_ocid,
        )
        .limit(LIST_LIMIT)
    )
    return list((await session.execute(statement)).scalars().all())
