"""Amazon mail and AI calls: SES v2 and v1 for email, and Bedrock Runtime for AI text.

The service is told apart by the path and the signing scope, so no body is read to choose it:
SES v2 is `/v2/email/...` signed for `ses`; SES v1 is a form posted to `/` signed for `ses`;
Bedrock is `/model/...` signed for `bedrock`. The operations are in amazon_ses.py (v2),
amazon_ses_v1.py (v1) and amazon_bedrock.py, with the shared checks in amazon_common.py,
amazon_mail.py and amazon_ai.py. Nothing is sent or answered unless its switch is on.
"""

import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from xml.sax.saxutils import escape

from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.mailai import amazon_bedrock, amazon_common, amazon_ses, amazon_ses_v1
from app.config import Settings
from app.platforms.ai_text import Writer
from app.platforms.email import Sender

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
SES_SCOPE = re.compile(r"Credential=[^/,]+/[^/,]+/[^/,]+/ses/aws4_request")
BEDROCK_SCOPE = re.compile(r"Credential=[^/,]+/[^/,]+/[^/,]+/bedrock/aws4_request")
SES_NS = "http://ses.amazonaws.com/doc/2010-12-01/"
INTERNAL = Refused("InternalFailure", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.", 400)


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the call is one of these services. A call with no signature is claimed too, so
    that it is refused here in the service's own words."""
    auth_header = headers.get("authorization", "")
    if raw_path.startswith("/v2/email/"):
        return SES_SCOPE.search(auth_header) is not None or "authorization" not in headers
    if raw_path.startswith("/model/"):
        return BEDROCK_SCOPE.search(auth_header) is not None or "authorization" not in headers
    if raw_path == "/":
        return SES_SCOPE.search(auth_header) is not None
    return False


async def answer(call: Call) -> Response:
    raw_path = call.request.raw_path
    if raw_path.startswith("/model/"):
        return await amazon_bedrock.answer(call)
    if raw_path.startswith("/v2/email/"):
        return await amazon_ses.answer(call)
    return await amazon_ses_v1.answer(call)


async def serve(
    http: HttpRequest,
    request_id: str,
    sessions: Sessions,
    settings: Settings,
    writer: Writer | None = None,
    mailer: Sender | None = None,
) -> Response:
    """Answers one call. Refusals and failures are rendered in the service's own shape."""
    raw_path = http.scope["raw_path"].decode("latin-1")
    query = http.scope["query_string"].decode("latin-1")
    xml = raw_path == "/"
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
            call = Call(
                request,
                session,
                settings,
                datetime.now(UTC),
                sessions,
                None,
                writer=writer,
                mailer=mailer,
            )
            return await answer(call)
    except Refused as refused:
        return render(refused, request_id, xml=xml)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return render(STORE, request_id, xml=xml)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("mail or AI call failed: %s", type(error).__name__)
        return render(INTERNAL, request_id, xml=xml)


def render(refused: Refused, request_id: str, *, xml: bool = False) -> Response:
    """SES v1 answers in XML; SES v2 and Bedrock answer in JSON, as their SDKs read them."""
    if not xml:
        return amazon_common.json_error(refused.code, refused.message, refused.status, request_id)
    fault = "Receiver" if refused.status >= 500 else "Sender"
    body = (
        f'<ErrorResponse xmlns="{SES_NS}">'
        f"<Error><Type>{fault}</Type><Code>{escape(refused.code)}</Code>"
        f"<Message>{escape(refused.message)}</Message></Error>"
        f"<RequestId>{escape(request_id)}</RequestId></ErrorResponse>"
    )
    return Response(body, refused.status, media_type="text/xml")
