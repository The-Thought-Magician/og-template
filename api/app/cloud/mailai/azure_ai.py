"""Azure OpenAI chat and responses calls, answered by the app's own AI provider.

A request is taken from the daily limits of the app user that the key belongs to, before the
provider is called, and it is given back when the provider does not answer. The model named in
the answer is the one the provider is set to: the deployment name the client sent is checked
against the key's prefix, but it is never put in the answer as if it had answered.
"""

from collections.abc import AsyncIterator

from fastapi import HTTPException
from starlette.responses import JSONResponse, Response, StreamingResponse

from app import ai
from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.mailai import azure_ai_chat as chat
from app.cloud.mailai import azure_ai_responses as responses
from app.cloud.mailai import azure_common as common
from app.cloud.mailai import azure_values as values
from app.cloud.mailai import give_back
from app.cloud.mailai.give_back import Give, giver
from app.cloud.mailai.model_name import NO_MODEL, model_of
from app.cloud.mailai.settings_azure import AzureMailaiSettings
from app.models import User
from app.platforms import PlatformError
from app.platforms.ai_text import Prompt, Reply, Writer

# A token from Microsoft's login for Azure OpenAI has this audience (from its scope).
AUDIENCE = "https://cognitiveservices.azure.com"
NOT_SET = "AI text is not set up on this server. Set AI_TEXT_PROVIDER."
OFF = "Azure OpenAI calls are off on this server. Set CLOUD_MAILAI_AZURE_AI_ENABLED=true."
NO_USER = "This key has no app user whose AI limit pays for its requests. Set one with --ai-user."
GONE = "The app user of this key is gone."
NOT_YOURS = "This key may not use that deployment name. Make the key with --ai PREFIX."
UNAVAILABLE = values.UNAVAILABLE
MODEL_IN_BODY = "The model in the body must be the deployment name, or be left out."


def _refused(error: HTTPException) -> Refused:
    """The app's own refusals, in Azure's shape. The app's sentences are plain and safe to show."""
    message = str(error.detail)
    if error.status_code == 403:
        return Refused("PermissionDenied", message, 403)
    if error.status_code == 429:
        return Refused("TooManyRequests", message, 429)
    if error.status_code == 404:
        return Refused("ServiceUnavailable", NOT_SET, 503)
    return Refused("ServiceUnavailable", UNAVAILABLE, 503)


async def caller(call: Call) -> Caller:
    """The key's caller: an api-key of an AI key, or a bearer token for Azure OpenAI's audience."""
    headers = call.request.headers
    given = headers.get("api-key")
    token = auth.bearer(headers)
    if given is None and token is not None and call.request.raw_path.startswith("/openai/v1/"):
        # The plain OpenAI client sends the api-key as a bearer. A token of ours has dots, and an
        # api-key is base64, which has none.
        given = token if "." not in token else None
    if given is not None:
        key = await common.api_key_key(call, given)
        return Caller(
            key_id=key.id,
            queue_prefix=None,
            group_prefix=None,
            cloud=common.KIND_AI,
            ai_prefix=key.ai_prefix,
            ai_user_id=key.ai_user_id,
        )
    if token is not None:
        return await auth.azure_caller(call, AUDIENCE)
    raise Refused("Unauthorized", "Send an api-key header or a bearer token for Azure OpenAI.", 401)


def switched_on(options: AzureMailaiSettings) -> None:
    if not options.cloud_mailai_azure_ai_enabled:
        raise Refused("PermissionDenied", OFF, 403)


def check_name(caller_: Caller, name: str) -> None:
    if not caller_.may_use_model(name):
        raise Refused("PermissionDenied", NOT_YOURS, 403)


async def _user(call: Call, caller_: Caller) -> User:
    if caller_.ai_user_id is None:
        raise Refused("PermissionDenied", NO_USER, 403)
    user = await call.session.get(User, caller_.ai_user_id)
    if user is None:
        raise Refused("PermissionDenied", GONE, 403)
    return user


