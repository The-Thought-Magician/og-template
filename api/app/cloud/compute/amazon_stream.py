"""InvokeWithResponseStream: the answer comes as an event stream, in payload chunks and then one
completion event.

The function runs to its end here, as an ordinary call does, and its payload is then cut into
chunks. Each
chunk and the completion are messages of AWS's event stream format: a length prefix, two CRC32
checks, the
headers, and the payload. Nothing is streamed from the function itself yet: the chunks come after
the run.
"""

from __future__ import annotations

import json
import struct
import zlib

from app.cloud.compute import amazon_functions_store as store
from app.cloud.compute.amazon_functions_common import Ask, Reply, check_key, function_ref, invalid
from app.cloud.compute.amazon_functions_invoke import (
    _limits,
    _qualifier,
    _rng,
    refuse_headers,
    resolve,
    target_for,
)
from app.cloud.compute.amazon_functions_run import Outcome, get_runtime

CHUNK = 64 * 1024
STREAM_TYPE = "application/vnd.amazon.eventstream"
# Headers are strings: the event stream type code for a string value.
_STRING = 7
KINDS = ("RequestResponse", "DryRun")


def _header(name: str, value: str) -> bytes:
    key = name.encode("utf-8")
    text = value.encode("utf-8")
    return struct.pack("!B", len(key)) + key + struct.pack("!BH", _STRING, len(text)) + text


def encode_message(headers: dict[str, str], payload: bytes) -> bytes:
    """One event stream message: the prelude with its CRC, the headers, the payload, and the message
    CRC.

    The message CRC runs from the prelude CRC's own bytes to the end of the payload, seeded with the
    prelude CRC.
    """
    names = b"".join(_header(key, value) for key, value in headers.items())
    total = 12 + len(names) + len(payload) + 4
    head = struct.pack("!II", total, len(names))
    prelude_crc = zlib.crc32(head)
    body = head + struct.pack("!I", prelude_crc) + names + payload
    return body + struct.pack("!I", zlib.crc32(body[8:], prelude_crc))


def payload_chunk(data: bytes) -> bytes:
    return encode_message(
        {
            ":event-type": "PayloadChunk",
            ":content-type": "application/octet-stream",
            ":message-type": "event",
        },
        data,
    )


def completion(error_code: str | None, details: str | None) -> bytes:
    """The last event: InvokeComplete, with the error when the function failed."""
    body: dict[str, str] = {}
    if error_code:
        body["ErrorCode"] = error_code
    if details:
        body["ErrorDetails"] = details
    return encode_message(
        {
            ":event-type": "InvokeComplete",
            ":content-type": "application/json",
            ":message-type": "event",
        },
        json.dumps(body).encode("utf-8"),
    )


def stream_of(outcome: Outcome) -> bytes:
    """The whole answer: payload chunks for a success, then the completion. A failure has no chunks,
    only its error."""
    if outcome.function_error:
        details = outcome.payload[:256].decode("utf-8", errors="replace")
        return completion(outcome.function_error, details)
    chunks = [
        payload_chunk(outcome.payload[i : i + CHUNK]) for i in range(0, len(outcome.payload), CHUNK)
    ]
    return b"".join([*chunks, completion(None, None)])


async def invoke_stream(ask: Ask) -> Reply:
    """InvokeWithResponseStream: RequestResponse runs the function and streams its answer; DryRun
    only checks."""
    refuse_headers({k.lower(): v for k, v in ask.headers.items()})
    region = ask.region
    name, arn_qualifier = function_ref(
        ask.path["FunctionName"], region, ask.settings.functions_account_id
    )
    check_key(ask.caller, name)
    kind = ask.headers.get("x-amz-invocation-type") or "RequestResponse"
    if kind not in KINDS:
        raise invalid(
            "InvocationType is RequestResponse or DryRun: a streamed answer cannot run in "
            "the background."
        )
    _limits("RequestResponse", ask.body)
    qualifier = _qualifier(ask, arn_qualifier)
    row = await store.need(ask.session, ask.settings, region, name)
    view = await resolve(ask, row, qualifier, _rng)
    if kind == "DryRun":
        return Reply(status=204, headers={"X-Amz-Executed-Version": view.version})
    target = await target_for(ask.session, name, view, region, row.reserved)
    outcome = await get_runtime().invoke(target, ask.body, int(view.config["timeout_s"]))
    headers = {"X-Amz-Executed-Version": view.version, "Content-Type": STREAM_TYPE}
    return Reply(status=200, raw=stream_of(outcome), headers=headers)
