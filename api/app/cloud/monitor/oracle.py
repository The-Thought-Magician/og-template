"""Oracle's monitor calls: Logging ingestion, log search, logging management, and Monitoring.

The request decides the part by its path prefix: 20200831 is the ingestion of logs, 20190909 is
search, 20200531 is the management of logs, and 20180401 is Monitoring (its metrics, alarms and
suppressions). The calls are signed by the HTTP signature (auth.oracle_caller), and each handler is
in its own module. The routes are in oracle_routes.py.

Oracle's JSON errors are {"code", "message"} with the request id in opc-request-id. The status of
each error is the one Oracle's SDK reads; the facts file gives no list of them, so these are this
server's (see docs/cloud/monitor-oracle.md).
"""

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request
from app.cloud.monitor import oracle_alarms, oracle_routes
from app.cloud.monitor.alarms import Judgement
from app.cloud.monitor.common import KINDS, Reply, Rule
from app.models import CloudAlarm

NAME = "oracle"
PREFIXES = ("/20200831/", "/20190909/", "/20200531/", "/20180401/")
CONTENT_TYPE = "application/json"
NAMES: dict[str, tuple[str, int]] = {kind: ("InvalidParameter", 400) for kind in KINDS}
NAMES["missing"] = ("NotAuthorizedOrNotFound", 404)
NAMES["exists"] = ("IncorrectState", 409)
NAMES["denied"] = ("NotAuthorizedOrNotFound", 404)
NAMES["too_much"] = ("TooManyRequests", 429)
# Oracle's own names: a body or an entry over its size is PayloadTooLarge (413), and a count over a
# limit is LimitExceeded (400). Both are listed on Oracle's common error page.
NAMES["too_large"] = ("PayloadTooLarge", 413)
NAMES["limit"] = ("LimitExceeded", 400)
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value has a character that cannot be stored.", 400)
# Not confirmed: Oracle's metric retention is not in the facts file. Points are kept for 14 days,
# which is the period the docs of Monitoring name for metric data.
RETENTION: tuple[Rule, ...] = (Rule(NAME, 86400, timedelta(days=14)),)
publish = oracle_alarms.publish


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return raw_path.startswith(PREFIXES)


async def answer(call: Call) -> dict[str, Any] | Reply:
    return await oracle_routes.answer(call)


def respond(body: bytes, status: int, extra: dict[str, str], request: Request) -> Response:
    headers = {"opc-request-id": request.request_id, **extra}
    return Response(body, status_code=status, headers=headers, media_type=CONTENT_TYPE)


def render(refused: Refused, request: Request) -> Response:
    body = json.dumps({"code": refused.code, "message": refused.message})
    return Response(
        body,
        status_code=refused.status,
        headers={"opc-request-id": request.request_id},
        media_type=CONTENT_TYPE,
    )


async def evaluate(session: AsyncSession, alarm: CloudAlarm, now: datetime) -> Judgement:
    return await oracle_alarms.evaluate(session, alarm, now)
