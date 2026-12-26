"""The common test every live updates platform passes. Each one has a sample in samples/realtime/.

The clock is pinned to the sample's `now`, so signatures and tokens are compared whole.
A platform that signs its browser's token shows the token's header and claims in the sample.
A platform that asks its server for the token has that request under "calls" as "connection".
"""

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from samples import (
    FAULTS,
    Network,
    assert_nothing_private,
    assert_request_matches,
    load_sample,
    platform,
    platform_names,
    private_settings,
    sample_names,
    use_settings,
)

from app.platforms import PlatformError
from app.platforms.realtime import (
    ChannelState,
    Member,
    Message,
    Realtime,
    SignedSubscriptions,
    State,
    WebhookError,
    WebhookEvent,
    Webhooks,
)
from app.platforms.realtime.pusher import Pusher

FEATURE = "realtime"
NAMES = platform_names(FEATURE)
MESSAGES = [
    Message("project-3", "foo", {"some": "data"}),
    Message("project-4", "bar", {"n": "2"}),
]

CALLS: dict[str, Callable[[Any, dict[str, Any]], Awaitable[object]]] = {
    "publish": lambda live, call: live.publish("project-3", "foo", {"some": "data"}),
    "publish_many": lambda live, call: live.publish_many(MESSAGES),
    "state": lambda live, call: live.state(call["channel"]),
    "connection": lambda live, call: live.connection(call["channel"]),
}


