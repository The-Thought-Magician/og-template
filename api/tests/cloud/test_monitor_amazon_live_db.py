"""Amazon's CloudWatch Logs StartLiveTail through the HTTP door, on the database. The stream opens
with a sessionStart frame, sends a sessionUpdate every tick, and ends with a SessionTimeoutException
when its session limit passes. The tick and the limit are shortened here, so nothing waits three
hours. Refusals come as ordinary error answers, before the first byte of the stream. Also the
read of one window: the newest 500 are shown, and sampled says so. No cloud is called."""

import json
import struct
import zlib
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.monitor import amazon_live
from app.cloud.monitor.amazon_filter import compile_pattern
from app.cloud.monitor.common import Problem

from .amazon_monitor_support import add_monitor_keys, full_key, limited_key
from .conftest import Aws

LOGS = {"content-type": "application/x-amz-json-1.1"}
REGION = "us-east-1"


def parse(stream: bytes) -> list[tuple[dict[str, str], bytes]]:
    """The event-stream messages of a response: each checked for its CRCs, as the SDK checks
    them."""
    messages: list[tuple[dict[str, str], bytes]] = []
    offset = 0
    while offset < len(stream):
        total, names_len = struct.unpack(">II", stream[offset : offset + 8])
        (prelude_crc,) = struct.unpack(">I", stream[offset + 8 : offset + 12])
        assert zlib.crc32(stream[offset : offset + 8]) == prelude_crc
        message = stream[offset : offset + total]
        assert zlib.crc32(message[:-4]) == struct.unpack(">I", message[-4:])[0]
        headers: dict[str, str] = {}
        pos, end = 12, 12 + names_len
        while pos < end:
            key_len = message[pos]
            key = message[pos + 1 : pos + 1 + key_len].decode("utf-8")
            pos += 1 + key_len
            assert message[pos] == 7, "only string headers are sent"
            (value_len,) = struct.unpack(">H", message[pos + 1 : pos + 3])
            headers[key] = message[pos + 3 : pos + 3 + value_len].decode("utf-8")
            pos += 3 + value_len
        messages.append((headers, message[end : total - 4]))
        offset += total
    return messages


async def logs(client: Aws, op: str, **params: Any) -> httpx.Response:
    body = json.dumps(params).encode()
    return await client.send(
        "POST", "/", body, LOGS | {"x-amz-target": f"Logs_20140328.{op}"}, "logs"
    )


@pytest.fixture
async def group(aws: Aws, cloud: FastAPI) -> Aws:
    # The shared test keys have no monitor prefix, so this test makes a key that may use every name.
    await add_monitor_keys(cloud)
    client = full_key(aws)
    made = await logs(client, "CreateLogGroup", logGroupName="app")
    assert made.status_code == 200
    made = await logs(client, "CreateLogStream", logGroupName="app", logStreamName="s1")
    assert made.status_code == 200
    return client


@pytest.fixture
def short_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(amazon_live, "TICK_SECONDS", 0.01)
    monkeypatch.setattr(amazon_live, "SESSION_LIMIT", timedelta(seconds=0.1))


async def test_live_tail_opens_with_a_start_sends_updates_and_ends_on_timeout(
    group: Aws, short_session: None
) -> None:
    response = await logs(group, "StartLiveTail", logGroupIdentifiers=["app"])
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/vnd.amazon.eventstream")
    messages = parse(response.content)
    first_headers, first_payload = messages[0]
    assert first_headers[":event-type"] == "sessionStart"
    start = json.loads(first_payload)
    assert start["logGroupIdentifiers"] == ["app"]
    assert start["sessionId"]
    updates = [m for m in messages if m[0].get(":event-type") == "sessionUpdate"]
    assert updates, "at least one update is sent before the session ends"
    for _headers, payload in updates:
        body = json.loads(payload)
        assert body["sessionMetadata"] == {"sampled": False}
        assert body["sessionResults"] == []
    last_headers, last_payload = messages[-1]
    assert last_headers[":message-type"] == "exception"
    assert last_headers[":exception-type"] == "SessionTimeoutException"
    assert json.loads(last_payload)["message"]


