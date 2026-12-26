"""SMTP is not an HTTP platform. Its fake server records every call, in order."""

import smtplib
import ssl
from email.message import EmailMessage

import httpx
import pytest
from samples import FAULTS, assert_nothing_private

from app.platforms import PlatformError
from app.platforms.email import Email, smtp

EMAIL = Email(
    sender="sender@example.com",
    to="reader@example.com",
    subject="Test subject",
    text="Test body",
)
PRIVATE = [EMAIL.sender, EMAIL.to, EMAIL.subject, EMAIL.text, "test-password"]


class FakeServer:
    def __init__(self, fault: str | None) -> None:
        self.fault = fault
        self.calls: list[tuple[object, ...]] = []

    def smtp_class(self) -> type:
        server = self

        class FakeSMTP:
            def __init__(self, host: str, port: int, timeout: float) -> None:
                server.calls.append(("connect", host, port, timeout))
                if server.fault == "timeout":
                    raise TimeoutError("timed out")
                if server.fault == "refused":
                    raise ConnectionRefusedError(111, "connection refused")

            def __enter__(self) -> "FakeSMTP":
                return self

            def __exit__(self, *_: object) -> None:
                return None

            def starttls(self, context: ssl.SSLContext) -> None:
                server.calls.append(("starttls", context.check_hostname, context.verify_mode))

            def login(self, user: str, password: str) -> None:
                server.calls.append(("login", user, password))

            def send_message(self, message: EmailMessage) -> None:
                if server.fault == "4xx":
                    raise smtplib.SMTPSenderRefused(451, b"try later", EMAIL.sender)
                if server.fault == "5xx":
                    raise smtplib.SMTPRecipientsRefused({EMAIL.to: (550, b"no such user")})
                server.calls.append(
                    (
                        "send",
                        message["From"],
                        message["To"],
                        message["Subject"],
                        message.get_content().strip(),
                    )
                )

        return FakeSMTP


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_USERNAME", "test-user")
    monkeypatch.setenv("SMTP_PASSWORD", "test-password")


async def test_starttls_with_a_verified_context_then_login_then_send(
    settings: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = FakeServer(None)
    monkeypatch.setattr(smtplib, "SMTP", server.smtp_class())
    async with httpx.AsyncClient() as http:
        await smtp.connect(http).send(EMAIL)
    assert server.calls == [
        ("connect", "smtp.example.com", 587, 10),
        ("starttls", True, ssl.CERT_REQUIRED),
        ("login", "test-user", "test-password"),
        ("send", EMAIL.sender, EMAIL.to, EMAIL.subject, EMAIL.text),
    ]


@pytest.mark.parametrize("fault", FAULTS)
async def test_failure_is_a_platform_error_with_nothing_private(
    fault: str,
    settings: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(smtplib, "SMTP", FakeServer(fault).smtp_class())
    with pytest.raises(PlatformError) as caught:
        async with httpx.AsyncClient() as http:
            await smtp.connect(http).send(EMAIL)
    assert caught.value.platform == "SMTP"
    assert_nothing_private(caught.value, PRIVATE, caplog.text)
