"""Amazon's monitor calls: CloudWatch Logs (JSON 1.1) and CloudWatch metrics and alarms (JSON 1.0).

Both take one POST to `/` with an `X-Amz-Target` header that names the operation, and a JSON body.
The target decides the service: `Logs_20140328.` is CloudWatch Logs, and
`GraniteServiceVersion20100801.` is CloudWatch. The handlers are in amazon_logs.py (groups, streams,
events), amazon_settings.py (retention, tags), amazon_filters.py (metric filters),
amazon_queries.py,
amazon_metrics.py, amazon_alarms.py (with the composite rule in amazon_rules.py), amazon_live.py and
amazon_store.py (the stored settings). The operation tables with their members are in amazon_ops.py,
the shared base in amazon_base.py, and the group names in amazon_groups.py. The filter patterns are
in amazon_filter.py, and the Logs Insights subset in amazon_insights.py.
"""

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused, Request
from app.cloud.monitor import (
    amazon_alarms,
    amazon_live,
    amazon_logs,
    amazon_metrics,
    amazon_ops,
    amazon_queries,
    amazon_store,
)
from app.cloud.monitor.alarms import Judgement
from app.cloud.monitor.amazon_base import Ctx, Handler
from app.cloud.monitor.common import KINDS, Problem, Reply, Rule, Stream
from app.models import CloudAlarm

NAME = "amazon"
LOGS_TARGET = amazon_ops.LOGS_TARGET
METRICS_TARGET = amazon_ops.METRICS_TARGET
LOGS_TYPE = "application/x-amz-json-1.1"
METRICS_TYPE = "application/x-amz-json-1.0"
NAMES_LOGS: dict[str, tuple[str, int]] = {
    "missing": ("ResourceNotFoundException", 400),
    "exists": ("ResourceAlreadyExistsException", 400),
    "invalid": ("InvalidParameterException", 400),
    "too_large": ("InvalidParameterException", 400),
    "limit": ("LimitExceededException", 400),
    "denied": ("AccessDeniedException", 400),
    "too_much": ("LimitExceededException", 400),
}
NAMES_METRICS: dict[str, tuple[str, int]] = {
    "missing": ("ResourceNotFound", 404),
    "exists": ("ResourceConflict", 409),
    "invalid": ("InvalidParameterValueException", 400),
    "too_large": ("InvalidParameterValueException", 400),
    "limit": ("LimitExceededFault", 400),
    "denied": ("AccessDeniedException", 403),
    "too_much": ("InvalidParameterValueException", 400),
}
# The short codes CloudWatch sends in the x-amzn-query-error header (query compatibility).
QUERY_CODES = {
    "InvalidParameterValueException": "InvalidParameterValue",
    "LimitExceededFault": "LimitExceeded",
    "ResourceConflict": "ResourceConflict",
    "ResourceNotFound": "ResourceNotFound",
    "AccessDeniedException": "AccessDenied",
    "MissingRequiredParameterException": "MissingParameter",
    "ValidationException": "ValidationError",
    "InternalServiceFault": "InternalServiceError",
    "InvalidNextToken": "InvalidNextToken",
}
NAMES = NAMES_METRICS
assert set(NAMES_LOGS) == set(KINDS) == set(NAMES_METRICS)
INTERNAL = Refused("InternalFailure", "The server failed. Try again.", 500)
STORE = Refused(
    "InvalidParameterValueException", "A value has a character that cannot be stored.", 400
)
# Points are kept by period: 1 and 60 seconds for 3 hours and 15 days, 5 minutes for 63 days
# (from 15 days, as 5-minute points), and hours for 455 days (from 63 days, as hours).
RETENTION: tuple[Rule, ...] = (
    Rule(NAME, 60, timedelta(hours=3)),
    Rule(NAME, 300, timedelta(days=15)),
    Rule(NAME, 3600, timedelta(days=63), coarsen_to=300, coarsen_after=timedelta(days=15)),
    Rule(NAME, 86400, timedelta(days=455), coarsen_to=3600, coarsen_after=timedelta(days=63)),
)
publish = amazon_alarms.publish

