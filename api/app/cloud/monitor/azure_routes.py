"""The route table of Azure's monitor calls: which method and path goes to which handler, and for
which
API the token is checked. A path is matched before it is unquoted, so an encoded slash stays inside
its segment. The ARM paths ignore case, as ARM does. Each handler gets the path's names and the
query, and answers a JSON object or a Reply.
"""

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.monitor import azure_alerts, azure_groups, azure_ingest, azure_metrics, azure_query

Query = Mapping[str, list[str]]
Handler = Callable[[Call, Caller, Mapping[str, str], Query], Awaitable[Any]]


@dataclass(frozen=True)
class Route:
    method: str
    pattern: re.Pattern[str]
    # The key of the API's audience in azure_auth.AUDIENCES.
    api: str
    handler: Handler


ARM = re.IGNORECASE
ALERTS = (
    r"/subscriptions/(?P<sub>[^/]+)/resourceGroups/(?P<rg>[^/]+)"
    r"/providers/Microsoft\.Insights/metricAlerts"
)
ALERT = ALERTS + r"/(?P<name>[^/]+)"
GROUPS = (
    r"/subscriptions/(?P<sub>[^/]+)/resourceGroups/(?P<rg>[^/]+)"
    r"/providers/Microsoft\.Insights/actionGroups"
)
GROUP = GROUPS + r"/(?P<name>[^/]+)"
ALL_ALERTS = r"/subscriptions/(?P<sub>[^/]+)/providers/Microsoft\.Insights/metricAlerts"
ALL_GROUPS = r"/subscriptions/(?P<sub>[^/]+)/providers/Microsoft\.Insights/actionGroups"


def _arm(method: str, path: str, handler: Handler) -> Route:
    return Route(method, re.compile(f"^{path}$", ARM), "arm", handler)


ROUTES: list[Route] = [
    # Logs Ingestion, and the log queries of the log analytics API.
    Route(
        "POST",
        re.compile(r"^/dataCollectionRules/(?P<rule>[^/]+)/streams/(?P<stream>[^/]+)$"),
        "ingest",
        azure_ingest.upload,
    ),
    Route(
        "POST",
        re.compile(r"^/v1/workspaces/(?P<workspace>[^/]+)/query$"),
        "logs",
        azure_query.workspace_query,
    ),
    Route(
        "GET",
        re.compile(r"^/v1/workspaces/(?P<workspace>[^/]+)/query$"),
        "logs",
        azure_query.workspace_query,
    ),
    Route(
        "POST",
        re.compile(r"^/v1/(?P<resource>subscriptions/.+)/query$"),
        "logs",
        azure_query.resource_query,
    ),
    Route(
        "GET",
        re.compile(r"^/v1/(?P<resource>subscriptions/.+)/query$"),
        "logs",
        azure_query.resource_query,
    ),
    Route("POST", re.compile(r"^/v1/\$batch$"), "logs", azure_query.batch),
    Route(
        "GET",
        re.compile(r"^/v1/workspaces/(?P<workspace>[^/]+)/metadata$"),
        "logs",
        azure_query.metadata,
    ),
    Route(
        "POST",
        re.compile(r"^/v1/workspaces/(?P<workspace>[^/]+)/metadata$"),
        "logs",
        azure_query.metadata,
    ),
    # Metrics: the batch read, and a resource's custom metric push.
    Route(
        "POST",
        re.compile(r"^/subscriptions/(?P<sub>[^/]+)/metrics:getBatch$", ARM),
        "metrics",
        azure_metrics.batch_read,
    ),
    Route(
        "POST",
        re.compile(
            r"^/(?P<resource>subscriptions/[^/]+/resourceGroups/[^/]+/providers/.+)/metrics$", ARM
        ),
        "push",
        azure_metrics.push,
    ),
    # Metric alerts.
    _arm("GET", ALL_ALERTS, azure_alerts.list_in_subscription),
    _arm("GET", ALERTS, azure_alerts.list_in_group),
    _arm("GET", ALERT, azure_alerts.get),
    _arm("PUT", ALERT, azure_alerts.put),
    _arm("PATCH", ALERT, azure_alerts.patch),
    _arm("DELETE", ALERT, azure_alerts.delete),
    _arm("GET", ALERT + r"/status", azure_alerts.status_list),
    _arm("GET", ALERT + r"/status/(?P<statusName>[^/]+)", azure_alerts.status_one),
    # Action groups.
    _arm("GET", ALL_GROUPS, azure_groups.list_in_subscription),
    _arm("GET", GROUPS, azure_groups.list_in_group),
    _arm("GET", GROUP, azure_groups.get),
    _arm("PUT", GROUP, azure_groups.put),
    _arm("PATCH", GROUP, azure_groups.patch),
    _arm("DELETE", GROUP, azure_groups.delete),
    _arm("POST", GROUP + r"/createNotifications", azure_groups.create_notifications),
    _arm(
        "GET",
        GROUP + r"/notificationStatus/(?P<notificationId>[^/]+)",
        azure_groups.notification_status,
    ),
    _arm("POST", GROUP + r"/subscribe", azure_groups.subscribe),
]


def claims(path: str) -> bool:
    """Whether the path is one of the monitor calls of Azure, whatever its method."""
    return any(route.pattern.match(path) for route in ROUTES)


def find(method: str, path: str) -> tuple[Route, dict[str, str]]:
    """The route for a method and a path, with the names the path holds. A path with another method
    is refused as not allowed, and an unknown path as not found."""
    matched = False
    for route in ROUTES:
        found = route.pattern.match(path)
        if found is None:
            continue
        matched = True
        if route.method == method:
            names = {
                key: unquote(value) for key, value in found.groupdict().items() if value is not None
            }
            return route, names
    if matched:
        raise Refused("MethodNotAllowed", "This method is not allowed on this path.", 405)
    raise Refused("NotFound", "No monitor call has this name.", 404)
