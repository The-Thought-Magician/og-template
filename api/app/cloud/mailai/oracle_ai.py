"""Chat of the OCI Generative AI service, answered by the app's own AI provider.

The answer is counted in the app's daily limits for the app user that the key belongs to, as the
Vertex AI calls are. A request the provider does not answer is given back. The model named in the
answer is the model the app's provider is set to, never the name the client asked for.

Only what the provider can take is accepted: messages with TEXT parts, and maxTokens. Any other
field of the request is refused with a sentence. Streaming is refused until its shape is confirmed.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import HTTPException

from app import ai
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.mailai import amazon_common as common
from app.cloud.mailai import give_back
from app.cloud.mailai.model_name import NO_MODEL, model_of
from app.cloud.mailai.oracle_values import INVALID, stamp
from app.models import User
from app.platforms import PlatformError
from app.platforms.ai_text import Message, Prompt, Reply, Writer

NOT_SET = "AI text is not set up on this server. Set AI_TEXT_PROVIDER."
NO_USER = "This key has no app user whose AI limit pays for its requests. Set one with --ai-user."
GONE = "The app user of this key is gone."
UNAVAILABLE = "The AI service did not answer. Try again."
FINISH = {"end": "stop", "length": "length", "other": "other"}
ALLOWED_REQUEST = ("apiFormat", "messages", "maxTokens", "isStream")
# Fields the provider cannot take. Each is refused when it is set, so that none is ignored.
NOT_CARRIED_REQUEST = {
    name: f"This server's AI provider takes messages and maxTokens only: {name} is not carried."
    for name in (
        "reasoningEffort",
        "verbosity",
        "metadata",
        "streamOptions",
        "numGenerations",
        "seed",
        "isEcho",
        "topK",
        "topP",
        "temperature",
        "frequencyPenalty",
        "presencePenalty",
        "stop",
        "logProbs",
        "maxCompletionTokens",
        "logitBias",
        "prediction",
        "responseFormat",
        "toolChoice",
        "isParallelToolCalls",
        "tools",
        "webSearchOptions",
        "serviceTier",
    )
}
NOT_CARRIED_REQUEST["isStream"] = "Streaming is not built on this server yet: send isStream false."


@dataclass(frozen=True)
class Chat:
    # The model the client named in servingMode. Checked against the key's prefix.
    model: str
    prompt: Prompt


def _object(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not value:
        raise Refused(INVALID, f"{name} is required.", 400)
    return value


def _max_tokens(value: object, cap: int) -> int:
    """The most output tokens asked for. Absent means the server's cap. A larger value is refused,
    not lowered, so that the client knows what was answered."""
    if value is None:
        return cap
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= cap:
        raise Refused(INVALID, f"maxTokens must be a whole number from 1 to {cap} here.", 400)
    return value


def _part(part: object) -> str:
    if not isinstance(part, dict) or part.get("type") != "TEXT":
        raise Refused(INVALID, "Only TEXT content is built on this server.", 400)
    common.unknown_keys(part, ("type", "text"), INVALID)
    return common.text_of(part.get("text"), "text", INVALID)


def _turn(item: object) -> tuple[str, str]:
    """One message as (role, text). The text parts of one message are joined with a new line."""
    if not isinstance(item, dict):
        raise Refused(INVALID, "Each message must be an object.", 400)
    common.unknown_keys(item, ("role", "content"), INVALID)
    role = item.get("role")
    if role not in ("SYSTEM", "USER", "ASSISTANT"):
        raise Refused(
            INVALID,
            "role must be SYSTEM, USER or ASSISTANT: TOOL and DEVELOPER are not built here.",
            400,
        )
    parts = item.get("content")
    if not isinstance(parts, list) or not parts:
        raise Refused(INVALID, "content is required.", 400)
    return role, "\n".join(_part(part) for part in parts)


def _messages(value: object) -> tuple[str, list[Message]]:
    """The system text and the conversation. SYSTEM messages must come first, because the
    provider takes the system text apart from the conversation."""
    if not isinstance(value, list) or not value:
        raise Refused(INVALID, "messages is required.", 400)
    system: list[str] = []
    turns: list[Message] = []
    for item in value:
        role, text = _turn(item)
        if role == "SYSTEM":
            if turns:
                raise Refused(INVALID, "A SYSTEM message must come before the others.", 400)
            system.append(text)
        else:
            turns.append(Message("user" if role == "USER" else "assistant", text))
    if not turns:
        raise Refused(INVALID, "At least one USER or ASSISTANT message is required.", 400)
    return "\n\n".join(system), turns


def parse(body: dict[str, Any], cap: int) -> Chat:
    """The body of a chat call as a prompt. Refuses every field the provider cannot take."""
    common.unknown_keys(body, ("compartmentId", "servingMode", "chatRequest"), INVALID)
    common.text_of(body.get("compartmentId"), "compartmentId", INVALID)
    serving = _object(body.get("servingMode"), "servingMode")
    common.unknown_keys(serving, ("servingType", "modelId"), INVALID)
    if serving.get("servingType") != "ON_DEMAND":
        raise Refused(
            INVALID,
            "Only ON_DEMAND serving is built on this server: DEDICATED needs an endpoint it lacks.",
            400,
        )
    model = common.text_of(serving.get("modelId"), "modelId", INVALID)
    request = _object(body.get("chatRequest"), "chatRequest")
    common.refuse_keys(request, NOT_CARRIED_REQUEST, INVALID)
    common.unknown_keys(request, ALLOWED_REQUEST, INVALID)
    if request.get("apiFormat") != "GENERIC":
        raise Refused(INVALID, "Only the GENERIC api format is built on this server.", 400)
    system, turns = _messages(request.get("messages"))
    prompt = Prompt(
        system=system,
        messages=turns,
        max_tokens=_max_tokens(request.get("maxTokens"), cap),
    )
    return Chat(model=model, prompt=prompt)


def _refused(error: HTTPException) -> Refused:
    """The app's own refusals in Oracle's shape. The app's sentences are plain and safe to show."""
    message = str(error.detail)
    if error.status_code == 403:
        return Refused("NotAuthorizedOrNotFound", message, 403)
    if error.status_code == 429:
        return Refused("TooManyRequests", message, 429)
    return Refused("ServiceUnavailable", UNAVAILABLE, 503)