def prepared(name: str, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    monkeypatch.setattr(time, "time", lambda: float(sample["now"]))
    return sample


def connected(name: str, network: Network) -> tuple[Realtime, httpx.AsyncClient]:
    http = network.client()
    return platform(FEATURE, name).connect(http), http


def cases() -> list[tuple[str, str]]:
    return [(name, call) for name in NAMES for call in load_sample(FEATURE, name)["calls"]]


def read_token(token: str, secret: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The header and claims of an HS256 token, after checking its signature."""

    def decoded(part: str) -> bytes:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))

    signed, _, signature = token.rpartition(".")
    expected = hmac.new(secret.encode(), signed.encode(), hashlib.sha256).digest()
    assert decoded(signature) == expected
    header, body = (json.loads(decoded(part)) for part in signed.split("."))
    return header, body


def test_every_platform_has_a_sample() -> None:
    assert NAMES == sample_names(FEATURE)


@pytest.mark.parametrize(("name", "call"), cases())
async def test_request_is_the_documented_one(
    name: str, call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    documented = prepared(name, monkeypatch)["calls"][call]
    network = Network(documented, None, [])
    live, http = connected(name, network)
    async with http:
        answer = await CALLS[call](live, documented)
    expected = documented.get("requests") or [documented["request"]]
    for request, described in zip(network.requests, expected, strict=True):
        assert_request_matches(request, described)
    if call == "state":
        assert answer == State(**documented["answer"])


@pytest.mark.parametrize("name", NAMES)
def test_a_platform_has_state_only_when_its_sample_shows_it(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = prepared(name, monkeypatch)
    live, _ = connected(name, Network({"response": None}, None, []))
    assert isinstance(live, ChannelState) == ("state" in sample["calls"])


@pytest.mark.parametrize(("name", "call"), cases())
@pytest.mark.parametrize("fault", FAULTS)
async def test_a_failed_call_holds_nothing_private(
    name: str,
    call: str,
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sample = prepared(name, monkeypatch)
    documented = sample["calls"][call]
    private = [*private_settings(sample), "project-3"]
    network = Network(documented, fault, private)
    live, http = connected(name, network)
    with pytest.raises(PlatformError) as caught:
        async with http:
            await CALLS[call](live, documented)
    assert caught.value.platform == platform(FEATURE, name).PLATFORM.name
    assert_nothing_private(caught.value, private, caplog.text)


@pytest.mark.parametrize("name", NAMES)
async def test_the_browser_gets_one_channel_and_no_secret(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = prepared(name, monkeypatch)
    network = Network(sample["calls"].get("connection", {"response": None}), None, [])
    live, http = connected(name, network)
    async with http:
        given = await live.connection(sample["channel"])
    for secret in private_settings(sample):
        if secret != sample["settings"].get("PUSHER_KEY"):  # public by design
            assert secret not in json.dumps(given)
    if "token" in sample:
        header, body = read_token(given.pop("token"), sample["token"]["secret"])
        assert (header, body) == (sample["token"]["header"], sample["token"]["claims"])
    assert given == sample["connection"]


def pusher(monkeypatch: pytest.MonkeyPatch) -> Pusher:
    prepared("pusher", monkeypatch)
    live, _ = connected("pusher", Network({"response": None}, None, []))
    assert isinstance(live, Pusher)
    return live


def test_pusher_signs_as_its_page_shows(monkeypatch: pytest.MonkeyPatch) -> None:
    live = pusher(monkeypatch)
    assert isinstance(live, SignedSubscriptions)
    assert live.sign("1234.1234", "private-foobar") == {
        "auth": "278d425bdf160c739803:"
        "58df8b0c36d6982b82c3ecf6b4662e34fe8c25bba48f5369f135bf843651c3a4"
    }
    presence = live.sign("1234.1234", "presence-foobar", Member("10", {"name": "Mr. Channels"}))
    assert presence["channel_data"] == '{"user_id":"10","user_info":{"name":"Mr. Channels"}}'
    signed = f"1234.1234:presence-foobar:{presence['channel_data']}".encode()
    mac = hmac.new(b"7ad3773142a6692b25b8", signed, hashlib.sha256).hexdigest()
    assert presence["auth"] == f"278d425bdf160c739803:{mac}"


def test_pusher_reads_only_webhooks_signed_with_our_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = pusher(monkeypatch)
    assert isinstance(live, Webhooks)
    body = b'{"time_ms":1,"events":[{"name":"channel_occupied","channel":"private-user-7"}]}'

    def headers(content: bytes, key: str = "278d425bdf160c739803") -> dict[str, str]:
        mac = hmac.new(b"7ad3773142a6692b25b8", content, hashlib.sha256).hexdigest()
        return {"x-pusher-key": key, "x-pusher-signature": mac}

    assert live.check_webhook(body, headers(body)) == [
        WebhookEvent("channel_occupied", "private-user-7")
    ]
    for content, given in [
        (body, headers(b"other")),
        (body, headers(body, "other")),
        (body, {}),
        (b"not json", headers(b"not json")),
        (b'{"events":[{}]}', headers(b'{"events":[{}]}')),
    ]:
        with pytest.raises(WebhookError):
            live.check_webhook(content, given)


@pytest.mark.parametrize("body", [{"occupied": "yes"}, {"occupied": True, "user_count": "2"}])
async def test_pusher_refuses_an_answer_of_another_shape(
    body: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    documented = prepared("pusher", monkeypatch)["calls"]["state"]
    network = Network({"response": {"status": 200, "body": body}}, None, [])
    live, http = connected("pusher", network)
    assert isinstance(live, ChannelState)
    async with http:
        with pytest.raises(PlatformError) as caught:
            await live.state(documented["channel"])
    assert caught.value.code == "unexpected_answer"


@pytest.mark.parametrize(
    ("settings", "api", "ws"),
    [
        ({}, "https://api-mt1.pusher.com", "wss://ws-mt1.pusher.com"),
        ({"PUSHER_CLUSTER": "ap2"}, "https://api-ap2.pusher.com", "wss://ws-ap2.pusher.com"),
        ({"PUSHER_URL": "https://live.test/"}, "https://live.test", "wss://live.test"),
        (
            {"PUSHER_URL": "http://10.0.0.1:6001", "PUSHER_WS_URL": "wss://live.test"},
            "http://10.0.0.1:6001",
            "wss://live.test",
        ),
    ],
)
async def test_pusher_addresses(
    settings: dict[str, str], api: str, ws: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = {"PUSHER_APP_ID": "1", "PUSHER_KEY": "test-key", "PUSHER_SECRET": "test-secret"}
    for name, value in (keys | settings).items():
        monkeypatch.setenv(name, value)
    live, _ = connected("pusher", Network({"response": None}, None, []))
    assert vars(live)["api_url"] == api
    assert (await live.connection("c"))["url"].startswith(f"{ws}/app/test-key?")


def made(
    name: str, response: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> tuple[Realtime, httpx.AsyncClient, Network]:
    prepared(name, monkeypatch)
    network = Network({"response": response}, None, [])
    return (*connected(name, network), network)


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"error": {"code": 102, "message": "private words"}}, "102"),
        ({"replies": [{"publish": {}}, {"error": {"code": 103}}]}, "103"),
        ([], "unexpected_answer"),
        ({"replies": 3}, "unexpected_answer"),
    ],
)
async def test_centrifugo_reports_an_error_sent_with_200(
    body: object, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    live, http, _ = made("centrifugo", {"status": 200, "body": body}, monkeypatch)
    async with http:
        with pytest.raises(PlatformError) as caught:
            await live.publish_many(MESSAGES)
    assert caught.value.code == code


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("ably", {"status": {"isActive": "yes"}}),
        ("ably", {}),
        ("azure", {"token": 3}),
        ("centrifugo", {"result": {"num_clients": "2", "num_users": 1}}),
    ],
)
async def test_an_answer_of_another_shape_is_refused(
    name: str, body: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    live, http, _ = made(name, {"status": 200, "body": body}, monkeypatch)
    async with http:
        with pytest.raises(PlatformError) as caught:
            if name == "azure":
                await live.connection("c")
            else:
                assert isinstance(live, ChannelState)
                await live.state("c")
    assert caught.value.code == "unexpected_answer"


async def test_azure_nobody_connected_is_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    live, http, _ = made("azure", {"status": 404, "body": None}, monkeypatch)
    async with http:
        assert isinstance(live, ChannelState)
        assert await live.state("user-7") == State(False)


async def test_azure_tokens_are_for_one_address(monkeypatch: pytest.MonkeyPatch) -> None:
    live, http, network = made("azure", {"status": 202, "body": None}, monkeypatch)
    async with http:
        await live.publish("user-7", "changed", {})
    [request] = network.requests
    token = request.headers["authorization"].removeprefix("Bearer ")
    header, body = read_token(token, "test-secret")
    assert header == {"alg": "HS256", "typ": "JWT"}
    assert body == {"aud": str(request.url), "exp": 1700000000 + 3600}


@pytest.mark.parametrize(
    ("name", "body", "code"),
    [
        ("ably", {"error": {"code": 40140, "message": "private words"}}, "40140"),
        ("ably", "private words", None),
    ],
)
async def test_the_short_error_code_is_kept(
    name: str, body: object, code: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    live, http, _ = made(name, {"status": 401, "body": body}, monkeypatch)
    async with http:
        with pytest.raises(PlatformError) as caught:
            await live.publish("c", "changed", {})
    assert (caught.value.http_status, caught.value.code) == (401, code)


async def test_mercure_browsers_may_reach_the_hub_at_another_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    public = "https://public.example.com/.well-known/mercure"
    monkeypatch.setenv("MERCURE_PUBLIC_URL", public)
    live, http, _ = made("mercure", {"status": 200, "body": None}, monkeypatch)
    async with http:
        given = await live.connection("urn:user:7")
    assert given["url"].startswith(f"{public}?match=")
    assert read_token(given["token"], "test-secret")[1]["aud"] == public


@pytest.mark.parametrize("name", NAMES)
async def test_each_user_has_a_channel_of_their_own(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    live, http, _ = made(name, {"status": 200, "body": None}, monkeypatch)
    async with http:
        first, second = live.user_channel("u1"), live.user_channel("u2")
    assert "u1" in first
    assert first != second