async def test_live_tail_refuses_a_missing_group_before_the_stream(
    group: Aws, short_session: None
) -> None:
    response = await logs(group, "StartLiveTail", logGroupIdentifiers=["missing"])
    assert response.status_code == 400
    assert response.json()["__type"] == "ResourceNotFoundException"
    assert "event-stream" not in response.headers["content-type"]


async def test_live_tail_refuses_more_than_ten_groups(group: Aws) -> None:
    names = [f"g{index}" for index in range(11)]
    response = await logs(group, "StartLiveTail", logGroupIdentifiers=names)
    assert response.status_code == 400
    assert response.json()["__type"] == "InvalidParameterException"


async def test_live_tail_refuses_stream_names_with_two_groups(group: Aws) -> None:
    response = await logs(
        group, "StartLiveTail", logGroupIdentifiers=["app", "app"], logStreamNames=["s1"]
    )
    assert response.status_code == 400
    assert response.json()["__type"] == "InvalidParameterException"


async def test_live_tail_refuses_more_than_a_hundred_stream_names(group: Aws) -> None:
    response = await logs(
        group,
        "StartLiveTail",
        logGroupIdentifiers=["app"],
        logStreamNames=[f"s{i}" for i in range(101)],
    )
    assert response.status_code == 400
    assert response.json()["__type"] == "InvalidParameterException"


async def test_live_tail_refuses_a_group_outside_the_key_prefix(group: Aws) -> None:
    response = await logs(limited_key(group), "StartLiveTail", logGroupIdentifiers=["app"])
    assert response.status_code == 400
    assert response.json()["__type"] == "AccessDeniedException"


async def test_live_tail_refuses_a_stream_name_that_is_not_text(group: Aws) -> None:
    for member in ("logStreamNames", "logStreamNamePrefixes"):
        response = await logs(
            group, "StartLiveTail", logGroupIdentifiers=["app"], **{member: [{"a": 1}]}
        )
        assert response.status_code == 400, member
        assert response.json()["__type"] == "InvalidParameterException", member


async def test_live_tail_refuses_an_empty_stream_name(group: Aws) -> None:
    response = await logs(group, "StartLiveTail", logGroupIdentifiers=["app"], logStreamNames=[""])
    assert response.json()["__type"] == "InvalidParameterException"


async def test_live_tail_refuses_a_pattern_it_cannot_read(group: Aws) -> None:
    response = await logs(
        group, "StartLiveTail", logGroupIdentifiers=["app"], logEventFilterPattern="{ a = 1 }"
    )
    assert response.status_code == 400
    assert response.json()["__type"] == "InvalidParameterException"


async def test_live_tail_refuses_a_pattern_that_is_not_text(group: Aws) -> None:
    response = await logs(
        group, "StartLiveTail", logGroupIdentifiers=["app"], logEventFilterPattern=["x"]
    )
    assert response.status_code == 400
    assert response.json()["__type"] == "InvalidParameterException"


async def test_live_tail_takes_a_group_arn(group: Aws, short_session: None) -> None:
    arn = "arn:aws:logs:us-east-1:000000000000:log-group:app:*"
    response = await logs(group, "StartLiveTail", logGroupIdentifiers=[arn])
    assert response.status_code == 200
    _, first_payload = parse(response.content)[0]
    assert json.loads(first_payload)["logGroupIdentifiers"] == ["app"]


async def test_live_tail_of_a_missing_group_is_not_found(group: Aws) -> None:
    response = await logs(group, "StartLiveTail", logGroupIdentifiers=["nope"])
    assert response.json()["__type"] == "ResourceNotFoundException"


async def test_live_tail_refuses_a_pattern_longer_than_allowed(group: Aws) -> None:
    response = await logs(
        group, "StartLiveTail", logGroupIdentifiers=["app"], logEventFilterPattern="a" * 1025
    )
    assert response.status_code == 400
    assert response.json()["__type"] == "InvalidParameterException"


