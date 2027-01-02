"""Reads the body of an Azure OpenAI chat or responses call into the app's prompt.

The app's AI provider takes a system text, the turns, and a length limit, and nothing else. So a
field that would change the answer (a temperature, a tool, a stored response) is refused with a
sentence, and never taken and ignored.
"""

import json
from collections.abc import Mapping
from typing import Any

from app.cloud.call import Refused
from app.platforms.ai_text import Message, Prompt

INVALID = "InvalidRequest"
UNAVAILABLE = "The AI service did not answer. Try again."
NOT_TAKEN = "{} is not taken on this server: the app's AI provider sets its own answer."
SYSTEM_ROLES = ("system", "developer")
TURN_ROLES = ("user", "assistant")
TEXT_PART_TYPES = ("text", "input_text", "output_text")
CHAT_KNOWN = frozenset(
    {"model", "messages", "stream", "stream_options", "max_tokens", "max_completion_tokens"}
)
CHAT_REFUSED = frozenset(
    {
        "temperature", "top_p", "n", "stop", "presence_penalty", "frequency_penalty", "seed",
        "logprobs", "top_logprobs", "logit_bias", "tools", "tool_choice", "functions",
        "function_call", "response_format", "parallel_tool_calls", "user", "data_sources",
        "modalities", "audio", "prediction", "reasoning_effort", "metadata", "store",
        "service_tier",
    }
)  # fmt: skip
RESPONSES_KNOWN = frozenset(
    {"model", "input", "instructions", "max_output_tokens", "stream", "store"}
)
RESPONSES_REFUSED = frozenset(
    {
        "previous_response_id", "conversation", "tools", "tool_choice", "text", "reasoning",
        "metadata", "temperature", "top_p", "top_logprobs", "user", "safety_identifier",
        "prompt_cache_key", "prompt_cache_retention", "prompt", "truncation", "include",
        "background", "max_tool_calls", "parallel_tool_calls", "context_management",
    }
)  # fmt: skip


def invalid(message: str) -> Refused:
    return Refused(INVALID, message, 400)


def sse_data(value: object) -> bytes:
    """One server-sent event with only a data line, as the chat stream sends it."""
    return f"data: {json.dumps(value)}\n\n".encode()


def sse_event(name: str, value: object) -> bytes:
    """One server-sent event with its event name, as the responses stream sends it."""
    return f"event: {name}\ndata: {json.dumps(value)}\n\n".encode()


def _unset(value: object) -> bool:
    return value is None or value is False or value in ("", [], {})


def _check_names(body: Mapping[str, Any], known: frozenset[str], refused: frozenset[str]) -> None:
    """Refuses a field this server does not build, and a refused one only when it is set."""
    for name in body:
        if name in refused and not _unset(body[name]):
            raise invalid(NOT_TAKEN.format(name))
        if name not in known and name not in refused:
            raise invalid(f"{name} is not built on this server.")


def model_name(body: Mapping[str, Any]) -> str:
    """The deployment or model name the client asked for. It must be text and not empty."""
    name = body.get("model")
    if not isinstance(name, str) or not name or "\x00" in name:
        raise invalid("model is required: it is the name of the deployment.")
    return name


def _tokens(body: Mapping[str, Any], cap: int, names: tuple[str, ...]) -> int:
    """The answer's length: the one name that is set, or the cap when none is set."""
    given = [name for name in names if body.get(name) is not None]
    if len(given) > 1:
        raise invalid(f"Set only one of {' and '.join(names)}.")
    if not given:
        return cap
    value = body[given[0]]
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise invalid(f"{given[0]} must be a whole number of at least 1.")
    if value > cap:
        raise invalid(f"The answer may be at most {cap} tokens on this server.")
    return value


def _text(value: object, where: str) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise invalid(f"{where} must be text.")
    return value


def _parts(content: object, where: str) -> str:
    """Text of a content value: a string, or a list of text parts joined with nothing between."""
    if isinstance(content, str):
        return _text(content, where)
    if not isinstance(content, list) or not content:
        raise invalid(f"{where} must be text or a list of text parts.")
    pieces: list[str] = []
    for part in content:
        if not isinstance(part, dict) or part.get("type") not in TEXT_PART_TYPES:
            raise invalid("Only text parts are built on this server: images and files are not.")
        if set(part) - {"type", "text"}:
            raise invalid("A text part may hold only type and text.")
        pieces.append(_text(part.get("text"), f"{where} text"))
    return "".join(pieces)


