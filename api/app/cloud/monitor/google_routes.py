"""The route table of Google's monitor calls: which method and path goes to which handler, and for
which Google API the key is checked. A path is matched before it is unquoted, so an encoded slash
in a log id stays inside its segment. Each handler gets the path's names, the JSON body, and the
query as lists of values, and answers a JSON object or a Reply.
"""

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.monitor import (
    google_alerts,
    google_config,
    google_entries,
    google_query,
    google_series,
)
from app.cloud.monitor.common import Reply
from app.cloud.monitor.google_config import KINDS

Query = Mapping[str, list[str]]
Handler = Callable[
    [Call, Caller, Mapping[str, str], dict[str, Any], Query], Awaitable[dict[str, Any] | Reply]
]

_OWNER = r"(?:projects|organizations|folders|billingAccounts)/[^/]+"
PARENT = rf"(?P<parent>{_OWNER}(?:/locations/[^/]+)?)"
PROJECT = r"(?P<parent>projects/[^/]+)"


@dataclass(frozen=True)
class Route:
    method: str
    pattern: re.Pattern[str]
    api: str
    handler: Handler


def _config(kind: str, method: str) -> Handler:
    """The handler of one stored kind for one verb."""

    async def create(
        call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
    ) -> dict[str, Any]:
        made = await google_config.create(call, caller, kind, p["parent"], body, q)
        # A sync bucket create answers the bucket; only createAsync answers an Operation.
        return made["response"] if kind == "bucket" else made

    async def listing(
        call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
    ) -> dict[str, Any]:
        return await google_config.listing(call, caller, kind, p["parent"], q)

    async def get(
        call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
    ) -> dict[str, Any]:
        return await google_config.get(call, caller, kind, p["name"])

    async def patch(
        call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
    ) -> dict[str, Any]:
        return await google_config.patch(call, caller, kind, p["name"], body, q)

    async def replace(
        call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
    ) -> dict[str, Any]:
        return await google_config.replace(call, caller, kind, p["name"], body)

    async def delete(
        call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
    ) -> dict[str, Any]:
        return await google_config.delete(call, caller, kind, p["name"])

    return {
        "create": create,
        "list": listing,
        "get": get,
        "patch": patch,
        "replace": replace,
        "delete": delete,
    }[method]


def _item_routes(api: str, base: str, kind: str, parent_re: str, collection: str) -> list[Route]:
    """Collection and item routes for one kind: create and list on the parent, and get, patch,
    put and delete on the item."""
    item = rf"^/{base}/(?P<name>{parent_re}/{collection}/[^:]+)$"
    return [
        Route(
            "POST", re.compile(rf"^/{base}/{parent_re}/{collection}$"), api, _config(kind, "create")
        ),
        Route(
            "GET", re.compile(rf"^/{base}/{parent_re}/{collection}$"), api, _config(kind, "list")
        ),
        Route("GET", re.compile(item), api, _config(kind, "get")),
        Route("PATCH", re.compile(item), api, _config(kind, "patch")),
        Route("PUT", re.compile(item), api, _config(kind, "replace")),
        Route("DELETE", re.compile(item), api, _config(kind, "delete")),
    ]


def _logging_routes() -> list[Route]:
    routes = [
        Route("POST", re.compile(r"^/v2/entries:write$"), "logging", _write),
        Route("POST", re.compile(r"^/v2/entries:list$"), "logging", _list),
        Route("POST", re.compile(r"^/v2/entries:tail$"), "logging", _tail),
        Route("POST", re.compile(r"^/v2/entries:copy$"), "logging", _copy),
        Route("GET", re.compile(rf"^/v2/{PARENT}/logs$"), "logging", _logs),
        Route(
            "DELETE",
            re.compile(rf"^/v2/(?P<name>{_OWNER}/logs/[^/]+)$"),
            "logging",
            _logs_delete,
        ),
        Route("GET", re.compile(r"^/v2/monitoredResourceDescriptors$"), "logging", _resources),
        Route(
            "GET",
            re.compile(r"^/v2/(?P<name>projects/[^/]+/locations/[^/]+)$"),
            "logging",
            _location,
        ),
        Route("POST", re.compile(rf"^/v2/{PARENT}/buckets:createAsync$"), "logging", _bucket_async),
        Route(
            "POST",
            re.compile(rf"^/v2/(?P<name>{PARENT}/buckets/[^/:]+):updateAsync$"),
            "logging",
            _bucket_update_async,
        ),
        Route(
            "POST",
            re.compile(rf"^/v2/(?P<name>{PARENT}/buckets/[^/:]+):undelete$"),
            "logging",
            _nothing,
        ),
    ]
    for kind in ("settings", "cmekSettings"):
        pattern = re.compile(rf"^/v2/(?P<name>{_OWNER})/{kind}$")
        routes.append(Route("GET", pattern, "logging", _setting(kind, "GET")))
        routes.append(Route("PATCH", pattern, "logging", _setting(kind, "PATCH")))
    for kind, (collection, _query) in KINDS.items():
        if kind == "uptime":
            continue
        parent_re = rf"{PARENT}/buckets/[^/]+" if kind in ("view", "link") else PARENT
        routes.extend(_item_routes("logging", "v2", kind, parent_re, collection))
    return routes


