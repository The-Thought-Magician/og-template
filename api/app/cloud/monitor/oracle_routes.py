"""The route table of Oracle's monitor calls: which method and path goes to which handler.

A path is matched as sent, still percent-encoded, and the names in it are unquoted after. Each
handler takes the call's `Req` (its caller, names, query and JSON body) and answers a JSON value or
a Reply. The signed calls check the HTTP signature first, so a handler always has its caller. A
path the table does not have is refused with 404, and a known path with another method with 405.

Order matters: a fixed path such as `/alarms/status` is listed before `/alarms/{alarmId}`.
"""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.monitor import (
    oracle_alarms,
    oracle_ingest,
    oracle_logs,
    oracle_metrics,
    oracle_search,
    oracle_suppress,
)
from app.cloud.monitor.common import Problem
from app.cloud.topics.oracle_shape import Req, args_of, decode_json, invalid

Handler = Callable[[Req], Awaitable[Any]]
INGEST = "/20200831"
SEARCH = "/20190909"
MANAGE = "/20200531"
MONITOR = "/20180401"


@dataclass(frozen=True)
class Route:
    method: str
    pattern: re.Pattern[str]
    handler: Handler


def _route(method: str, template: str, handler: Handler) -> Route:
    """`{name}` is one path part, and every other character is itself."""
    regex = ""
    for part in re.split(r"(\{\w+\})", template):
        if part.startswith("{") and part.endswith("}"):
            regex += f"(?P<{part[1:-1]}>[^/]+)"
        else:
            regex += re.escape(part)
    return Route(method, re.compile(regex), handler)


def _item(store: oracle_logs.Store, verb: str) -> Handler:
    """The handler of one verb of a stored kind. The one path name is the item's OCID."""

    async def handle(req: Req) -> Any:
        if verb == "create":
            return await oracle_logs.store_create(req, store)
        if verb == "list":
            return await oracle_logs.store_list(req, store)
        ocid = next(iter(req.args.values()))
        if verb == "get":
            return await oracle_logs.store_get(req, store, ocid)
        if verb == "update":
            return await oracle_logs.store_update(req, store, ocid)
        if verb == "delete":
            return await oracle_logs.store_delete(req, store, ocid)
        return await oracle_logs.store_move(req, store, ocid)

    return handle


async def _not_built(req: Req) -> Any:
    raise Problem("missing", "The work request does not exist.")


async def _work_requests(req: Req) -> Any:
    return await oracle_logs.list_work_requests(req)


SAVED, AGENT = oracle_logs.SAVED_STORE, oracle_logs.AGENT_STORE