def _turn(role: str, text: str) -> Message:
    """Only user and assistant turns reach the prompt; system texts are joined apart."""
    return Message("assistant" if role == "assistant" else "user", text)


def _chat_message(item: object) -> tuple[str, str]:
    if not isinstance(item, dict):
        raise invalid("Each message must be an object.")
    if set(item) - {"role", "content"}:
        raise invalid("A message may hold only role and content: tools and names are not built.")
    role = item.get("role")
    if role not in SYSTEM_ROLES + TURN_ROLES:
        raise invalid("Only system, developer, user and assistant messages are built here.")
    return str(role), _parts(item.get("content"), "content")


def chat_prompt(body: Mapping[str, Any], cap: int) -> Prompt:
    """The prompt of one chat call. The system texts are joined; each turn keeps its role."""
    _check_names(body, CHAT_KNOWN, CHAT_REFUSED)
    raw = body.get("messages")
    if not isinstance(raw, list) or not raw:
        raise invalid("messages must be a list with at least one message.")
    system: list[str] = []
    turns: list[Message] = []
    for item in raw:
        role, text = _chat_message(item)
        if role in SYSTEM_ROLES:
            system.append(text)
        else:
            turns.append(_turn(role, text))
    if not turns:
        raise invalid("At least one user or assistant message is needed.")
    limit = _tokens(body, cap, ("max_completion_tokens", "max_tokens"))
    return Prompt("\n\n".join(system), turns, limit)


def stream_usage(body: Mapping[str, Any]) -> bool:
    """Whether the stream asks for the token counts at its end. Nothing else is taken."""
    options = body.get("stream_options")
    if options is None:
        return False
    if body.get("stream") is not True:
        raise invalid("stream_options is only for a stream: set stream to true.")
    if not isinstance(options, dict) or set(options) - {"include_usage"}:
        raise invalid("stream_options may only set include_usage.")
    usage = options.get("include_usage", False)
    if not isinstance(usage, bool):
        raise invalid("include_usage must be true or false.")
    return usage


def _responses_item(item: object) -> tuple[str, str]:
    if not isinstance(item, dict):
        raise invalid("Each input item must be an object.")
    if set(item) - {"type", "role", "content"}:
        raise invalid("An input message may hold only type, role and content.")
    if item.get("type", "message") != "message":
        raise invalid("Only message items are built on this server.")
    role = item.get("role")
    if role not in SYSTEM_ROLES + TURN_ROLES:
        raise invalid("The role must be system, developer, user or assistant.")
    return str(role), _parts(item.get("content"), "content")


def responses_prompt(body: Mapping[str, Any], cap: int) -> Prompt:
    """The prompt of one responses call: `input` as text or messages, and `instructions`."""
    _check_names(body, RESPONSES_KNOWN, RESPONSES_REFUSED)
    system: list[str] = []
    if body.get("instructions") is not None:
        system.append(_text(body.get("instructions"), "instructions"))
    raw = body.get("input")
    turns: list[Message] = []
    if isinstance(raw, str):
        turns.append(Message("user", _text(raw, "input")))
    elif isinstance(raw, list) and raw:
        for item in raw:
            role, text = _responses_item(item)
            if role in SYSTEM_ROLES:
                system.append(text)
            else:
                turns.append(_turn(role, text))
    else:
        raise invalid("input must be text or a list of messages.")
    if not turns:
        raise invalid("At least one user or assistant input is needed.")
    if body.get("store") is True:
        raise invalid("Responses are not stored here: send store as false or leave it out.")
    limit = _tokens(body, cap, ("max_output_tokens",))
    return Prompt("\n\n".join(system), turns, limit)


def wants_stream(body: Mapping[str, Any]) -> bool:
    """Whether the client asked for a stream. Only true, false or nothing is a value here."""
    value = body.get("stream")
    if value is None:
        return False
    if not isinstance(value, bool):
        raise invalid("stream must be true or false.")
    return value
