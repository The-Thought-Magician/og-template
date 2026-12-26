"""The common test every outside transcribe platform passes. Samples are in samples/transcribe/.

A multipart body is written in a sample as its fields, with a file as [name, type, content].
"""

import json
from email import message_from_bytes, policy
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from samples import (
    FAULTS,
    Script,
    assert_nothing_private,
    load_sample,
    platform,
    platform_names,
    private_settings,
    sample_names,
    use_settings,
)

from app.platforms import PlatformError
from app.platforms.transcribe import Audio, Unusable, assemblyai

FEATURE = "transcribe"
NAMES = platform_names(FEATURE)
NOTE = Audio(b"fake audio", "audio/ogg")
WORDS = "Call the bank tomorrow."
PRIVATE = [NOTE.data.decode(), WORDS]


@pytest.fixture(autouse=True)
def google_account(empty_folder: None) -> None:
    key = (Path(__file__).parent / "test_only_rsa_key.pem").read_bytes()
    serialization.load_pem_private_key(key, None)
    account = {
        "client_email": "voice@project.iam.gserviceaccount.com",
        "private_key_id": "test-key-id",
        "private_key": key.decode(),
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    Path("account.json").write_text(json.dumps(account))


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(assemblyai, "PAUSE", 0)


def calls_of(sample: dict[str, Any]) -> list[dict[str, Any]]:
    return sample.get("calls") or [{key: sample[key] for key in ("request", "response")}]


def body(request: httpx.Request) -> object:
    kind = request.headers.get("content-type", "")
    if kind.startswith("multipart/form-data"):
        head = f"Content-Type: {kind}\r\n\r\n".encode()
        message = message_from_bytes(head + request.content, policy=policy.HTTP)
        assert isinstance(message, EmailMessage)
        fields: dict[str, object] = {}
        for part in message.iter_parts():
            assert isinstance(part, EmailMessage)
            name = str(part.get_param("name", header="content-disposition"))
            content = part.get_payload(decode=True)
            assert isinstance(content, bytes)
            file = part.get_filename()
            fields[name] = (
                [file, part.get_content_type(), content.decode()] if file else content.decode()
            )
        return fields
    if kind.startswith("application/json"):
        return json.loads(request.content)
    return request.content.decode() or None


def assert_documented(request: httpx.Request, documented: dict[str, Any]) -> None:
    assert request.method == documented["method"]
    assert str(request.url) == documented["url"]
    for name, expected in documented["headers"].items():
        actual = request.headers.get(name, "")
        if expected.endswith("*"):
            assert actual.startswith(expected[:-1]), name
        else:
            assert actual == expected, name
    assert body(request) == documented["body"]


async def transcribe(name: str, network: Script, audio: Audio = NOTE) -> str:
    async with network.client() as http:
        return await platform(FEATURE, name).connect(http).transcribe(audio)


def script(name: str, monkeypatch: pytest.MonkeyPatch, fault: str | None = None) -> Script:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    return Script(calls_of(sample), fault, PRIVATE)


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


@pytest.mark.parametrize("name", NAMES)
async def test_sends_exactly_the_documented_requests(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = script(name, monkeypatch)
    assert await transcribe(name, network) == WORDS
    documented = calls_of(load_sample(FEATURE, name))
    for request, call in zip(network.requests, documented, strict=True):
        # A token request is checked by the test of the sign-in itself.
        if call["request"]:
            assert_documented(request, call["request"])


@pytest.mark.parametrize("fault", [*FAULTS, "unreadable"])
@pytest.mark.parametrize("name", NAMES)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str, fault: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    network = script(name, monkeypatch, fault)
    with pytest.raises(PlatformError) as caught:
        await transcribe(name, network)
    # Google's sign-in is shared by all its platforms and has its own name.
    assert platform(FEATURE, name).PLATFORM.name.startswith(caught.value.platform)
    keys = private_settings(load_sample(FEATURE, name))
    assert_nothing_private(caught.value, [*keys, *PRIVATE], caplog.text)


@pytest.mark.parametrize("name", NAMES)
async def test_the_last_answer_must_have_the_expected_shape(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = script(name, monkeypatch)
    network.responses[-1] = {"status": 200, "body": [1]}
    with pytest.raises(PlatformError, match="unexpected_answer"):
        await transcribe(name, network)


@pytest.mark.parametrize("name", NAMES)
def test_every_platform_says_how_long_a_note_it_takes(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_settings(monkeypatch, load_sample(FEATURE, name))
    taken = platform(FEATURE, name).connect(httpx.AsyncClient()).max_seconds
    assert taken == (60 if name == "google" else 300)


@pytest.mark.parametrize(("status", "code"), [("error", "failed"), ("processing", "timeout")])
async def test_assemblyai_gives_up(status: str, code: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(assemblyai, "POLLS", 3)
    network = script("assemblyai", monkeypatch)
    answer = {"status": 200, "body": {"status": status, "error": "private detail"}}
    network.responses[2:] = [answer] * 3
    with pytest.raises(PlatformError) as caught:
        await transcribe("assemblyai", network)
    assert caught.value.code == code


async def test_assemblyai_waits_until_done_and_silence_has_no_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = script("assemblyai", monkeypatch)
    waiting = {"status": 200, "body": {"status": "queued", "text": None}}
    done = {"status": 200, "body": {"status": "completed", "text": None}}
    network.responses[2:] = [waiting, done]
    assert await transcribe("assemblyai", network) == ""


async def test_google_refuses_a_format_it_does_not_take(monkeypatch: pytest.MonkeyPatch) -> None:
    network = script("google", monkeypatch)
    with pytest.raises(Unusable):
        await transcribe("google", network, Audio(b"x", "audio/mp4"))
    assert network.requests == []


@pytest.mark.parametrize(
    ("kind", "encoding"), [("audio/webm", "WEBM_OPUS"), ("audio/ogg", "OGG_OPUS")]
)
async def test_google_names_the_encoding_and_no_result_is_no_words(
    kind: str, encoding: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = script("google", monkeypatch)
    network.responses[-1] = {"status": 200, "body": {}}
    assert await transcribe("google", network, Audio(b"x", kind)) == ""
    assert json.loads(network.requests[-1].content)["config"]["encoding"] == encoding


@pytest.mark.parametrize(
    ("name", "answer"),
    [("openai", {"text": None}), ("azure", {"combinedPhrases": [{"words": "no"}]})],
)
async def test_an_answer_without_text_is_not_taken_for_silence(
    name: str, answer: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    network = script(name, monkeypatch)
    network.responses[-1] = {"status": 200, "body": answer}
    with pytest.raises(PlatformError, match="unexpected_answer"):
        await transcribe(name, network)
