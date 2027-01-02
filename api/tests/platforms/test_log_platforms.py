"""The common test every log platform passes. Each one has a sample in samples/logs/.

"calls" lists the requests of one send, in order. A call whose request is null is a sign-in that
the token tests cover.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from samples import (
    FAULTS,
    Script,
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
from app.platforms.logs import Line

FEATURE = "logs"
LINE = Line(
    time=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
    level="error",
    logger="app.worker",
    message="job send-welcome failed",
    fields={"job": "send-welcome"},
)
PRIVATE = [LINE.message]
NAMES = platform_names(FEATURE)


@pytest.fixture(autouse=True)
def google_account(empty_folder: None) -> None:
    key = (Path(__file__).parent / "test_only_rsa_key.pem").read_bytes()
    serialization.load_pem_private_key(key, None)
    account = {
        "client_email": "logs@project.iam.gserviceaccount.com",
        "private_key_id": "test-key-id",
        "private_key": key.decode(),
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    Path("account.json").write_text(json.dumps(account))


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


@pytest.mark.parametrize("name", NAMES)
async def test_sends_exactly_the_documented_request(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    network = Script(sample["calls"], None, PRIVATE)
    async with network.client() as http:
        await platform(FEATURE, name).connect(http).send([LINE])
    assert len(network.requests) == len(sample["calls"])
    for request, call in zip(network.requests, sample["calls"], strict=True):
        if call["request"]:
            assert_request_matches(request, call["request"])


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("name", NAMES)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str, fault: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    private = [*private_settings(sample), *PRIVATE]
    network = Script(sample["calls"], fault, private)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await platform(FEATURE, name).connect(http).send([LINE])
    if len(sample["calls"]) == 1:
        assert caught.value.platform == platform(FEATURE, name).PLATFORM.name
    assert_nothing_private(caught.value, private, caplog.text)


@pytest.mark.parametrize(
    ("name", "answer", "code"),
    [
        ("elasticsearch", {"errors": True, "items": []}, "lines_refused"),
        ("opensearch", {"errors": True, "items": []}, "lines_refused"),
        ("otlp", {"partialSuccess": {"rejectedLogRecords": "1"}}, "lines_refused"),
        ("cloudwatch", {"rejectedLogEventsInfo": {"tooOldLogEventEndIndex": 1}}, "lines_refused"),
    ],
)
async def test_lines_refused_inside_a_success_answer_are_an_error(
    name: str, answer: object, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    sample["calls"][-1]["response"]["body"] = answer
    network = Script(sample["calls"], None, PRIVATE)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await platform(FEATURE, name).connect(http).send([LINE])
    assert caught.value.code == code


@pytest.mark.parametrize("name", ["elasticsearch", "otlp", "cloudwatch"])
async def test_an_unreadable_answer_is_an_error(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    network = Script(sample["calls"], "unreadable", PRIVATE)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await platform(FEATURE, name).connect(http).send([LINE])
    assert caught.value.code == "unexpected_answer"


@pytest.mark.parametrize(
    ("name", "unset", "header"),
    [
        ("loki", ["LOKI_USERNAME", "LOKI_PASSWORD", "LOKI_TENANT"], "authorization"),
        ("loki", ["LOKI_USERNAME", "LOKI_PASSWORD", "LOKI_TENANT"], "x-scope-orgid"),
        ("seq", ["SEQ_API_KEY"], "x-seq-apikey"),
    ],
)
async def test_a_setting_left_out_sends_no_header(
    name: str, unset: list[str], header: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    for setting in unset:
        monkeypatch.delenv(setting)
    network = Script(sample["calls"], None, [])
    async with network.client() as http:
        await (
            platform(FEATURE, name)
            .connect(http)
            .send([Line(datetime.now(UTC), "info", "a", "b", {})])
        )
    assert header not in network.requests[0].headers


async def test_graylog_sends_its_auth_header_and_never_an_id_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = load_sample(FEATURE, "graylog")
    use_settings(monkeypatch, sample)
    monkeypatch.setenv("GRAYLOG_AUTH_NAME", "X-Graylog-Auth")
    monkeypatch.setenv("GRAYLOG_AUTH_VALUE", "graylog-test-value")
    network = Script(sample["calls"], None, [])
    line = Line(LINE.time, "info", "app.worker", "job sent", {"id": "7", "job": "send-welcome"})
    async with network.client() as http:
        await platform(FEATURE, "graylog").connect(http).send([line])
    [request] = network.requests
    assert request.headers["X-Graylog-Auth"] == "graylog-test-value"
    sent = json.loads(request.content)
    assert "_id" not in sent
    assert sent["_job"] == "send-welcome"
