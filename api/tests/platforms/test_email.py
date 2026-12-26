"""The common test every outside email platform passes. Each one has a sample in samples/email/."""

from email import message_from_bytes
from pathlib import Path

import httpx
import pytest
from samples import FAULTS, check_failure, check_request, platform_names, sample_names

from app.platforms.email import Email, outbox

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
