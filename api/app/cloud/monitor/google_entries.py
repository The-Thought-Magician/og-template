"""Cloud Logging's entries and logs: write, list with a filter and pages, tail, and the logs of a
parent. A log is a group named by its id within its parent, and each entry keeps its payload
text, its payload kind and the rest of the LogEntry in `fields`, so the JSON it gives back is the
one it got.
"""

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.monitor import google_filter, logs
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import LIST_LIMIT, Problem, Reply
from app.cloud.monitor.google_names import (
    DEFAULT_PAGE,
    flag,
    log_id_of,
    log_name,
    moment,
    page_size,
    parent_of,
    rfc3339,
    seal,
    unseal,
)
from app.models import CloudLogEntry, CloudLogGroup

NAME = "google"
# Not confirmed: the discovery text gives no entry or request size limit. These are our own.
MAX_WRITE = 1000
MAX_EVENT = 256 * 1024
MAX_BATCH = 10 * 1024 * 1024
MAX_RESOURCES = 100
MAX_TAIL = 1000
SEVERITIES = (
    "DEFAULT",
    "DEBUG",
    "INFO",
    "NOTICE",
    "WARNING",
    "ERROR",
    "CRITICAL",
    "ALERT",
    "EMERGENCY",
)
PAYLOADS = ("textPayload", "jsonPayload", "protoPayload")
# The LogEntry fields that are kept as they are, next to the payload.
KEPT = (
    "resource",
    "labels",
    "httpRequest",
    "operation",
    "trace",
    "spanId",
    "traceSampled",
    "sourceLocation",
    "split",
    "otel",
)
ORDERS = {"timestamp asc": False, "timestamp desc": True}


def _payload(entry: Mapping[str, Any]) -> tuple[str, str]:
    """The payload kind and its text. A JSON or proto payload is stored as sorted JSON text."""
    present = [kind for kind in PAYLOADS if kind in entry]
    if len(present) > 1:
        raise Problem("invalid", "An entry has more than one payload.")
    kind = present[0] if present else "textPayload"
    value = entry.get(kind, "")
    if kind == "textPayload":
        if not isinstance(value, str):
            raise Problem("invalid", "textPayload must be text.")
        return kind, value
    if not isinstance(value, dict):
        raise Problem("invalid", f"{kind} must be an object.")
    return kind, json.dumps(value, sort_keys=True, separators=(",", ":"))


