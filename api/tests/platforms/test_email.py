"""The common test every outside email platform passes. Each one has a sample in samples/email/."""

import json
from dataclasses import replace
from email import message_from_bytes
from pathlib import Path

import httpx
import pytest
from samples import FAULTS, check_failure, check_request, platform_names, sample_names

from app.platforms.email import Email, outbox, resend

FEATURE = "email"
EMAIL = Email(
    sender="sender@example.com",
    to="reader@example.com",
    subject="Test subject",
    text="Test body",
)
PRIVATE = [EMAIL.sender, EMAIL.to, EMAIL.subject, EMAIL.text]
NAMES = platform_names(FEATURE)


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


@pytest.mark.parametrize("name", NAMES)
async def test_sends_exactly_the_documented_request(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await check_request(FEATURE, name, EMAIL, PRIVATE, monkeypatch)


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("name", NAMES)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str, fault: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await check_failure(FEATURE, name, EMAIL, fault, PRIVATE, monkeypatch, caplog)


def written_files() -> list[Path]:
    return list(Path("outbox").glob("*.eml"))


async def test_outbox_writes_an_eml_file_in_the_outbox_folder() -> None:
    async with httpx.AsyncClient() as http:
        await outbox.connect(http).send(EMAIL)
    [path] = written_files()
    message = message_from_bytes(path.read_bytes())
    assert (message["From"], message["To"], message["Subject"]) == (
        EMAIL.sender,
        EMAIL.to,
        EMAIL.subject,
    )
    assert str(message.get_payload()).strip() == EMAIL.text


REPLY = replace(EMAIL, in_reply_to="<two@example.com>", references="<one@x> <two@example.com>")


async def test_outbox_writes_the_reply_headers() -> None:
    before = set(written_files())
    async with httpx.AsyncClient() as http:
        await outbox.connect(http).send(REPLY)
    [path] = set(written_files()) - before
    message = message_from_bytes(path.read_bytes())
    assert message["In-Reply-To"] == REPLY.in_reply_to
    assert message["References"] == REPLY.references


async def test_resend_sends_the_reply_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESEND_API_KEY", "test-key")
    bodies: list[dict[str, object]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "1"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        await resend.connect(http).send(REPLY)
    assert bodies[0]["headers"] == {
        "In-Reply-To": "<two@example.com>",
        "References": "<one@x> <two@example.com>",
    }
