"""Oracle's calls of this part: SubmitEmail of the Email Data Plane, and the Generative AI chat.

The official clients (oci.email_data_plane and oci.generative_ai_inference) work against this
server by changing only the service address and the keys. Each call is answered in Oracle's own
error shape, and every call this server cannot make is refused with a plain sentence. Mail and AI
are each off until their switch in settings_oracle.py is set.
"""

import logging
from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.mailai import amazon_common as common
from app.cloud.mailai import oracle_ai as chat
from app.cloud.mailai import oracle_mail as mail
from app.cloud.mailai import oracle_path as paths
from app.cloud.mailai import oracle_values as values
from app.cloud.mailai.settings_oracle import OracleMailaiSettings
from app.config import Settings
from app.platforms.ai_text import Writer
from app.platforms.email import Sender

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
NOT_POST = "Only POST is built for this call."
OFF_AI = "AI calls are off on this server. Set CLOUD_MAILAI_ORACLE_AI_ENABLED=true."
INTERNAL = Refused("InternalError", "The server failed. Try again.", 500)
STORE = Refused(values.INVALID, "A value holds a character that cannot be stored.", 400)


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the address is one of this part's. Asked before the other clouds' calls."""
    return paths.matches(raw_path)


def render(refused: Refused, request_id: str) -> Response:
    return values.error(refused, request_id)


def _check(service: str, method: str, options: OracleMailaiSettings) -> None:
    """The refusals that need no sign-in: the method and the switch of the service."""
    if method != "POST":
        raise Refused("MethodNotAllowed", NOT_POST, 405)
    if service == "mail" and not options.cloud_mailai_oracle_send_enabled:
        raise Refused("ServiceUnavailable", mail.OFF, 503)
    if service == "ai" and not options.cloud_mailai_oracle_ai_enabled:
        raise Refused("ServiceUnavailable", OFF_AI, 503)


async def answer(
    call: Call,
    mailer: Sender | None,
    writer: Writer | None,
    options: OracleMailaiSettings,
) -> Response:
    service = paths.read(call.request.raw_path)
    _check(service, call.request.method, options)
    caller = await auth.oracle_caller(call)
    body = common.json_body(call, values.INVALID)
    if service == "mail":
        sent = await mail.send(call, caller, mailer, options, body)
    else:
        sent = await chat.answer(
            call, caller, writer, options.cloud_mailai_oracle_max_output_tokens, body
        )
    return values.answer(sent, call.request.request_id)


async def serve(
    http: HttpRequest,
    request_id: str,
    sessions: Sessions,
    settings: Settings,
    mailer: Sender | None,
    writer: Writer | None,
    options: OracleMailaiSettings,
) -> Response:
    """Answers one Oracle call. One transaction per call: committed when the answer starts,
    undone when the call is refused. The app's own AI count is committed by the app's take."""
    raw_path = http.scope["raw_path"].decode("latin-1")
    query = http.scope["query_string"].decode("latin-1")
    try:
        request = Request(
            method=http.method,
            raw_path=raw_path,
            query=query,
            headers=headers_of(http),
            body=await body_of(http),
            request_id=request_id,
        )
        async with sessions.begin() as session:
            call = Call(request, session, settings, datetime.now(UTC), sessions)
            return await answer(call, mailer, writer, options)
    except Refused as refused:
        return render(refused, request_id)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return render(STORE, request_id)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("Oracle mail or AI call failed: %s", type(error).__name__)
        return render(INTERNAL, request_id)