def _default(value: Any, name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise Problem("invalid", f"{name} must be an object.")
    return value


def event_of(entry: Any, defaults: Mapping[str, Any], now: datetime) -> tuple[str, str, logs.Event]:
    """One LogEntry from a write, as (parent, log id, event). Defaults fill what the entry lacks."""
    if not isinstance(entry, dict):
        raise Problem("invalid", "Each entry must be an object.")
    name = entry.get("logName") or defaults.get("logName")
    if not isinstance(name, str) or not name:
        raise Problem("invalid", "An entry needs a logName, or the request needs a default.")
    parent, log_id = log_id_of(name)
    resource = entry.get("resource") or defaults.get("resource")
    if not isinstance(resource, dict) or not resource.get("type"):
        raise Problem("invalid", "An entry needs a resource with a type.")
    kind, body = _payload(entry)
    at = moment(entry["timestamp"]) if entry.get("timestamp") else now
    severity = entry.get("severity", "DEFAULT")
    if severity not in SEVERITIES:
        raise Problem("invalid", f"severity {severity!r} is not one the service knows.")
    labels = {
        **_default(defaults.get("labels"), "labels"),
        **_default(entry.get("labels"), "labels"),
    }
    fields: dict[str, Any] = {key: entry[key] for key in KEPT if key in entry}
    fields.update({"resource": resource, "labels": labels, "payloadKind": kind})
    insert_id = entry.get("insertId") or None
    if insert_id is not None and not isinstance(insert_id, str):
        raise Problem("invalid", "insertId must be text.")
    event = logs.Event(
        at=at,
        body=body,
        fields=fields,
        severity=severity,
        insert_id=insert_id,
    )
    return parent, log_id, event


def view(group: CloudLogGroup, entry: CloudLogEntry) -> dict[str, Any]:
    """The LogEntry JSON of a stored entry. The filter runs over the same dict."""
    data: dict[str, Any] = dict(entry.fields or {})
    kind = str(data.pop("payloadKind", "textPayload"))
    data["logName"] = log_name(group.scope, group.name)
    data["timestamp"] = rfc3339(entry.at)
    data["receiveTimestamp"] = rfc3339(entry.received_at)
    if entry.severity:
        data["severity"] = entry.severity
    if entry.insert_id:
        data["insertId"] = entry.insert_id
    data[kind] = json.loads(entry.body) if kind != "textPayload" else entry.body
    return data


def _partial(errors: dict[int, Problem]) -> Reply:
    """The error of a partly written batch: each bad entry by its index, as Google sends it."""
    details = {
        str(index): {"code": 400, "message": problem.message} for index, problem in errors.items()
    }
    error = {
        "code": 400,
        "message": "Some log entries were not written.",
        "status": "INVALID_ARGUMENT",
        "details": [
            {
                "@type": "type.googleapis.com/google.logging.v2.WriteLogEntriesPartialErrors",
                "logEntryErrors": details,
            }
        ],
    }
    return Reply(status=400, body={"error": error})


async def write(call: Call, caller: Caller, body: dict[str, Any]) -> dict[str, Any] | Reply:
    entries = body.get("entries") or []
    if not isinstance(entries, list):
        raise Problem("invalid", "entries must be a list.")
    if len(entries) > MAX_WRITE:
        # A bad request, not a quota: Google answers it as INVALID_ARGUMENT.
        raise Problem("invalid", f"A request writes at most {MAX_WRITE} entries.")
    defaults = {
        "logName": body.get("logName"),
        "resource": body.get("resource"),
        "labels": body.get("labels"),
    }
    partial = flag(body.get("partialSuccess"))
    dry_run = flag(body.get("dryRun"))
    groups: dict[tuple[str, str], list[logs.Event]] = {}
    errors: dict[int, Problem] = {}
    for index, entry in enumerate(entries):
        try:
            parent, log_id, event = event_of(entry, defaults, call.now)
            if not caller.may_use_monitor(log_name(parent, log_id)):
                raise Problem("denied", "This key may not write to that log.")
        except Problem as problem:
            if not partial:
                raise
            errors[index] = problem
            continue
        groups.setdefault((parent, log_id), []).append(event)
    if not dry_run:
        for (parent, log_id), events in groups.items():
            group, _ = await logs.ensure_group(call.session, NAME, parent, log_id)
            await logs.write(
                call.session, group, events, now=call.now, max_event=MAX_EVENT, max_batch=MAX_BATCH
            )
    if errors:
        return _partial(errors)
    return {}


async def _rows(
    session: AsyncSession,
    group_ids: list[int],
    *,
    newest: bool,
    after: tuple[datetime, int] | None,
    since: datetime | None,
) -> list[CloudLogEntry]:
    statement = select(CloudLogEntry).where(CloudLogEntry.group_id.in_(group_ids))
    if since is not None:
        statement = statement.where(CloudLogEntry.at >= since)
    if after is not None:
        moment_ = tuple_(CloudLogEntry.at, CloudLogEntry.id)
        statement = statement.where(
            moment_ < tuple_(*after) if newest else moment_ > tuple_(*after)
        )
    if newest:
        statement = statement.order_by(CloudLogEntry.at.desc(), CloudLogEntry.id.desc())
    else:
        statement = statement.order_by(CloudLogEntry.at.asc(), CloudLogEntry.id.asc())
    statement = statement.limit(logs.CHUNK)
    return list((await session.execute(statement)).scalars().all())


async def scan(
    session: AsyncSession,
    groups: Mapping[int, CloudLogGroup],
    tree: tuple[Any, ...] | None,
    budget: Budget,
    *,
    size: int,
    newest: bool,
    after: tuple[datetime, int] | None,
    since: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Reads the entries of the groups in chunks, keeps those the filter accepts, and stops at
    `size` of them. Returns the kept LogEntry objects and the token to continue, if any."""
    kept: list[dict[str, Any]] = []
    cursor = after
    while True:
        rows = await _rows(session, list(groups), newest=newest, after=cursor, since=since)
        if not rows:
            return kept, None
        budget.read_rows(len(rows))
        views = [view(groups[row.group_id], row) for row in rows]
        flags = await google_filter.evaluate(tree, views, budget)
        for index, (row, item, accepted) in enumerate(zip(rows, views, flags, strict=True)):
            cursor = (row.at, row.id)
            if accepted:
                budget.keep(len(json.dumps(item)))
                kept.append(item)
                if len(kept) == size:
                    more = index < len(rows) - 1 or len(rows) == logs.CHUNK
                    token = {"t": rfc3339(row.at), "i": row.id} if more else None
                    return kept, token
        if len(rows) < logs.CHUNK:
            return kept, None


async def _visible_groups(
    session: AsyncSession, caller: Caller, names: list[str]
) -> dict[int, CloudLogGroup]:
    parents = sorted({parent_of(name) for name in names})
    statement = select(CloudLogGroup).where(
        CloudLogGroup.cloud == NAME, CloudLogGroup.scope.in_(parents)
    )
    # Every group of the names is read into one IN list, so the list is capped.
    statement = statement.limit(LIST_LIMIT + 1)
    found = (await session.execute(statement)).scalars().all()
    if len(found) > LIST_LIMIT:
        raise Problem("too_much", "The names hold too many logs. Narrow resourceNames.")
    return {
        group.id: group
        for group in found
        if caller.may_use_monitor(log_name(group.scope, group.name))
    }


def _resource_names(body: Mapping[str, Any]) -> list[str]:
    names = body.get("resourceNames")
    if names is None and body.get("projectIds"):
        names = [f"projects/{project}" for project in body["projectIds"]]
    if not isinstance(names, list) or not names or len(names) > MAX_RESOURCES:
        raise Problem("invalid", f"resourceNames must hold one to {MAX_RESOURCES} names.")
    if not all(isinstance(name, str) for name in names):
        raise Problem("invalid", "Each resource name must be text.")
    return names


async def list_entries(call: Call, caller: Caller, body: dict[str, Any]) -> dict[str, Any]:
    names = _resource_names(body)
    order = body.get("orderBy") or "timestamp asc"
    if not isinstance(order, str) or order not in ORDERS:
        raise Problem("invalid", "orderBy must be timestamp asc or timestamp desc.")
    tree = google_filter.parse(body.get("filter") or "")
    size = page_size(body.get("pageSize"))
    after = _position(unseal(body.get("pageToken")))
    groups = await _visible_groups(call.session, caller, names)
    if not groups:
        return {"entries": []}
    kept, token = await scan(
        call.session, groups, tree, Budget(), size=size, newest=ORDERS[order], after=after
    )
    result: dict[str, Any] = {"entries": kept}
    if token is not None:
        result["nextPageToken"] = seal(token)
    return result


def _position(token: Mapping[str, Any]) -> tuple[datetime, int] | None:
    """The (time, id) a page token stopped at. A token with other values is refused."""
    if not token:
        return None
    try:
        return moment(token["t"]), int(token["i"])
    except (KeyError, TypeError, ValueError):
        raise Problem("invalid", "The page token is not valid.") from None


def _first(query: Mapping[str, Any], key: str) -> Any:
    """The first value of a query key. The route gives every query key as a list of values."""
    values = query.get(key)
    if isinstance(values, list):
        return values[0] if values else None
    return values


def _window(text: Any) -> timedelta:
    """A buffer window as Google sends a duration, such as 2s. Missing is 2 seconds."""
    if text is None or text == "":
        return timedelta(seconds=2)
    if not isinstance(text, str) or not text.endswith("s"):
        raise Problem("invalid", "bufferWindow must be a duration in seconds, such as 2s.")
    try:
        seconds = float(text[:-1])
    except ValueError:
        raise Problem(
            "invalid", "bufferWindow must be a duration in seconds, such as 2s."
        ) from None
    if not 0 <= seconds <= 60:
        raise Problem("invalid", "bufferWindow must be from 0 to 60 seconds.")
    return timedelta(seconds=seconds)


async def tail(call: Call, caller: Caller, body: dict[str, Any]) -> dict[str, Any]:
    """The tail call streams in Google. Over this door it gives one message: the entries of the
    last buffer window, oldest first, at most MAX_TAIL of them. The stream is not kept open."""
    names = _resource_names(body)
    tree = google_filter.parse(body.get("filter") or "")
    window = _window(body.get("bufferWindow"))
    groups = await _visible_groups(call.session, caller, names)
    if not groups:
        return {"entries": [], "suppressionInfo": []}
    kept, _ = await scan(
        call.session,
        groups,
        tree,
        Budget(),
        size=MAX_TAIL,
        newest=False,
        after=None,
        since=call.now - window,
    )
    return {"entries": kept, "suppressionInfo": []}


async def list_logs(
    call: Call, caller: Caller, parent: str, query: Mapping[str, Any]
) -> dict[str, Any]:
    """The log names of a parent, in name order, a page at a time."""
    size = page_size(_first(query, "pageSize"), default=DEFAULT_PAGE)
    position = unseal(_first(query, "pageToken"))
    statement = select(CloudLogGroup).where(
        CloudLogGroup.cloud == NAME, CloudLogGroup.scope == parent
    )
    if position.get("after"):
        statement = statement.where(CloudLogGroup.name > str(position["after"]))
    limit = size + 200
    statement = statement.order_by(CloudLogGroup.name).limit(limit)
    found = (await call.session.execute(statement)).scalars().all()
    visible = [g for g in found if caller.may_use_monitor(log_name(g.scope, g.name))]
    page = visible[:size]
    result: dict[str, Any] = {"logNames": [log_name(g.scope, g.name) for g in page]}
    # The next page starts after the last name that was looked at, so a filtered-out run of
    # names cannot stall the listing.
    if len(visible) > size:
        result["nextPageToken"] = seal({"after": page[-1].name})
    elif len(found) == limit:
        result["nextPageToken"] = seal({"after": found[-1].name})
    return result


async def delete_log(call: Call, caller: Caller, name: str) -> dict[str, Any]:
    """Removes every entry of one log. The log itself stays, as Google keeps its name."""
    parent, log_id = log_id_of(name)
    if not caller.may_use_monitor(log_name(parent, log_id)):
        raise Problem("denied", "This key may not delete that log.")
    group = await logs.find_group(call.session, NAME, parent, log_id)
    if group is None:
        raise Problem("missing", "The log does not exist.")
    await call.session.execute(delete(CloudLogEntry).where(CloudLogEntry.group_id == group.id))
    return {}
