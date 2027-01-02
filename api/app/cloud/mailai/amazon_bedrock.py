"""Amazon Bedrock Runtime: Converse and InvokeModel, with their streams, answered by the app's AI.

The answer names the model that really answered, from the provider, as `served_model`. A Converse
answer has no model field, so the name is put in its additional fields. InvokeModel takes the
Anthropic Messages body only, because the other model families are not in this app.
"""

import json
import re
import time
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import unquote

from starlette.responses import Response, StreamingResponse

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.mailai import amazon_ai, amazon_common, amazon_refused, amazon_stream
from app.cloud.mailai.give_back import Give
from app.platforms import PlatformError
from app.platforms.ai_text import Message, Prompt, Reply, Writer

# The same limit as the app's own AI (app/ai.py MAX_TOKENS); a body may ask for less.
MAX_TOKENS = 4096
PATH = re.compile(r"/model/([^/]+)/(converse|converse-stream|invoke|invoke-with-response-stream)")
BAD = "ValidationException"
FAILED = "The AI provider did not answer. Try again."
MODEL_NOT_YOURS = "This key may not use that model name. Make the key with --ai PREFIX."
ANTHROPIC = re.compile(r"(?:(?:us|eu|apac|global)\.)?anthropic\.")
ANTHROPIC_VERSION = "bedrock-2023-05-31"
CONVERSE_KNOWN = ("messages", "system", "inferenceConfig")
CONVERSE_FIELDS = {
    "toolConfig": amazon_refused.TOOLS,
    "guardrailConfig": amazon_refused.GUARDRAIL,
    "additionalModelRequestFields": "Extra model fields are not sent here.",
    "additionalModelResponseFieldPaths": "Extra model response fields are not read here.",
    "promptVariables": "Prompt variables are not filled here.",
    "requestMetadata": "Request metadata is not stored here.",
    "performanceConfig": "Performance settings are not set here.",
    "serviceTier": "Service tiers are not set here.",
    "outputConfig": "Output configuration is not set here.",
    "projectIdentifier": "Projects are not served here.",
}
SAMPLING_FIELDS = {
    "temperature": amazon_refused.SAMPLING,
    "topP": amazon_refused.SAMPLING,
    "stopSequences": amazon_refused.SAMPLING,
}
INVOKE_KNOWN = ("anthropic_version", "max_tokens", "system", "messages")
INVOKE_FIELDS = {
    "tools": amazon_refused.TOOLS,
    "tool_choice": amazon_refused.TOOLS,
    "temperature": amazon_refused.SAMPLING,
    "top_p": amazon_refused.SAMPLING,
    "top_k": amazon_refused.SAMPLING,
    "stop_sequences": amazon_refused.SAMPLING,
    "thinking": "Extended thinking is not set here.",
    "metadata": "Request metadata is not stored here.",
    "service_tier": "Service tiers are not set here.",
}


async def answer(call: Call) -> Response | StreamingResponse:
    request = call.request
    caller = await auth.amazon_caller(call, "bedrock")
    match = PATH.fullmatch(request.raw_path)
    if match is None:
        raise amazon_refused.bedrock_route(request.raw_path)
    model_id, op = unquote(match.group(1)), match.group(2)
    # The name the client asked for must start with the key's --ai prefix, before any count.
    if not caller.may_use_model(model_id):
        raise Refused("AccessDeniedException", MODEL_NOT_YOURS, 403)
    writer = amazon_ai.writer_of(call)
    model = amazon_ai.served_model(call)
    body = amazon_common.json_body(call, BAD)
    if op.startswith("converse"):
        prompt = converse_prompt(body)
    else:
        prompt = invoke_prompt(model_id, body)
    give = await amazon_ai.take(call, caller, writer)
    if op.endswith("stream"):
        return await _stream(call, writer, prompt, op, model, give)
    return await _once(call, writer, prompt, op, model, give)


async def _once(
    call: Call, writer: Writer, prompt: Prompt, op: str, model: str, give: Give
) -> Response:
    started = time.monotonic()
    try:
        reply = await writer.answer(prompt)
    except PlatformError:
        await give()
        raise Refused("ModelErrorException", FAILED, 424) from None
    elapsed = _ms(started)
    if op == "converse":
        body = converse_answer(reply, model, elapsed)
    else:
        body = invoke_answer(reply, model)
    headers = {"x-amzn-requestid": call.request.request_id}
    return Response(json.dumps(body), 200, headers=headers, media_type=amazon_common.JSON_TYPE)


async def _stream(
    call: Call, writer: Writer, prompt: Prompt, op: str, model: str, give: Give
) -> StreamingResponse:
    started = time.monotonic()
    pieces = writer.stream(prompt).__aiter__()
    try:
        first = await anext(pieces, None)
    except PlatformError:
        await give()
        raise Refused("ModelErrorException", FAILED, 424) from None

    rest = _chain(first, pieces)
    if op == "converse-stream":
        frames = amazon_stream.converse_frames(rest, lambda: _ms(started), give)
    else:
        frames = amazon_stream.anthropic_frames(rest, model, amazon_stream.new_message_id(), give)
    headers = {"x-amzn-requestid": call.request.request_id}
    return StreamingResponse(frames, media_type=amazon_stream.EVENTSTREAM, headers=headers)


