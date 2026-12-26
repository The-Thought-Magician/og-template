"""Email checks the common test cannot make: a success that is a failure, names and regions."""

import importlib
import json
from collections.abc import Callable
from types import ModuleType
from typing import Any

import pytest
from samples import Network, assert_nothing_private, load_sample, use_settings

from app.platforms import PlatformError
from app.platforms.email import Email, mailbox

NAMED = Email(
    sender="Support Team <support@example.com>",
    to="reader@example.com",
    subject="Test subject",
    text="Test body",
)
PRIVATE = ["support@example.com", "reader@example.com", "Test subject", "Test body"]


def platform(name: str) -> ModuleType:
    return importlib.import_module(f"app.platforms.email.{name}")


def test_mailbox_splits_a_name_and_an_address() -> None:
    assert mailbox("Support <support@example.com>", "Email", "Name") == {
        "Email": "support@example.com",
        "Name": "Support",
    }


def test_mailbox_leaves_out_an_empty_name() -> None:
    assert mailbox("support@example.com", "address", "name") == {"address": "support@example.com"}


@pytest.mark.parametrize(
    ("name", "sent_name"),
    [
        ("mailjet", lambda body: body["Messages"][0]["From"]["Name"]),
        ("mailtrap", lambda body: body["from"]["name"]),
        ("mailersend", lambda body: body["from"]["name"]),
        ("zeptomail", lambda body: body["from"]["name"]),
        ("sendgrid", lambda body: body["from"]["name"]),
        ("brevo", lambda body: body["sender"]["name"]),
    ],
)
async def test_a_name_in_the_sender_is_sent_as_the_name(
    name: str, sent_name: Callable[[Any], str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample("email", name)
    use_settings(monkeypatch, sample)
    network = Network(sample, None, PRIVATE)
    async with network.client() as http:
        await platform(name).connect(http).send(NAMED)
    [request] = network.requests
    assert sent_name(json.loads(request.content)) == "Support Team"


@pytest.mark.parametrize(
    ("name", "response", "code"),
    [
        ("mailjet", {"Messages": [{"Status": "error"}]}, "message_status"),
        ("postmark", {"ErrorCode": 300, "Message": "Rejected"}, "error_code"),
        ("sparkpost", {"results": {"total_accepted_recipients": 0}}, "no_recipient"),
        ("smtp2go", {"data": {"failed": 1, "failures": ["refused"]}}, "send_failed"),
    ],
)
async def test_a_refusal_inside_a_success_status_is_a_platform_error(
    name: str, response: dict[str, Any], code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample("email", name)
    use_settings(monkeypatch, sample)
    sample["response"]["body"] = response
    network = Network(sample, None, PRIVATE)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await platform(name).connect(http).send(NAMED)
    assert caught.value.code == code
    assert caught.value.http_status == 200
    assert_nothing_private(caught.value, PRIVATE, "")


async def test_sparkpost_eu_region_uses_the_eu_host(monkeypatch: pytest.MonkeyPatch) -> None:
    sample = load_sample("email", "sparkpost")
    use_settings(monkeypatch, sample)
    monkeypatch.setenv("SPARKPOST_REGION", "eu")
    network = Network(sample, None, PRIVATE)
    async with network.client() as http:
        await platform("sparkpost").connect(http).send(NAMED)
    [request] = network.requests
    assert str(request.url) == "https://api.eu.sparkpost.com/api/v1/transmissions"


@pytest.mark.parametrize("name", ["mailjet", "postmark", "sparkpost"])
async def test_an_unreadable_answer_is_a_platform_error(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample("email", name)
    use_settings(monkeypatch, sample)
    network = Network(sample, "unreadable", PRIVATE)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await platform(name).connect(http).send(NAMED)
    assert (caught.value.code, caught.value.http_status) == ("unexpected_answer", 200)
    assert_nothing_private(caught.value, PRIVATE, "")


@pytest.mark.parametrize(
    ("name", "setting", "value", "host"),
    [
        ("sendgrid", "SENDGRID_REGION", "eu", "https://api.eu.sendgrid.com/v3/mail/send"),
        ("smtp2go", "SMTP2GO_REGION", "eu", "https://eu-api.smtp2go.com/v3/email/send"),
    ],
)
async def test_a_region_setting_picks_its_host(
    name: str, setting: str, value: str, host: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample("email", name)
    use_settings(monkeypatch, sample)
    monkeypatch.setenv(setting, value)
    network = Network(sample, None, PRIVATE)
    async with network.client() as http:
        await platform(name).connect(http).send(NAMED)
    [request] = network.requests
    assert str(request.url) == host
