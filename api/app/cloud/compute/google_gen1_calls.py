"""The 1st gen calls that wait for their run: a function's `:call`, and the HTTP address of an HTTP
function (its webhook).

A call makes its run in its transaction, then ends that transaction before it waits, as a long poll
does, so
that the runner can read the run. `finish` waits for the run and reads its answer in a new
transaction. The
server calls it after the first transaction is committed (see `serve` in `compute/__init__.py`).
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call
from app.cloud.compute import google_functions_v1 as gen1
from app.cloud.compute import google_functions_values as x
from app.cloud.compute import google_gen1_handoff as handoff
from app.cloud.compute import google_gen1_runs as runs
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.topics import google_values as v

# The HTTP address of a function on this server: project, location and name.
WEBHOOK = re.compile(r"/google/functions/gen1/([^/]+)/([^/]+)/([^/]+)$")
# The headers a webhook's function is given. The rest are left out, so a client's secrets are not
# passed on.
KEPT_HEADERS = ("content-type", "user-agent", "accept")
CALL_FIELDS = ("data",)
FIELDS_OFF = "A call body has data only: the other fields of a call are not built."
NOT_ACTIVE = "The function is not active: wait for its deploy to end, or deploy it again."
NO_HTTP = "This function has no HTTP trigger: call it, or send its events to a topic."
NOT_IN_TIME = "The run did not end within the time this server waits for a call."
FAILED = "The function did not succeed."
FAULT = "The run did not end, because of a fault on this server."


@dataclass(frozen=True)
class Pending:
    """A run made in a call's transaction, whose answer is read after that transaction ends."""

    run_id: str
    seconds: float
    webhook: bool


def _seconds() -> float:
    return float(GoogleFunctionsSettings().google_functions_call_seconds)


def _active(row: Any) -> None:
    if row.state != "ACTIVE":
        raise v.precondition(NOT_ACTIVE)


async def call_function(
    call: Call, prefix: str | None, project: str, location: str, function_id: str, body: Any
) -> Pending:
    """`:call`: the function runs with the data of the body, and the answer is its output or its
    error."""
    runs.check_on()
    x.check_location(call, project, location)
    row = await gen1._found(call.session, project, location, function_id, prefix)
    _active(row)
    if not isinstance(body, dict) or set(body) - set(CALL_FIELDS):
        raise v.later(FIELDS_OFF)
    data = body.get("data", "")
    if not isinstance(data, str):
        raise v.bad("data is text.")
    run = await runs.start_run(call.session, project, location, function_id, "call", data, call.now)
    return Pending(run.run_id, _seconds(), webhook=False)


async def webhook(call: Call, project: str, location: str, function_id: str) -> Pending:
    """The HTTP address of an HTTP function. The request goes to the box as JSON, and the box's
    output is the answer.

    A function with securityLevel SECURE_ALWAYS takes only a request with a valid access token. This
    server does
    not check which roles the token has, so that is the one check made (not confirmed against
    Google).
    """
    runs.check_on()
    x.check_location(call, project, location)
    row = await gen1._row(call.session, project, location, function_id)
    if row is None:
        raise v.missing(f"Function not found: {x.function_name(project, location, function_id)}.")
    trigger = row.body.get("httpsTrigger")
    if not isinstance(trigger, dict):
        raise v.missing(NO_HTTP)
    if trigger.get("securityLevel") == "SECURE_ALWAYS":
        await auth.google_caller(call, "cloudfunctions")
    _active(row)
    headers = {
        name: call.request.headers[name] for name in KEPT_HEADERS if name in call.request.headers
    }
    data = json.dumps(
        {
            "method": call.request.method,
            "path": call.request.raw_path,
            "query": call.request.query,
            "headers": headers,
            "body": base64.b64encode(call.request.body).decode(),
        }
    )
    run = await runs.start_run(
        call.session, project, location, function_id, "webhook", data, call.now
    )
    return Pending(run.run_id, _seconds(), webhook=True)


async def finish(
    pending: Pending, sessions: async_sessionmaker[AsyncSession], request_id: str
) -> Response:
    """Waits for the run, then answers in the shape of the call. No transaction is open while it
    waits."""
    runner = handoff.current_runner()
    if runner is not None:
        await runner.wait(pending.run_id, pending.seconds)
    async with sessions.begin() as session:
        row = await runs.run_row(session, pending.run_id)
        status, result, message = (
            ("INTERNAL_ERROR", "", FAULT) if row is None else (row.status, row.result, row.message)
        )
    if status not in runs.TERMINAL:
        status, result, message = "TIMEOUT", "", NOT_IN_TIME
    if pending.webhook:
        return _http_answer(status, result, message)
    return _call_answer(pending.run_id, status, result, message)


def _call_answer(run_id: str, status: str, result: str, message: str) -> Response:
    if status == "SUCCESS":
        body: dict[str, Any] = {"executionId": run_id, "result": result}
    else:
        body = {"executionId": run_id, "error": message or FAILED}
    return Response(json.dumps(body), 200, media_type="application/json")


def _http_answer(status: str, result: str, message: str) -> Response:
    """The box's output is the body of the answer. A run that did not succeed is a server error,
    with its sentence."""
    if status == "SUCCESS":
        return Response(result, 200, media_type="text/plain; charset=utf-8")
    code = 504 if status == "TIMEOUT" else 500
    return Response(message or FAILED, code, media_type="text/plain; charset=utf-8")
