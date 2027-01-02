"""Azure's mail and AI calls of our cloud: Communication Services Email, and Azure OpenAI chat
and responses. Each answer has the shape of its own service, so the official clients work here
when only their address and their keys change.

Mail goes through the app's own mail sender (EMAIL_PROVIDER). AI text goes through the app's own
AI provider (AI_TEXT_PROVIDER) and is counted in its daily limits. Both are off until their
switches are set, and every call this server does not build is refused with a plain sentence in
Azure's error shape. The server sends the calls of this file before the bearer and key-vault
calls, because their paths are exact.
"""

import json
import logging
from datetime import UTC, datetime
from urllib.parse import parse_qsl

from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import JSONResponse, Response, StreamingResponse

from app.cloud import auth
from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.mailai import azure_ai, azure_mail
from app.cloud.mailai import azure_path as paths
from app.cloud.mailai import azure_values as values
from app.cloud.mailai.amazon_common import json_body
from app.cloud.mailai.settings_azure import AzureMailaiSettings
from app.config import Settings
from app.platforms.ai_text import Writer
from app.platforms.email import Sender

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
MAIL_VERSIONS = ("2025-09-01", "2023-03-31")
DEPLOYMENT_VERSION = "2024-10-21"
V1_VERSION = "v1"
EXPECTED_METHOD = {"send": "POST", "operation": "GET", "chat": "POST", "chat_v1": "POST"}
EXPECTED_METHOD |= {"responses": "POST"}
NOT_KNOWN = "The address names no call of this server."
NOT_BUILT = "This call is not built on this server: only chat and responses are."
STORED = "Stored responses are not kept on this server: send store as false."
METHOD = "This method is not served for this address."
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("BadRequest", "A value holds a character that cannot be stored.", 400)


def matches(raw_path: str) -> bool:
    return paths.matches(raw_path)


def render(refused: Refused, request_id: str, mail: bool) -> Response:
    """Azure's error object. Mail calls also carry the error code in a header, as Azure does."""
    headers = {"x-ms-request-id": request_id}
    if mail:
        headers["x-ms-error-code"] = refused.code
    body = {"error": {"code": refused.code, "message": refused.message}}
    return Response(
        json.dumps(body), refused.status, headers=headers, media_type="application/json"
    )


def _version(route: paths.Route) -> None:
    """The api-version each call is built for. Anything else is refused, never taken."""
    version = route.api_version
    if route.kind in ("send", "operation"):
        if version not in MAIL_VERSIONS:
            raise Refused("BadRequest", "api-version must be 2025-09-01 or 2023-03-31.", 400)
    elif route.kind == "chat" and version != DEPLOYMENT_VERSION:
        raise Refused("BadRequest", "Deployments are built for api-version 2024-10-21 only.", 400)
    elif route.kind in ("chat_v1", "responses") and version not in (None, V1_VERSION):
        # The v1 route needs no api-version, and the plain OpenAI client sends none.
        raise Refused("BadRequest", "The v1 calls are built for api-version v1 only.", 400)


def _check(route: paths.Route) -> None:
    """The refusals that need no sign-in: the address, the method, and the version."""
    if route.kind == "unknown":
        raise Refused("NotFound", NOT_KNOWN, 404)
    if route.kind == "stored":
        raise Refused("NotImplemented", STORED, 501)
    if route.kind == "not_built":
        raise Refused("NotImplemented", NOT_BUILT, 501)
    if route.method != EXPECTED_METHOD[route.kind]:
        raise Refused("MethodNotAllowed", METHOD, 405)
    _version(route)


def _echo_headers(call: Call) -> dict[str, str]:
    """The client's request id, sent back when the client asked for it (as Azure does)."""
    headers = call.request.headers
    wanted = headers.get("x-ms-return-client-request-id") == "true"
    if wanted and "x-ms-client-request-id" in headers:
        return {"x-ms-client-request-id": headers["x-ms-client-request-id"]}
    return {}


async def _mail(
    call: Call,
    route: paths.Route,
    mailer: Sender | None,
    options: AzureMailaiSettings,
) -> Response:
    caller = await azure_mail.caller(call)
    if route.kind == "operation":
        row = await azure_mail.operation(call, caller, str(route.operation_id))
        return JSONResponse(
            azure_mail.result_body(row),
            headers={"x-ms-request-id": call.request.request_id} | _echo_headers(call),
        )
    operation_id = azure_mail.operation_id_of(call.request.headers.get("operation-id"))
    body = json_body(call, azure_mail.BAD)
    row = await azure_mail.create(call, caller, mailer, options, body, operation_id)
    location = f"{auth.public_url(call.settings)}/emails/operations/{row.id}"
    headers = {
        "Operation-Location": f"{location}?api-version={route.api_version}",
        "x-ms-request-id": call.request.request_id,
    }
    return Response(status_code=202, headers=headers | _echo_headers(call))


async def _ai(
    call: Call,
    route: paths.Route,
    writer: Writer | None,
    options: AzureMailaiSettings,
) -> Response | StreamingResponse:
    caller = await azure_ai.caller(call)
    body = json_body(call, values.INVALID)
    if route.kind == "chat":
        azure_ai.deployment_body(body, str(route.deployment))
        return await azure_ai.chat_call(call, caller, writer, options, body, str(route.deployment))
    if route.kind == "chat_v1":
        name = values.model_name(body)
        return await azure_ai.chat_call(call, caller, writer, options, body, name)
    return await azure_ai.responses_call(call, caller, writer, options, body)


async def answer(
    call: Call,
    route: paths.Route,
    mailer: Sender | None,
    writer: Writer | None,
    options: AzureMailaiSettings,
) -> Response:
    _check(route)
    if route.kind in ("send", "operation"):
        return await _mail(call, route, mailer, options)
    return await _ai(call, route, writer, options)


async def serve(
    http: HttpRequest,
    request_id: str,
    sessions: Sessions,
    settings: Settings,
    mailer: Sender | None,
    writer: Writer | None,
    options: AzureMailaiSettings,
) -> Response:
    """Answers one Azure mail or AI call. One transaction per call: committed when the answer is
    sent, undone when the call is refused. The app's AI count is committed by the app's own take."""
    raw_path = http.scope["raw_path"].decode("latin-1")
    query = http.scope["query_string"].decode("latin-1")
    mail = paths.is_mail(raw_path)
    try:
        request = Request(
            method=http.method,
            raw_path=raw_path,
            query=query,
            headers=headers_of(http),
            body=await body_of(http),
            request_id=request_id,
        )
        route = paths.read(raw_path, http.method, dict(parse_qsl(query, keep_blank_values=True)))
        async with sessions.begin() as session:
            call = Call(request, session, settings, datetime.now(UTC), sessions)
            return await answer(call, route, mailer, writer, options)
    except Refused as refused:
        return render(refused, request_id, mail)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return render(STORE, request_id, mail)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("Azure mail or AI call failed: %s", type(error).__name__)
        return render(INTERNAL, request_id, mail)