async def _take(call: Call, caller: Caller, writer: Writer) -> ai.Ai:
    """One request from the day's limits of the key's app user. Personal and team limits are the
    app's; these cloud calls have no team."""
    if caller.ai_user_id is None:
        raise Refused("NotAuthorizedOrNotFound", NO_USER, 403)
    user = await call.session.get(User, caller.ai_user_id)
    if user is None:
        raise Refused("NotAuthorizedOrNotFound", GONE, 403)
    try:
        return await ai.take(call.session, call.settings, writer, user, None)
    except HTTPException as error:
        raise _refused(error) from None


def result(reply: Reply, model: str, when: datetime) -> dict[str, Any]:
    """The ChatResult of the generic format. `usage` is set only when the provider counted."""
    chat: dict[str, Any] = {
        "apiFormat": "GENERIC",
        "timeCreated": stamp(when),
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "ASSISTANT",
                    "content": [{"type": "TEXT", "text": reply.text}],
                },
                "finishReason": FINISH[reply.stop],
            }
        ],
    }
    if reply.tokens is not None:
        chat["usage"] = {
            "promptTokens": reply.tokens.input,
            "completionTokens": reply.tokens.output,
            "totalTokens": reply.tokens.input + reply.tokens.output,
        }
    return {"modelId": model, "modelVersion": model, "chatResponse": chat}


async def answer(
    call: Call,
    caller: Caller,
    writer: Writer | None,
    cap: int,
    body: dict[str, Any],
) -> dict[str, Any]:
    """One chat answer, or a refusal. The request is given back when the provider fails."""
    if writer is None:
        raise Refused("ServiceUnavailable", NOT_SET, 503)
    chat = parse(body, cap)
    if not caller.may_use_model(chat.model):
        raise Refused("NotAuthorizedOrNotFound", "This key may not use that model name.", 403)
    taken = await _take(call, caller, writer)
    try:
        reply = await give_back.taken_answer(call, taken, chat.prompt)
    except PlatformError:
        raise Refused("ServiceUnavailable", UNAVAILABLE, 503) from None
    # Checked after the answer, as the name is read from the provider's setting only then. The
    # refusal undoes the count, because the whole call is one transaction.
    model = model_of(call.settings.ai_text_provider or "")
    if not model:
        raise Refused("ServiceUnavailable", NO_MODEL, 503)
    return result(reply, model, call.now)
