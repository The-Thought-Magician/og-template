"""Streamed answers (InvokeWithResponseStream) through the cloud server: the chunks, the refusals
and the checks.

The fixtures and the call helpers are those of the asynchronous call tests beside it.
"""

import json
import struct
import zlib

from app.cloud.compute.amazon_functions_run import Outcome, set_runtime

from .conftest import Aws
from .test_compute_amazon_async import (  # noqa: F401  (the fixtures and helpers of the call tests)
    EVENT,
    FN,
    STREAM,
    FakeRuntime,
    client,
    fake,
    functions_on,
    lambda_call,
    make,
)


def frames(raw: bytes) -> list[tuple[dict[str, str], bytes]]:
    """Reads an event stream and checks both CRC32 values of every message, as a client does."""
    out: list[tuple[dict[str, str], bytes]] = []
    pos = 0
    while pos < len(raw):
        total, names_len = struct.unpack_from("!II", raw, pos)
        prelude_crc = struct.unpack_from("!I", raw, pos + 8)[0]
        assert zlib.crc32(raw[pos : pos + 8]) == prelude_crc
        message = raw[pos : pos + total]
        assert zlib.crc32(message[8:-4], prelude_crc) == struct.unpack("!I", message[-4:])[0]
        headers: dict[str, str] = {}
        i, end = pos + 12, pos + 12 + names_len
        while i < end:
            size = raw[i]
            name = raw[i + 1 : i + 1 + size].decode("utf-8")
            assert raw[i + 1 + size] == 7
            (value_len,) = struct.unpack_from("!H", raw, i + 2 + size)
            headers[name] = raw[i + 4 + size : i + 4 + size + value_len].decode("utf-8")
            i += 4 + size + value_len
        out.append((headers, raw[end : pos + total - 4]))
        pos += total
    return out


# Streamed answers.


async def test_a_streamed_answer_is_payload_chunks_and_a_completion(
    client: Aws, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    fake.answers = [Outcome(b"hello", None)]
    response = await lambda_call(client, "POST", STREAM, b"{}")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/vnd.amazon.eventstream"
    assert response.headers["x-amz-executed-version"] == "$LATEST"
    events = [(headers[":event-type"], payload) for headers, payload in frames(response.content)]
    assert events == [("PayloadChunk", b"hello"), ("InvokeComplete", b"{}")]


async def test_a_large_answer_is_cut_into_chunks(
    client: Aws, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    big = bytes(range(256)) * 586
    fake.answers = [Outcome(big, None)]
    response = await lambda_call(client, "POST", STREAM, b"{}")
    parts = frames(response.content)
    assert [len(payload) for _, payload in parts[:-1]] == [65536, 65536, len(big) - 131072]
    assert b"".join(payload for _, payload in parts[:-1]) == big


async def test_a_failed_call_ends_with_its_error_and_no_chunks(
    client: Aws, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    fake.answers = [Outcome(b'{"errorMessage": "bad"}', "Unhandled")]
    response = await lambda_call(client, "POST", STREAM, b"{}")
    parts = frames(response.content)
    assert len(parts) == 1
    assert parts[0][0][":event-type"] == "InvokeComplete"
    assert json.loads(parts[0][1]) == {
        "ErrorCode": "Unhandled",
        "ErrorDetails": '{"errorMessage": "bad"}',
    }


async def test_a_dry_run_checks_and_does_not_run(
    client: Aws, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    response = await lambda_call(client, "POST", STREAM, b"{}", {"x-amz-invocation-type": "DryRun"})
    assert response.status_code == 204
    assert fake.calls == []


async def test_a_stream_of_the_event_kind_is_refused(
    client: Aws, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    response = await lambda_call(client, "POST", STREAM, b"{}", EVENT)
    assert response.status_code == 400
    assert response.headers["x-amzn-errortype"] == "InvalidParameterValueException"


async def test_a_stream_with_a_log_request_is_refused(
    client: Aws, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    response = await lambda_call(client, "POST", STREAM, b"{}", {"x-amz-log-type": "Tail"})
    assert response.status_code == 400
    assert "not served on this machine" in response.json()["message"]


async def test_a_stream_over_six_megabytes_is_refused(
    client: Aws, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    response = await lambda_call(client, "POST", STREAM, b"x" * (6 * 1024 * 1024 + 1))
    assert response.status_code == 413


async def test_a_stream_of_a_missing_function_is_not_found(
    client: Aws, fake: FakeRuntime, functions_on: None
) -> None:
    response = await lambda_call(client, "POST", STREAM, b"{}")
    assert response.status_code == 404


async def test_a_stream_without_the_container_service_is_refused(
    client: Aws, functions_on: None
) -> None:
    await make(client, FN)
    set_runtime(None)
    response = await lambda_call(client, "POST", STREAM, b"{}")
    assert response.status_code == 400
