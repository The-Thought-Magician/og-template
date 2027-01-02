"""The configuration a Google client stores and reads back: log sinks, exclusions, log-based
metrics, log buckets, views, links, log scopes, saved queries, settings, uptime checks and the
monitored resource types. The monitor does not act on these (a sink writes nowhere here), so each
one is checked, stored as its JSON, and listed or read back. Names are kept as the client gave them.
"""

import re
import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy import false, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.monitor import google_filter
from app.cloud.monitor.common import Problem
from app.cloud.monitor.google_names import flag, mask_of, parent_of, text_of
from app.models import CloudMonitorItem

# The most items one list reads from the database. A list past it is cut, not read on.
LIST_LIMIT = 1000

NAME = "google"
MAX_EXCLUSIONS = 10
# Not confirmed: the discovery text gives the sink name rule and the destinations, not this limit.
SINK_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}$")
ID = re.compile(r"^[A-Za-z0-9_\-]{1,100}$")
DESTINATIONS = (
    "storage.googleapis.com/",
    "bigquery.googleapis.com/projects/",
    "pubsub.googleapis.com/projects/",
    "logging.googleapis.com/projects/",
)
PERIODS = (60, 300, 600, 900)
# Each kind's collection, and the query key its id comes in on create (None: the body's name).
KINDS: dict[str, tuple[str, str | None]] = {
    "sink": ("sinks", None),
    "exclusion": ("exclusions", None),
    "logMetric": ("metrics", None),
    "bucket": ("buckets", "bucketId"),
    "view": ("views", "viewId"),
    "link": ("links", "linkId"),
    "logScope": ("logScopes", "logScopeId"),
    "savedQuery": ("savedQueries", "savedQueryId"),
    "uptime": ("uptimeCheckConfigs", None),
}


def item_split(name: str, collection: str) -> tuple[str, str]:
    """(parent, id) of a resource name in `collection`. The id may hold slashes, as a log-based
    metric's name does. The parent may hold `locations/L`, as a bucket's does."""
    marker = f"/{collection}/"
    index = name.find(marker)
    if index < 0:
        raise Problem("invalid", f"The name must hold /{collection}/ after its parent.")
    parent, ident = name[:index], name[index + len(marker) :]
    parent_of(parent)
    if not ident:
        raise Problem("invalid", "The name has no id.")
    return parent, ident


def new_id() -> str:
    return str(uuid.uuid4().int % 10**15)


def _out(item: CloudMonitorItem) -> dict[str, Any]:
    return {**item.settings, "name": item.name}


def within(statement: Any, caller: Caller, column: Any) -> Any:
    """The key's own names, in the query itself, so a list reads only what it may show and stays
    within LIST_LIMIT. A key without a prefix sees nothing."""
    if caller.monitor_prefix is None:
        return statement.where(false())
    return statement.where(column.startswith(caller.monitor_prefix, autoescape=True)).limit(
        LIST_LIMIT
    )


async def find(session: AsyncSession, kind: str, scope: str, name: str) -> CloudMonitorItem | None:
    statement = select(CloudMonitorItem).where(
        CloudMonitorItem.cloud == NAME,
        CloudMonitorItem.scope == scope,
        CloudMonitorItem.kind == kind,
        CloudMonitorItem.name == name,
    )
    return (await session.execute(statement)).scalar_one_or_none()


async def _exists_or_missing(
    session: AsyncSession, kind: str, scope: str, name: str
) -> CloudMonitorItem:
    item = await find(session, kind, scope, name)
    if item is None:
        raise Problem("missing", f"{kind} {name} does not exist.")
    return item


def _check_name(name: str) -> None:
    if not name or len(name) > 1000:
        raise Problem("invalid", "The name must be 1 to 1000 characters.")


def _destination(value: str) -> None:
    if not value.startswith(DESTINATIONS):
        raise Problem(
            "invalid",
            "destination must be a Cloud Storage, BigQuery, Pub/Sub or Logging destination.",
        )


def _filter_text(body: Mapping[str, Any], *, required: bool) -> str:
    text = text_of(body, "filter", required=required, limit=20_000)
    google_filter.parse(text)
    return text


