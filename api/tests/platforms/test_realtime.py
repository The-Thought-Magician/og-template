"""The common test every live updates platform passes. Each one has a sample in samples/realtime/.

The clock is pinned to the sample's `now`, so signatures and tokens are compared whole.
A platform that signs its browser's token shows the token's claims in the sample instead.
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


def claims(token: str, secret: str) -> dict[str, Any]:
    """The claims of an HS256 token, after checking its signature."""

    def decoded(part: str) -> bytes:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))

    signed, _, signature = token.rpartition(".")
    expected = hmac.new(secret.encode(), signed.encode(), hashlib.sha256).digest()
    assert decoded(signature) == expected
    return json.loads(decoded(signed.split(".")[1]))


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
    [request] = network.requests
    assert_request_matches(request, documented["request"])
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
def test_the_browser_gets_one_channel_and_no_secret(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = prepared(name, monkeypatch)
    live, _ = connected(name, Network({"response": None}, None, []))
    given = live.connection(sample["channel"])
    for secret in (v for k, v in sample["settings"].items() if "SECRET" in k):
        assert secret not in json.dumps(given)
    for key, expected in sample["claims"].items() if "claims" in sample else []:
        secret = sample["settings"][sample["signed_with"]]
        assert claims(given.pop(key), secret) == expected
    assert given == sample["connection"]


def pusher(monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: ANN401  (one of its optional parts)
    prepared("pusher", monkeypatch)
    live, _ = connected("pusher", Network({"response": None}, None, []))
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
def test_pusher_addresses(
    settings: dict[str, str], api: str, ws: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = {"PUSHER_APP_ID": "1", "PUSHER_KEY": "test-key", "PUSHER_SECRET": "test-secret"}
    for name, value in (keys | settings).items():
        monkeypatch.setenv(name, value)
    live, _ = connected("pusher", Network({"response": None}, None, []))
    assert vars(live)["api_url"] == api
    assert live.connection("c")["url"].startswith(f"{ws}/app/test-key?")