async def _chain(first: Any, rest: amazon_stream.Pieces) -> AsyncIterator[str | Reply]:
    if first is not None:
        yield first
    async for item in rest:
        yield item


def converse_prompt(body: dict[str, Any]) -> Prompt:
    amazon_common.refuse_keys(body, CONVERSE_FIELDS, BAD)
    amazon_common.unknown_keys(body, CONVERSE_KNOWN, BAD)
    config = body.get("inferenceConfig")
    if config is not None:
        if not isinstance(config, dict):
            raise Refused(BAD, "inferenceConfig must be an object.", 400)
        amazon_common.refuse_keys(config, SAMPLING_FIELDS, BAD)
        amazon_common.unknown_keys(config, ("maxTokens",), BAD)
    limit = _limit((config or {}).get("maxTokens", MAX_TOKENS), "maxTokens")
    return Prompt(
        _system(body.get("system"), anthropic=False),
        _messages(body.get("messages"), anthropic=False),
        limit,
    )


def invoke_prompt(model_id: str, body: dict[str, Any]) -> Prompt:
    if ANTHROPIC.match(model_id) is None:
        raise Refused(
            BAD,
            "Only Anthropic Claude bodies are answered here; other model families are not.",
            400,
        )
    if body.get("anthropic_version") != ANTHROPIC_VERSION:
        raise Refused(BAD, f"anthropic_version must be {ANTHROPIC_VERSION}.", 400)
    amazon_common.refuse_keys(body, INVOKE_FIELDS, BAD)
    amazon_common.unknown_keys(body, INVOKE_KNOWN, BAD)
    return Prompt(
        _system(body.get("system"), anthropic=True),
        _messages(body.get("messages"), anthropic=True),
        _limit(body.get("max_tokens"), "max_tokens"),
    )


def _limit(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise Refused(BAD, f"{name} must be a whole number of 1 or more.", 400)
    if value > MAX_TOKENS:
        raise Refused(BAD, amazon_refused.MAX_OUTPUT.format(MAX_TOKENS), 400)
    return value


def _system(value: object, *, anthropic: bool) -> str:
    if value is None:
        return ""
    if anthropic and isinstance(value, str):
        return value
    if not isinstance(value, list):
        raise Refused(BAD, "system must be a list of text blocks.", 400)
    return _text(value, anthropic=anthropic)


def _messages(value: object, *, anthropic: bool) -> list[Message]:
    if not isinstance(value, list) or not value:
        raise Refused(BAD, "messages is required.", 400)
    found = []
    for item in value:
        if not isinstance(item, dict):
            raise Refused(BAD, "Each message is an object with a role and content.", 400)
        amazon_common.unknown_keys(item, ("role", "content"), BAD)
        role = item.get("role")
        if role not in ("user", "assistant"):
            raise Refused(BAD, "A role is user or assistant.", 400)
        found.append(Message(role, _content(item.get("content"), anthropic=anthropic)))
    return found


def _content(value: object, *, anthropic: bool) -> str:
    if isinstance(value, str) and anthropic:
        return amazon_common.text_of(value, "content", BAD)
    if not isinstance(value, list) or not value:
        raise Refused(BAD, "content is required.", 400)
    return _text(value, anthropic=anthropic)


def _text(blocks: list[Any], *, anthropic: bool) -> str:
    """The text of blocks. Converse blocks hold only `text`; Anthropic ones hold type text too."""
    parts = []
    for block in blocks:
        if not isinstance(block, dict):
            raise Refused(BAD, amazon_refused.TEXT_ONLY, 400)
        if anthropic and block.get("type") != "text":
            raise Refused(BAD, amazon_refused.TEXT_ONLY, 400)
        allowed = {"type", "text"} if anthropic else {"text"}
        if set(block) != allowed or not isinstance(block.get("text"), str):
            raise Refused(BAD, amazon_refused.TEXT_ONLY, 400)
        parts.append(amazon_common.text_of(block["text"], "text", BAD))
    return "\n\n".join(parts)


def converse_answer(reply: Reply, model: str, elapsed: int) -> dict[str, Any]:
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": reply.text}]}},
        "stopReason": amazon_stream.STOPS[reply.stop],
        **amazon_stream.usage_of(reply),
        "metrics": {"latencyMs": elapsed},
        "additionalModelResponseFields": {
            "served_model": model,
            "tokens_reported": reply.tokens is not None,
        },
    }


def invoke_answer(reply: Reply, model: str) -> dict[str, Any]:
    tokens = reply.tokens
    return {
        "id": amazon_stream.new_message_id(),
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": reply.text}],
        "stop_reason": amazon_stream.STOPS[reply.stop],
        "stop_sequence": None,
        "usage": {
            "input_tokens": tokens.input if tokens else 0,
            "output_tokens": tokens.output if tokens else 0,
        },
    }


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