def clean(kind: str, body: Mapping[str, Any], parent: str, ident: str) -> dict[str, Any]:
    """The stored JSON of one kind, checked. Unknown fields are kept as the client sent them."""
    settings = dict(body)
    settings.pop("name", None)
    if kind == "sink":
        if not SINK_NAME.match(ident):
            raise Problem(
                "invalid",
                "The sink name must be 1 to 100 letters, digits, dots, dashes or underscores.",
            )
        _destination(text_of(body, "destination", required=True))
        _filter_text(body, required=False)
        settings["disabled"] = flag(body.get("disabled"))
        settings["writerIdentity"] = f"serviceAccount:sink-{ident}@local.invalid"
    elif kind == "exclusion":
        if not ID.match(ident):
            raise Problem(
                "invalid",
                "The exclusion name must be 1 to 100 letters, digits, dashes or underscores.",
            )
        _filter_text(body, required=True)
        settings["disabled"] = flag(body.get("disabled"))
    elif kind == "logMetric":
        _check_name(ident)
        _filter_text(body, required=True)
        settings["disabled"] = flag(body.get("disabled"))
        if body.get("metricDescriptor") is None:
            settings["metricDescriptor"] = {"metricKind": "DELTA"}
    elif kind == "bucket":
        retention = body.get("retentionDays", 0)
        if not isinstance(retention, int) or retention < 0:
            raise Problem("invalid", "retentionDays must be a whole number, 0 or more.")
        settings["retentionDays"] = retention or 30
        settings["locked"] = flag(body.get("locked"))
        settings["analyticsEnabled"] = flag(body.get("analyticsEnabled"))
    elif kind == "view":
        _filter_text(body, required=False)
    elif kind == "uptime":
        period = body.get("period", "60s")
        if period not in {f"{p}s" for p in PERIODS}:
            raise Problem("invalid", "period must be 60s, 300s, 600s or 900s.")
        try:
            timeout = float(str(body.get("timeout", "10s")).removesuffix("s"))
        except ValueError:
            raise Problem(
                "invalid", "timeout must be a duration in seconds, such as 10s."
            ) from None
        if not 1 <= timeout <= 60:
            raise Problem("invalid", "timeout must be 1 to 60 seconds.")
        if "httpCheck" in body and "tcpCheck" in body:
            raise Problem("invalid", "An uptime check is an HTTP check or a TCP check, not both.")
        settings["disabled"] = flag(body.get("disabled"))
    settings["parent"] = parent
    return settings


async def create(
    call: Call,
    caller: Caller,
    kind: str,
    parent: str,
    body: Mapping[str, Any],
    query: Mapping[str, list[str]],
) -> dict[str, Any]:
    collection, query_key = KINDS[kind]
    if kind == "uptime":
        ident = new_id()
    elif query_key is not None:
        ident = (query.get(query_key) or [""])[0] or str(body.get("name", ""))
    else:
        ident = str(body.get("name", ""))
    if not ident:
        raise Problem("invalid", "The id of the new item is missing.")
    name = f"{parent}/{collection}/{ident}"
    if not caller.may_use_monitor(name):
        raise Problem("denied", "This key may not make that item.")
    if kind == "exclusion":
        count = await call.session.scalar(
            select(func.count())
            .select_from(CloudMonitorItem)
            .where(
                CloudMonitorItem.cloud == NAME,
                CloudMonitorItem.scope == parent,
                CloudMonitorItem.kind == kind,
            )
        )
        if (count or 0) >= MAX_EXCLUSIONS:
            raise Problem("limit", f"A resource may have at most {MAX_EXCLUSIONS} exclusions.")
    if await find(call.session, kind, parent, name) is not None:
        raise Problem("exists", f"{kind} {name} already exists.")
    settings = clean(kind, body, parent, ident)
    if kind == "uptime":
        name = f"{parent}/{collection}/{ident}"
    call.session.add(
        CloudMonitorItem(cloud=NAME, scope=parent, kind=kind, name=name, settings=settings)
    )
    await call.session.flush()
    return _wrap(kind, {**settings, "name": name})


def _wrap(kind: str, value: dict[str, Any]) -> dict[str, Any]:
    """Buckets, views, links and the like are long-running in Google: the answer is an Operation."""
    if kind in ("bucket", "link"):
        return {"name": f"{value['name']}/operation", "done": True, "response": value}
    return value


async def get(call: Call, caller: Caller, kind: str, name: str) -> dict[str, Any]:
    collection, _ = KINDS[kind]
    parent, _ident = item_split(name, collection)
    if not caller.may_use_monitor(name):
        raise Problem("denied", "This key may not read that item.")
    return _out(await _exists_or_missing(call.session, kind, parent, name))


