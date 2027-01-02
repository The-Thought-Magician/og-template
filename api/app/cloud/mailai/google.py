"""Google's Vertex AI text calls of our cloud: Gemini's generateContent and streamGenerateContent.

The app's own AI provider answers (see google_ai), so the official client works against this
server by changing only its address and its key. Every other Vertex AI call is refused in
Google's own error shape: the ones that are not built with UNIMPLEMENTED and a sentence, the
rest as NOT_FOUND. The service is off until CLOUD_MAILAI_GOOGLE_ENABLED is set.
"""

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response, StreamingResponse

from app.cloud import auth, google_hosts
from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.mailai import google_ai as calls
from app.cloud.mailai import google_path as paths
from app.cloud.mailai import google_values as values
from app.cloud.mailai.model_name import NO_MODEL
from app.cloud.mailai.settings_google import GoogleAiSettings
from app.config import Settings
from app.platforms.ai_text import Writer

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
SERVED = ("generateContent", "streamGenerateContent")
# Calls of Vertex AI that exist but are not built here. Each is refused with a sentence.
NOT_BUILT = {
    "countTokens": "Counting tokens is not built on this server.",
    "computeTokens": "Computing tokens is not built on this server.",
    "embedContent": "Embeddings are not built on this server: only text generation is.",
    "batchEmbedContents": "Embeddings are not built on this server: only text generation is.",
    "predict": "Vertex AI's predict is not built on this server: use generateContent.",
    "predictLongRunning": "Long-running predictions are not built on this server.",
    "serverStreamingPredict": "Server streaming predictions are not built on this server.",
    "rawPredict": "Raw predictions are not built on this server: use generateContent.",
    "streamRawPredict": "Raw streaming predictions are not built on this server.",
    "fetchPublisherModelConfig": "Publisher model configs are not built on this server.",
    "setPublisherModelConfig": "Publisher model configs are not built on this server.",
    "export": "Export is not built on this server.",
    "getIamPolicy": "Access policies are not built: this server has no IAM.",
}
OFF = "Google AI text calls are off on this server. Set CLOUD_MAILAI_GOOGLE_ENABLED=true."
NOT_SET = "AI text is not set up on this server. Set AI_TEXT_PROVIDER."
PUBLISHER = "Only Google's own models are served here: use publishers/google."
INTERNAL = Refused("INTERNAL", "The server failed. Try again.", 500)
STORE = Refused("INVALID_ARGUMENT", "A value holds a character that cannot be stored.", 400)


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return paths.matches(raw_path) and google_hosts.only(headers, "aiplatform")


def render(refused: Refused, request_id: str) -> Response:
    """Google's error object: the HTTP status, the message, and the gRPC status name."""
    error = {"code": refused.status, "message": refused.message, "status": refused.code}
    return Response(json.dumps({"error": error}), refused.status, media_type="application/json")


def _check(call: Call, route: paths.Route, options: GoogleAiSettings) -> None:
    """The refusals that need no sign-in: the names, the method and the switch."""
    if route.publisher != "google":
        raise Refused("NOT_FOUND", PUBLISHER, 404)
    if route.method in NOT_BUILT:
        raise Refused("UNIMPLEMENTED", NOT_BUILT[route.method], 501)
    if route.method not in SERVED:
        raise paths.not_known()
    if not options.cloud_mailai_google_enabled:
        raise Refused("FAILED_PRECONDITION", OFF, 400)


async def answer(
    call: Call, writer: Writer | None, options: GoogleAiSettings
) -> Response | StreamingResponse:
    route = paths.read(call.request)
    _check(call, route, options)
    if writer is None:
        raise Refused("FAILED_PRECONDITION", NOT_SET, 400)
    caller = await auth.google_caller(call, "aiplatform")
    if route.location != call.settings.cloud_region:
        raise Refused(
            "NOT_FOUND",
            f"Location [{route.location}] is not this server's location.",
            404,
        )
    if not caller.may_use_model(route.model):
        raise Refused("PERMISSION_DENIED", "This key may not use that model name.", 403)
    cap = options.cloud_mailai_google_max_output_tokens
    prompt = values.prompt_of(values.parse(call.request.body), cap)
    model = calls.model_of(call.settings.ai_text_provider or "")
    if not model:
        raise Refused("FAILED_PRECONDITION", NO_MODEL, 400)
    if route.method == "generateContent":
        if route.alt not in (None, "json"):
            raise values.invalid("Only the JSON form is built for generateContent.")
        reply = await calls.answer_text(call, caller, writer, prompt)
        body = values.frame(
            reply.text, reply.stop, reply.tokens, model, call.request.request_id, call.now
        )
        return Response(json.dumps(body), 200, media_type="application/json")
    if route.alt != "sse":
        raise values.invalid("Streaming is built only with alt=sse, as the official client asks.")
    items, first, give = await calls.open_stream(call, caller, writer, prompt)
    events = calls.frames(items, first, model, call.request.request_id, call.now, give)
    return StreamingResponse(
        events, media_type="text/event-stream", headers={"cache-control": "no-cache"}
    )


async def serve(
    http: HttpRequest,
    request_id: str,
    sessions: Sessions,
    settings: Settings,
    writer: Writer | None,
    options: GoogleAiSettings,
) -> Response:
    """Answers one Vertex AI call. One transaction per call: committed when the answer starts,
    undone when the call is refused. The app's request count is committed by the app's own take."""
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
            return await answer(call, writer, options)
    except Refused as refused:
        return render(refused, request_id)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return render(STORE, request_id)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("AI call failed: %s", type(error).__name__)
        return render(INTERNAL, request_id)