async def test_a_window_shows_the_newest_500_and_says_it_sampled(
    group: Aws, cloud: FastAPI
) -> None:
    now = datetime.now(UTC)
    moment = int(now.timestamp() * 1000)
    events = [{"timestamp": moment, "message": f"line {index}"} for index in range(501)]
    wrote = await logs(
        group, "PutLogEvents", logGroupName="app", logStreamName="s1", logEvents=events
    )
    assert wrote.status_code == 200
    since = now - timedelta(minutes=1)
    test = compile_pattern("")
    shown, sampled = await amazon_live._window(
        cloud.state.sessions,
        REGION,
        ["app"],
        {},
        test,
        since,
        datetime.now(UTC) + timedelta(seconds=1),
    )
    assert sampled is True
    assert len(shown) == 500
    assert shown[-1]["message"] == "line 500"


async def test_a_window_keeps_only_the_streams_and_pattern_asked_for(
    group: Aws, cloud: FastAPI
) -> None:
    await logs(group, "CreateLogStream", logGroupName="app", logStreamName="other")
    moment = int(datetime.now(UTC).timestamp() * 1000)
    await logs(
        group,
        "PutLogEvents",
        logGroupName="app",
        logStreamName="s1",
        logEvents=[
            {"timestamp": moment, "message": "error here"},
            {"timestamp": moment, "message": "fine"},
        ],
    )
    await logs(
        group,
        "PutLogEvents",
        logGroupName="app",
        logStreamName="other",
        logEvents=[{"timestamp": moment, "message": "error elsewhere"}],
    )
    since = datetime.now(UTC) - timedelta(minutes=1)
    shown, sampled = await amazon_live._window(
        cloud.state.sessions,
        REGION,
        ["app"],
        {"logStreamNames": ["s1"]},
        compile_pattern("error"),
        since,
        datetime.now(UTC) + timedelta(seconds=1),
    )
    assert sampled is False
    assert [event["message"] for event in shown] == ["error here"]
    assert shown[0]["logStreamName"] == "s1"


async def test_a_window_reads_only_the_newest_rows_it_may_read(
    group: Aws, cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Five rows may be read per update: of seven, the two oldest are dropped and sampled is set.
    monkeypatch.setattr(amazon_live, "MAX_READ", 5)
    moment = int(datetime.now(UTC).timestamp() * 1000)
    events = [{"timestamp": moment, "message": f"line {index}"} for index in range(7)]
    wrote = await logs(
        group, "PutLogEvents", logGroupName="app", logStreamName="s1", logEvents=events
    )
    assert wrote.status_code == 200
    since = datetime.now(UTC) - timedelta(minutes=1)
    shown, sampled = await amazon_live._window(
        cloud.state.sessions,
        REGION,
        ["app"],
        {},
        compile_pattern(""),
        since,
        datetime.now(UTC) + timedelta(seconds=1),
    )
    assert sampled is True
    assert [event["message"] for event in shown] == [f"line {index}" for index in range(2, 7)]


def test_the_streams_of_a_live_tail_are_chosen_by_name_prefix_or_all() -> None:
    by_id = {1: "a1", 2: "b2", 3: "a3"}
    assert amazon_live._wanted({"logStreamNamePrefixes": ["a"]}, by_id) == {1, 3}
    assert amazon_live._wanted({"logStreamNames": ["b2"]}, by_id) == {2}
    assert amazon_live._wanted({}, by_id) is None


async def test_a_live_tail_that_fails_ends_with_a_streaming_exception(
    group: Aws, short_session: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the read failed")

    monkeypatch.setattr(amazon_live, "_window", broken)
    response = await logs(group, "StartLiveTail", logGroupIdentifiers=["app"])
    messages = parse(response.content)
    last_headers, _payload = messages[-1]
    assert last_headers[":exception-type"] == "SessionStreamingException"


async def test_a_window_of_a_group_that_is_gone_is_refused(cloud: FastAPI) -> None:
    test = compile_pattern("")
    now = datetime.now(UTC)
    with pytest.raises(Problem) as refused:
        await amazon_live._window(cloud.state.sessions, REGION, ["ghost"], {}, test, now, now)
    assert refused.value.kind == "missing"