async def listing(
    call: Call, caller: Caller, kind: str, parent: str, query: Mapping[str, list[str]]
) -> dict[str, Any]:
    """Every item of the kind under the parent that the key may see, in name order."""
    statement = (
        select(CloudMonitorItem)
        .where(
            CloudMonitorItem.cloud == NAME,
            CloudMonitorItem.scope == parent,
            CloudMonitorItem.kind == kind,
        )
        .order_by(CloudMonitorItem.name)
    )
    rows = (
        (await call.session.execute(within(statement, caller, CloudMonitorItem.name)))
        .scalars()
        .all()
    )
    visible = [_out(row) for row in rows if caller.may_use_monitor(row.name)]
    key = {
        "sink": "sinks",
        "exclusion": "exclusions",
        "logMetric": "metrics",
        "bucket": "buckets",
        "view": "views",
        "link": "links",
        "logScope": "logScopes",
        "savedQuery": "savedQueries",
        "uptime": "uptimeCheckConfigs",
    }[kind]
    return {key: visible}


async def replace(
    call: Call, caller: Caller, kind: str, name: str, body: Mapping[str, Any]
) -> dict[str, Any]:
    collection, _ = KINDS[kind]
    parent, ident = item_split(name, collection)
    if not caller.may_use_monitor(name):
        raise Problem("denied", "This key may not change that item.")
    item = await _exists_or_missing(call.session, kind, parent, name)
    item.settings = clean(kind, body, parent, ident)
    await call.session.flush()
    return _out(item)


async def patch(
    call: Call,
    caller: Caller,
    kind: str,
    name: str,
    body: Mapping[str, Any],
    query: Mapping[str, list[str]],
) -> dict[str, Any]:
    """Changes the fields named in updateMask. With no mask, the item is replaced, as Google
    does."""
    names = mask_of((query.get("updateMask") or [""])[0])
    if names is None:
        return await replace(call, caller, kind, name, body)
    collection, _ = KINDS[kind]
    parent, ident = item_split(name, collection)
    if not caller.may_use_monitor(name):
        raise Problem("denied", "This key may not change that item.")
    item = await _exists_or_missing(call.session, kind, parent, name)
    merged = dict(item.settings)
    for field_name in names:
        top = field_name.split(".")[0]
        if top in body:
            merged[top] = body[top]
    item.settings = clean(kind, {**merged, "name": ident}, parent, ident)
    await call.session.flush()
    return _out(item)


async def delete(call: Call, caller: Caller, kind: str, name: str) -> dict[str, Any]:
    collection, _ = KINDS[kind]
    parent, _ident = item_split(name, collection)
    if not caller.may_use_monitor(name):
        raise Problem("denied", "This key may not delete that item.")
    item = await _exists_or_missing(call.session, kind, parent, name)
    if kind == "bucket" and item.settings.get("locked"):
        raise Problem("invalid", "A locked bucket cannot be deleted.")
    await call.session.delete(item)
    return {}


async def settings_of(
    call: Call,
    caller: Caller,
    name: str,
    kind: str,
    suffix: str,
    patch_body: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Settings and CMEK settings of a parent: one stored item per parent, with defaults when unset.
    A patch merges the fields it sends into the stored ones."""
    parent_of(name)
    item_name = f"{name}/{suffix}"
    if not caller.may_use_monitor(item_name):
        raise Problem("denied", "This key may not read those settings.")
    item = await find(call.session, kind, name, item_name)
    current = dict(item.settings) if item is not None else {}
    if patch_body is not None:
        current.update({k: v for k, v in patch_body.items() if k != "name"})
        if item is None:
            call.session.add(
                CloudMonitorItem(
                    cloud=NAME, scope=name, kind=kind, name=item_name, settings=current
                )
            )
        else:
            item.settings = current
        await call.session.flush()
    return {**current, "name": item_name}


def locations(name: str) -> dict[str, Any]:
    """A location of a parent: `projects/P/locations/L`, with its id as its display name."""
    parent = parent_of(name)
    location = (
        name[len(parent) + len("/locations/") :] if name.startswith(parent + "/locations/") else ""
    )
    if not location:
        raise Problem("invalid", "The location name must look like projects/P/locations/L.")
    return {"name": name, "locationId": location, "displayName": location}


def uptime_ips() -> dict[str, Any]:
    """The checker addresses Google publishes. This server runs no checker, so the list is empty."""
    return {"uptimeCheckIps": [], "nextPageToken": ""}


def resource_types() -> dict[str, Any]:
    """The monitored resource types this server names. Google lists more; see the docs."""
    global_type = {
        "name": "monitoredResourceDescriptors/global",
        "type": "global",
        "displayName": "Global",
        "labels": [{"key": "project_id", "valueType": "STRING"}],
        "launchStage": "GA",
    }
    return {"resourceDescriptors": [global_type]}