HANDLERS: dict[str, dict[str, Handler]] = {
    "logs": {
        **amazon_logs.HANDLERS,
        **amazon_store.LOGS,
        "StartQuery": amazon_queries.start_query,
        "StopQuery": amazon_queries.stop_query,
        "GetQueryResults": amazon_queries.get_results,
        "DescribeQueries": amazon_queries.describe_queries,
        "ListLogGroupsForQuery": amazon_queries.groups_for_query,
        "GetLogGroupFields": amazon_queries.group_fields,
        "ListAggregateLogGroupSummaries": amazon_queries.aggregate_summaries,
        "ListLogGroups": amazon_logs.describe_groups,
        "StartLiveTail": amazon_live.start_live_tail,
    },
    "monitoring": {
        **amazon_metrics.HANDLERS,
        **amazon_store.METRICS,
        **amazon_alarms.HANDLERS,
    },
}


def _service_of(request: Request) -> str:
    return (
        "monitoring"
        if request.headers.get("x-amz-target", "").startswith(METRICS_TARGET)
        else "logs"
    )


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    target = headers.get("x-amz-target", "")
    return target.startswith((LOGS_TARGET, METRICS_TARGET))


def _target(request: Request) -> tuple[str, str]:
    """The service and the operation. `matches` has let only these two targets to this part."""
    target = request.headers.get("x-amz-target", "")
    if target.startswith(LOGS_TARGET):
        return "logs", target[len(LOGS_TARGET) :]
    return "monitoring", target[len(METRICS_TARGET) :]


def _body(request: Request) -> dict[str, Any]:
    if not request.body:
        return {}
    try:
        value = json.loads(request.body)
    except ValueError:
        raise Problem("invalid", "The body is not valid JSON.") from None
    if not isinstance(value, dict):
        raise Problem("invalid", "The body must be a JSON object.")
    return value


def _refusal(service: str, problem: Problem) -> Refused:
    names = NAMES_LOGS if service == "logs" else NAMES_METRICS
    code, status = names[problem.kind]
    return Refused(code, problem.message, status)


async def answer(call: Call) -> dict[str, Any] | Reply | Stream:
    request = call.request
    service, name = _target(request)
    handler = HANDLERS[service].get(name)
    spec = (amazon_ops.LOGS if service == "logs" else amazon_ops.METRICS).get(name)
    if handler is None or spec is None:
        raise Refused("UnknownOperationException", "The operation is not known.", 404)
    caller = await auth.amazon_caller(call, "logs" if service == "logs" else "monitoring")
    ctx = Ctx(call, caller, service, call.settings.cloud_region)
    try:
        body = _body(request)
        amazon_ops.check(spec, body)
        return await handler(ctx, body)
    except Problem as problem:
        raise _refusal(service, problem) from None


def respond(body: bytes, status: int, extra: dict[str, str], request: Request) -> Response:
    headers = {"x-amzn-requestid": request.request_id, **extra}
    media = METRICS_TYPE if _service_of(request) == "monitoring" else LOGS_TYPE
    return Response(body, status_code=status, headers=headers, media_type=media)


def render(refused: Refused, request: Request) -> Response:
    body = json.dumps({"__type": refused.code, "message": refused.message})
    headers = {"x-amzn-requestid": request.request_id}
    service = _service_of(request)
    if service == "monitoring":
        code = QUERY_CODES.get(refused.code, refused.code)
        kind = "Receiver" if refused.status >= 500 else "Sender"
        headers["x-amzn-query-error"] = f"{code};{kind}"
    media = METRICS_TYPE if service == "monitoring" else LOGS_TYPE
    return Response(body, status_code=refused.status, headers=headers, media_type=media)


async def evaluate(session: AsyncSession, alarm: CloudAlarm, now: datetime) -> Judgement:
    return await amazon_alarms.evaluate(session, alarm, now)