async def _take(call: Call, caller_: Caller, writer: Writer | None) -> ai.Ai:
    """One request from the day's limits of the key's app user. This cloud's calls have no team."""
    user = await _user(call, caller_)
    try:
        return await ai.take(call.session, call.settings, writer, user, None)
    except HTTPException as error:
        raise _refused(error) from None


async def answer_text(call: Call, caller_: Caller, writer: Writer | None, prompt: Prompt) -> Reply:
    """One answer, or a refusal. The request is given back when the provider does not answer."""
    taken = await _take(call, caller_, writer)
    try:
        return await give_back.taken_answer(call, taken, prompt)
    except PlatformError:
        raise Refused("ServiceUnavailable", UNAVAILABLE, 503) from None


async def open_stream(
    call: Call, caller_: Caller, writer: Writer | None, prompt: Prompt
) -> tuple[AsyncIterator[str | Reply], str | Reply, Give]:
    """Starts the answer in pieces. The first piece is read before the answer starts, so that a
    provider that fails at once is refused with a status, and the request is given back. The
    returned `give` gives the request back when the stream fails later."""
    taken = await _take(call, caller_, writer)
    give = giver(call, taken)
    items = aiter(taken.writer.stream(prompt))
    try:
        first = await anext(items)
    except (PlatformError, StopAsyncIteration):
        await give()
        raise Refused("ServiceUnavailable", UNAVAILABLE, 503) from None
    return items, first, give


def provider_model(call: Call) -> str:
    """The model name of the app's provider. It is read after the request is taken, so that a
    provider which is not set is refused with its sentence, not with a lookup error. A provider
    with no model name set is refused too: no name is made up for the answer."""
    name = model_of(call.settings.ai_text_provider or "")
    if not name:
        raise Refused("ServiceUnavailable", NO_MODEL, 503)
    return name


def _instructions(body: dict[str, object]) -> str | None:
    value = body.get("instructions")
    return value if isinstance(value, str) else None


async def chat_call(
    call: Call,
    caller_: Caller,
    writer: Writer | None,
    options: AzureMailaiSettings,
    body: dict[str, object],
    name: str,
) -> Response:
    """Chat completions. `name` is the deployment name, or the body's model on the v1 route."""
    switched_on(options)
    check_name(caller_, name)
    model = provider_model(call)
    cap = options.cloud_mailai_azure_max_output_tokens
    prompt = values.chat_prompt(body, cap)
    include_usage = values.stream_usage(body)
    if values.wants_stream(body):
        items, first, give = await open_stream(call, caller_, writer, prompt)
        events = chat.frames(items, first, model, call.now, include_usage, give)
        return StreamingResponse(
            events, media_type="text/event-stream", headers={"cache-control": "no-cache"}
        )
    reply = await answer_text(call, caller_, writer, prompt)
    return JSONResponse(chat.answer_body(reply, model, call.now))


async def responses_call(
    call: Call,
    caller_: Caller,
    writer: Writer | None,
    options: AzureMailaiSettings,
    body: dict[str, object],
) -> Response:
    """Responses. The name in the body is the deployment, and it is checked like the chat name."""
    switched_on(options)
    name = values.model_name(body)
    check_name(caller_, name)
    model = provider_model(call)
    cap = options.cloud_mailai_azure_max_output_tokens
    prompt = values.responses_prompt(body, cap)
    instructions = _instructions(body)
    if values.wants_stream(body):
        items, first, give = await open_stream(call, caller_, writer, prompt)
        events = responses.frames(items, first, model, instructions, call.now, give)
        return StreamingResponse(
            events, media_type="text/event-stream", headers={"cache-control": "no-cache"}
        )
    reply = await answer_text(call, caller_, writer, prompt)
    body_out = responses.answer_body(reply, model, instructions, call.now)
    return JSONResponse(body_out)


def deployment_body(body: dict[str, object], deployment: str) -> None:
    """On the deployment route the name is in the path; the body may repeat it or leave it out."""
    if "model" in body and body["model"] != deployment:
        raise Refused(values.INVALID, MODEL_IN_BODY, 400)