ROUTES: tuple[Route, ...] = (
    # Logging ingestion and search
    _route("POST", f"{INGEST}/logs/{{logId}}/actions/push", oracle_ingest.put_logs),
    _route("POST", f"{SEARCH}/search", oracle_search.search_logs),
    # Logging management: log groups and logs
    _route("POST", f"{MANAGE}/logGroups", oracle_logs.create_group),
    _route("GET", f"{MANAGE}/logGroups", oracle_logs.list_groups),
    _route("GET", f"{MANAGE}/logGroups/{{logGroupId}}", oracle_logs.get_group),
    _route("PUT", f"{MANAGE}/logGroups/{{logGroupId}}", oracle_logs.update_group),
    _route("DELETE", f"{MANAGE}/logGroups/{{logGroupId}}", oracle_logs.delete_group),
    _route(
        "POST",
        f"{MANAGE}/logGroups/{{logGroupId}}/actions/changeCompartment",
        oracle_logs.change_group_compartment,
    ),
    _route("POST", f"{MANAGE}/logGroups/{{logGroupId}}/logs", oracle_logs.create_log),
    _route("GET", f"{MANAGE}/logGroups/{{logGroupId}}/logs", oracle_logs.list_logs),
    _route("GET", f"{MANAGE}/logGroups/{{logGroupId}}/logs/{{logId}}", oracle_logs.get_log),
    _route("PUT", f"{MANAGE}/logGroups/{{logGroupId}}/logs/{{logId}}", oracle_logs.update_log),
    _route("DELETE", f"{MANAGE}/logGroups/{{logGroupId}}/logs/{{logId}}", oracle_logs.delete_log),
    _route(
        "POST",
        f"{MANAGE}/logGroups/{{logGroupId}}/logs/{{logId}}/actions/changeLogGroup",
        oracle_logs.change_log_group,
    ),
    # Logging management: saved searches and unified agent configurations
    _route("POST", f"{MANAGE}/logSavedSearches", _item(SAVED, "create")),
    _route("GET", f"{MANAGE}/logSavedSearches", _item(SAVED, "list")),
    _route("GET", f"{MANAGE}/logSavedSearches/{{logSavedSearchId}}", _item(SAVED, "get")),
    _route("PUT", f"{MANAGE}/logSavedSearches/{{logSavedSearchId}}", _item(SAVED, "update")),
    _route("DELETE", f"{MANAGE}/logSavedSearches/{{logSavedSearchId}}", _item(SAVED, "delete")),
    _route(
        "POST",
        f"{MANAGE}/logSavedSearches/{{logSavedSearchId}}/actions/changeCompartment",
        _item(SAVED, "move"),
    ),
    _route("POST", f"{MANAGE}/unifiedAgentConfigurations", _item(AGENT, "create")),
    _route("GET", f"{MANAGE}/unifiedAgentConfigurations", _item(AGENT, "list")),
    _route(
        "GET",
        f"{MANAGE}/unifiedAgentConfigurations/{{unifiedAgentConfigurationId}}",
        _item(AGENT, "get"),
    ),
    _route(
        "PUT",
        f"{MANAGE}/unifiedAgentConfigurations/{{unifiedAgentConfigurationId}}",
        _item(AGENT, "update"),
    ),
    _route(
        "DELETE",
        f"{MANAGE}/unifiedAgentConfigurations/{{unifiedAgentConfigurationId}}",
        _item(AGENT, "delete"),
    ),
    _route(
        "POST",
        f"{MANAGE}/unifiedAgentConfigurations/{{unifiedAgentConfigurationId}}/actions/changeCompartment",
        _item(AGENT, "move"),
    ),
    # Logging management: work requests (none is made) and services
    _route("GET", f"{MANAGE}/workRequests", _work_requests),
    _route("GET", f"{MANAGE}/workRequests/{{workRequestId}}", _not_built),
    _route("DELETE", f"{MANAGE}/workRequests/{{workRequestId}}", _not_built),
    _route("GET", f"{MANAGE}/workRequests/{{workRequestId}}/errors", _not_built),
    _route("GET", f"{MANAGE}/workRequests/{{workRequestId}}/logs", _not_built),
    _route("GET", f"{MANAGE}/v2/registry/services", oracle_logs.list_services),
    # Monitoring: metrics
    _route("POST", f"{MONITOR}/metrics", oracle_metrics.post_data),
    _route("POST", f"{MONITOR}/metrics/actions/listMetrics", oracle_metrics.list_metrics),
    _route("POST", f"{MONITOR}/metrics/actions/summarizeMetricsData", oracle_metrics.summarize),
    # Monitoring: alarms (status before the item, so it is not read as an OCID)
    _route("POST", f"{MONITOR}/alarms", oracle_alarms.create_alarm),
    _route("GET", f"{MONITOR}/alarms", oracle_alarms.list_alarms),
    _route("GET", f"{MONITOR}/alarms/status", oracle_alarms.status_list),
    _route("GET", f"{MONITOR}/alarms/{{alarmId}}", oracle_alarms.get_alarm),
    _route("PUT", f"{MONITOR}/alarms/{{alarmId}}", oracle_alarms.update_alarm),
    _route("DELETE", f"{MONITOR}/alarms/{{alarmId}}", oracle_alarms.delete_alarm),
    _route(
        "POST",
        f"{MONITOR}/alarms/{{alarmId}}/actions/changeCompartment",
        oracle_alarms.change_alarm_compartment,
    ),
    _route("GET", f"{MONITOR}/alarms/{{alarmId}}/history", oracle_alarms.alarm_history),
    _route(
        "POST",
        f"{MONITOR}/alarms/{{alarmId}}/actions/retrieveDimensionStates",
        oracle_alarms.retrieve_dimension_states,
    ),
    _route(
        "POST",
        f"{MONITOR}/alarms/{{alarmId}}/actions/removeSuppression",
        oracle_suppress.remove_suppression,
    ),
    _route(
        "POST",
        f"{MONITOR}/alarms/{{alarmId}}/actions/summarizeAlarmSuppressionHistory",
        oracle_suppress.summarize_history,
    ),
    # Monitoring: alarm suppressions
    _route("POST", f"{MONITOR}/alarmSuppressions", oracle_suppress.create_suppression),
    _route("GET", f"{MONITOR}/alarmSuppressions", oracle_suppress.list_suppressions),
    _route(
        "GET",
        f"{MONITOR}/alarmSuppressions/{{alarmSuppressionId}}",
        oracle_suppress.get_suppression,
    ),
    _route(
        "DELETE",
        f"{MONITOR}/alarmSuppressions/{{alarmSuppressionId}}",
        oracle_suppress.delete_suppression,
    ),
)


def _query(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for name, value in parse_qsl(text, keep_blank_values=True):
        if name in found:
            raise invalid("A query parameter is repeated.")
        found[name] = value
    return found


async def answer(call: Call) -> Any:
    """Finds the route, checks the caller, and runs the handler in this call's transaction."""
    request = call.request
    other_method = False
    for route in ROUTES:
        match = route.pattern.fullmatch(request.raw_path)
        if match is None:
            continue
        if route.method != request.method:
            other_method = True
            continue
        who = await auth.oracle_caller(call)
        req = Req(
            call, who, args_of(match.groupdict()), _query(request.query), decode_json(request.body)
        )
        return await route.handler(req)
    if other_method:
        raise Refused("MethodNotAllowed", "This method is not allowed on this address.", 405)
    raise Refused("NotFound", "There is no such operation.", 404)