def _monitoring_routes() -> list[Route]:
    routes = [
        Route("POST", re.compile(rf"^/v3/{PROJECT}/timeSeries$"), "monitoring", _ts_create),
        Route(
            "POST",
            re.compile(rf"^/v3/{PROJECT}/timeSeries:createService$"),
            "monitoring",
            _ts_create,
        ),
        Route("GET", re.compile(rf"^/v3/{PROJECT}/timeSeries$"), "monitoring", _ts_list),
        Route("POST", re.compile(rf"^/v3/{PROJECT}/timeSeries:query$"), "monitoring", _ts_query),
        Route("GET", re.compile(r"^/v3/uptimeCheckIps$"), "monitoring", _uptime_ips),
        Route(
            "POST",
            re.compile(
                rf"^/v3/(?P<name>{PROJECT}/notificationChannels/[^:]+):sendVerificationCode$"
            ),
            "monitoring",
            _send_code,
        ),
        Route(
            "POST",
            re.compile(rf"^/v3/(?P<name>{PROJECT}/notificationChannels/[^:]+):verify$"),
            "monitoring",
            _verify,
        ),
        Route(
            "POST",
            re.compile(
                rf"^/v3/(?P<name>{PROJECT}/notificationChannels/[^:]+):getVerificationCode$"
            ),
            "monitoring",
            _get_code,
        ),
    ]
    routes.extend(_policy_routes())
    routes.extend(_channel_routes())
    routes.extend(_item_routes("monitoring", "v3", "uptime", PROJECT, "uptimeCheckConfigs"))
    return routes


def _policy_routes() -> list[Route]:
    item = rf"^/v3/(?P<name>{PROJECT}/alertPolicies/[^:]+)$"
    coll = rf"^/v3/{PROJECT}/alertPolicies$"
    return [
        Route("POST", re.compile(coll), "monitoring", _policy_create),
        Route("GET", re.compile(coll), "monitoring", _policy_list),
        Route("GET", re.compile(item), "monitoring", _policy_get),
        Route("PATCH", re.compile(item), "monitoring", _policy_patch),
        Route("DELETE", re.compile(item), "monitoring", _policy_delete),
    ]


def _channel_routes() -> list[Route]:
    item = rf"^/v3/(?P<name>{PROJECT}/notificationChannels/[^:]+)$"
    coll = rf"^/v3/{PROJECT}/notificationChannels$"
    return [
        Route("POST", re.compile(coll), "monitoring", _channel_create),
        Route("GET", re.compile(coll), "monitoring", _channel_list),
        Route("GET", re.compile(item), "monitoring", _channel_get),
        Route("PATCH", re.compile(item), "monitoring", _channel_patch),
        Route("DELETE", re.compile(item), "monitoring", _channel_delete),
    ]


def _setting(kind: str, verb: str) -> Handler:
    """Settings and CMEK settings: a GET reads them, a PATCH merges the body into them."""

    async def handler(
        call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
    ) -> dict[str, Any]:
        patch = body if verb == "PATCH" else None
        return await google_config.settings_of(call, caller, p["name"], kind, kind, patch)

    return handler


# Logging handlers. Each takes the path's names, the body and the query.


async def _write(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any] | Reply:
    return await google_entries.write(call, caller, body)


async def _list(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_entries.list_entries(call, caller, body)


async def _tail(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_entries.tail(call, caller, body)


async def _copy(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    raise Refused(
        "UNIMPLEMENTED",
        "Copying logs to Cloud Storage needs Cloud Storage, which this server does not have.",
        501,
    )


async def _logs(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_entries.list_logs(call, caller, p["parent"], q)


async def _logs_delete(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_entries.delete_log(call, caller, p["name"])


async def _resources(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return google_config.resource_types()


async def _location(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return google_config.locations(p["name"])


async def _bucket_async(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_config.create(call, caller, "bucket", p["parent"], body, q)


async def _bucket_update_async(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    result = await google_config.patch(call, caller, "bucket", p["name"], body, q)
    return google_config._wrap(
        "bucket", result
    )  # updateAsync answers an Operation, as createAsync does


async def _nothing(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return {}


# Monitoring handlers.


async def _ts_create(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_series.create(call, caller, p["parent"], body)


async def _ts_list(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_series.list_series(call.session, caller, p["parent"], q, call.now)


async def _ts_query(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_query.run(
        call.session,
        caller,
        p["parent"],
        str(body.get("query") or ""),
        call.now,
        size=body.get("pageSize"),
        token=body.get("pageToken"),
    )


async def _uptime_ips(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return google_config.uptime_ips()


async def _policy_create(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_alerts.policy_create(call, caller, p["parent"], body)


async def _policy_list(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_alerts.policy_list(call, caller, p["parent"], q)


async def _policy_get(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_alerts.policy_get(call, caller, p["name"])


async def _policy_patch(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_alerts.policy_patch(call, caller, p["name"], body, q)


async def _policy_delete(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_alerts.policy_delete(call, caller, p["name"])


async def _channel_create(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_alerts.channel_create(call, caller, p["parent"], body)


async def _channel_list(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_alerts.channel_list(call, caller, p["parent"], q)


async def _channel_get(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_alerts.channel_get(call, caller, p["name"])


async def _channel_patch(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_alerts.channel_patch(call, caller, p["name"], body, q)


async def _channel_delete(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_alerts.channel_delete(call, caller, p["name"])


async def _send_code(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_alerts.send_code(call, caller, p["name"])


async def _verify(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_alerts.verify(call, caller, p["name"], body)


async def _get_code(
    call: Call, caller: Caller, p: Mapping[str, str], body: dict[str, Any], q: Query
) -> dict[str, Any]:
    return await google_alerts.get_code(call, caller, p["name"])


ROUTES: tuple[Route, ...] = tuple(_logging_routes() + _monitoring_routes())
