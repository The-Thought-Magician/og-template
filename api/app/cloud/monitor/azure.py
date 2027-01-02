"""Azure's monitor calls: Logs Ingestion, log queries, metrics (the batch read and the custom push),
metric alerts and action groups. Every call is a REST call, and none uses gRPC.

The routes are in azure_routes.py, the error names in azure_common.py, the sign-in in azure_auth.py,
the times in azure_time.py, the query language in azure_kql.py and azure_kql_eval.py, the query
calls
in azure_query.py, the ingestion in azure_ingest.py, the metrics in azure_metrics.py, the alerts and
the action groups in azure_alerts.py and azure_groups.py, and the alarm rules in azure_alarms.py.
"""

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request
from app.cloud.monitor import azure_alarms, azure_routes
from app.cloud.monitor.alarms import Judgement
from app.cloud.monitor.azure_auth import caller
from app.cloud.monitor.azure_common import INTERNAL, NAME, NAMES, STORE
from app.cloud.monitor.common import Reply
from app.models import CloudAlarm

__all__ = [
    "NAME",
    "NAMES",
    "INTERNAL",
    "STORE",
    "RETENTION",
    "publish",
    "matches",
    "answer",
    "respond",
    "render",
    "evaluate",
]
CONTENT_TYPE = "application/json; charset=utf-8"
# Points are not removed by this server: the facts give no retention for Azure's metrics (see the
# docs). Log rows keep the retention their group was made with.
RETENTION: tuple[Any, ...] = ()
# Azure's topics are Service Bus, which the alarm actions do not reach here, so no publisher is set.
publish = None


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the path is one of the monitor calls of Azure."""
    return azure_routes.claims(raw_path)


async def answer(call: Call) -> dict[str, Any] | Reply:
    """Finds the route, checks the token for its API, and runs the handler in the call's
    transaction."""
    request = call.request
    route, names = azure_routes.find(request.method, request.raw_path)
    query = parse_qs(request.query, keep_blank_values=True)
    key = await caller(call, route.api)
    return await route.handler(call, key, names, query)


def respond(body: bytes, status: int, extra: dict[str, str], request: Request) -> Response:
    """The success reply: the request ID in Azure's header, and the reply's own headers."""
    headers = {"x-ms-request-id": request.request_id, **extra}
    return Response(body, status_code=status, headers=headers, media_type=CONTENT_TYPE)


def render(refused: Refused, request: Request) -> Response:
    """The refusal in Azure's error shape: an object with a code and a message."""
    body = json.dumps({"error": {"code": refused.code, "message": refused.message}})
    headers = {"x-ms-request-id": request.request_id}
    return Response(body, status_code=refused.status, headers=headers, media_type=CONTENT_TYPE)


async def evaluate(session: AsyncSession, alarm: CloudAlarm, now: datetime) -> Judgement:
    """The state of one metric alert at `now`."""
    return await azure_alarms.evaluate(session, alarm, now)
