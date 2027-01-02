"""The JSON of the Vertex AI text calls: a request read into a Prompt, and an answer from a Reply.

Only what the app's AI can do is read. Any other field is refused with a plain sentence, never
taken and dropped, so a client never gets an answer that ignored what it asked for.
"""

import json
from datetime import UTC, datetime
from typing import Any, Literal

from app.cloud.call import Refused
from app.platforms.ai_text import Message, Prompt, Stop, Tokens

FIELDS = frozenset({"contents", "systemInstruction", "generationConfig"})
# Fields of the cloud's request that exist but are not built here.
NOT_BUILT = frozenset(
    {
        "cachedContent",
        "continuationToken",
        "labels",
        "modelArmorConfig",
        "outputConfig",
        "safetySettings",
        "toolConfig",
        "tools",
    }
)
ROLES: dict[str, Literal["user", "assistant"]] = {"user": "user", "model": "assistant"}
FINISH = {"end": "STOP", "length": "MAX_TOKENS", "other": "OTHER"}


def invalid(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


def parse(body: bytes) -> dict[str, Any]:
    """The body as a JSON object. The decoder's own message is not passed on: it can quote input."""
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        raise invalid("The body is not valid JSON.") from None
    if not isinstance(value, dict):
        raise invalid("The body must be one JSON object.")
    return value


def _text(parts: object, where: str) -> str:
    """The text of a list of parts. Only text parts are built."""
    if not isinstance(parts, list) or not parts:
        raise invalid(f"{where} needs at least one part.")
    texts: list[str] = []
    for part in parts:
        if not isinstance(part, dict) or set(part) != {"text"}:
            raise invalid(f"{where} has a part this server does not build: only text is built.")
        if not isinstance(part["text"], str):
            raise invalid(f"{where} has a text that is not a string.")
        texts.append(part["text"])
    return "".join(texts)


def _role(value: object, where: str) -> str:
    if value is None:
        return "user"
    if not isinstance(value, str) or value not in ROLES:
        raise invalid(f"{where} has a role that is not user or model.")
    return value


def _content(item: object, index: int) -> Message:
    where = f"Content {index}"
    if not isinstance(item, dict) or not set(item) <= {"role", "parts"}:
        raise invalid(f"{where} has a field this server does not build.")
    role = _role(item.get("role"), where)
    text = _text(item.get("parts"), where)
    if not text:
        raise invalid(f"{where} has no text.")
    return Message(ROLES[role], text)


def _system(value: object) -> str:
    """The system instruction's text. Its role is accepted but has no meaning for the model."""
    if not isinstance(value, dict) or not set(value) <= {"role", "parts"}:
        raise invalid("systemInstruction has a field this server does not build.")
    _role(value.get("role"), "systemInstruction")
    return _text(value.get("parts"), "systemInstruction")


def _max_tokens(config: object, cap: int) -> int:
    if not isinstance(config, dict):
        raise invalid("generationConfig must be a JSON object.")
    if set(config) - {"maxOutputTokens"}:
        raise invalid("Only maxOutputTokens is built in generationConfig on this server.")
    value = config.get("maxOutputTokens", cap)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= cap:
        raise invalid(f"maxOutputTokens must be a whole number from 1 to {cap}.")
    return value


def prompt_of(body: dict[str, Any], cap: int) -> Prompt:
    """The request as the app's Prompt. Raises Refused for any field or value that is not built."""
    for name in body:
        if name in NOT_BUILT:
            raise invalid(f"The field {name} is not built on this server.")
        if name not in FIELDS:
            raise invalid("The body has a field that this server does not know.")
    contents = body.get("contents")
    if not isinstance(contents, list) or not contents:
        raise invalid("contents needs at least one content.")
    messages = [_content(item, index) for index, item in enumerate(contents)]
    system = _system(body["systemInstruction"]) if "systemInstruction" in body else ""
    max_tokens = _max_tokens(body.get("generationConfig", {}), cap)
    return Prompt(system, messages, max_tokens)


def stamp(when: datetime) -> str:
    """A time in Google's form: UTC, with the microseconds and a Z."""
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def frame(
    text: str,
    stop: Stop | None,
    tokens: Tokens | None,
    model: str,
    response_id: str,
    when: datetime,
) -> dict[str, Any]:
    """One GenerateContentResponse. `model` is the model that really answered, not the requested
    name."""
    candidate: dict[str, Any] = {
        "content": {"role": "model", "parts": [{"text": text}]},
        "index": 0,
    }
    if stop is not None:
        candidate["finishReason"] = FINISH[stop]
    body: dict[str, Any] = {
        "candidates": [candidate],
        "modelVersion": model,
        "responseId": response_id,
        "createTime": stamp(when),
    }
    if tokens is not None:
        body["usageMetadata"] = {
            "promptTokenCount": tokens.input,
            "candidatesTokenCount": tokens.output,
            "totalTokenCount": tokens.input + tokens.output,
        }
    return body


def event(data: dict[str, Any]) -> bytes:
    """One server-sent event, as the official client reads it: a `data:` line and a blank line."""
    return f"data: {json.dumps(data)}\n\n".encode()


def error_event(code: int, status: str, message: str) -> bytes:
    """A failure after the stream has started, in Google's error object."""
    return event({"error": {"code": code, "message": message, "status": status}})
