"""The common test every email platform must pass, driven by its sample in samples/email/."""

import importlib
import json
import smtplib
from collections.abc import Callable
from email import message_from_bytes
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

import app.platforms.email as email_package
from app.platforms import PlatformError
from app.platforms.email import Email, outbox

SAMPLES = Path(__file__).parent / "samples" / "email"
NAMES = sorted(
    path.stem
    for path in Path(email_package.__file__).parent.glob("*.py")
    if path.stem not in {"__init__", "outbox"}
)
FAULTS = ["4xx", "5xx", "timeout", "refused"]
EMAIL = Email(
    sender="sender@example.com",
    to="reader@example.com",
    subject="Test subject",
    text="Test body",
)
SECRET = "secret-test-key-7f3a"
OVERRIDES = {
    "mailgun_domain": "mail.example.com",
    "mailgun_region": "us",
    "smtp_host": "smtp.example.com",
    "smtp_port": "587",
    "aws_region": "us-east-1",
}


class Network:
    """Stands in for the internet. HTTP and SMTP both fail or answer the way `fault` says."""

    def __init__(self, fault: str | None, reply: dict[str, Any]) -> None:
        self.fault = fault
        self.reply = reply
        self.sent: list[dict[str, Any]] = []

    def http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self._answer))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        if self.fault == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if self.fault == "refused":
            raise httpx.ConnectError("connection refused", request=request)
        if self.fault == "4xx":
            return httpx.Response(400, json={"error": f"{EMAIL.to} {EMAIL.text} {SECRET}"})
        if self.fault == "5xx":
            return httpx.Response(500, json={"error": f"{EMAIL.to} {EMAIL.text} {SECRET}"})
        self.sent.append(_decode(request))
        return httpx.Response(200, json=self.reply)

    def smtp(self) -> type:
        network = self

        class FakeSMTP:
            def __init__(self, host: str, port: int, timeout: float) -> None:
                if network.fault == "timeout":
                    raise TimeoutError("timed out")
                if network.fault == "refused":
                    raise ConnectionRefusedError(111, "connection refused")

            def __enter__(self) -> "FakeSMTP":
                return self

            def __exit__(self, *_: object) -> None:
                return None

            def starttls(self, context: object) -> None:
                return None

            def login(self, user: str, password: str) -> None:
                return None

            def send_message(self, message: EmailMessage) -> None:
                if network.fault == "4xx":
                    raise smtplib.SMTPSenderRefused(451, b"try later", EMAIL.sender)
                if network.fault == "5xx":
                    raise smtplib.SMTPRecipientsRefused({EMAIL.to: (550, b"no such user")})
                network.sent.append(
                    {
                        "from": message["From"],
                        "to": message["To"],
                        "subject": message["Subject"],
                        "text": message.get_content(),
                    }
                )

        return FakeSMTP


def _decode(request: httpx.Request) -> dict[str, Any]:
    if request.headers["content-type"].startswith("application/x-www-form-urlencoded"):
        return {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
    loaded: dict[str, Any] = json.loads(request.content)
    return loaded


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch) -> Callable[[str, Network], None]:
    def install_for(name: str, network: Network) -> None:
        module = importlib.import_module(f"app.platforms.email.{name}")
        for field in module.Settings.model_fields:
            monkeypatch.setenv(field.upper(), OVERRIDES.get(field, SECRET))
        monkeypatch.setattr(smtplib, "SMTP", network.smtp())

    return install_for


async def deliver(name: str, network: Network) -> None:
    module = importlib.import_module(f"app.platforms.email.{name}")
    async with network.http() as http:
        await module.connect(http).send(EMAIL)


def sample(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((SAMPLES / f"{name}.json").read_text())
    return loaded


@pytest.mark.parametrize("name", NAMES)
async def test_sends_the_documented_request(
    name: str, install: Callable[[str, Network], None]
) -> None:
    documented = sample(name)
    network = Network(None, documented["response"])
    install(name, network)
    await deliver(name, network)
    assert network.sent == [documented["request"]]


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("name", NAMES)
async def test_failure_names_the_platform_and_nothing_private(
    name: str, fault: str, install: Callable[[str, Network], None]
) -> None:
    network = Network(fault, sample(name)["response"])
    install(name, network)
    with pytest.raises(PlatformError) as caught:
        await deliver(name, network)
    text = f"{caught.value} {caught.value!r}"
    module = importlib.import_module(f"app.platforms.email.{name}")
    platform = module.PLATFORM.name if module.PLATFORM else "SMTP"
    assert platform in text
    for private in (SECRET, EMAIL.sender, EMAIL.to, EMAIL.text):
        assert private not in text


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
