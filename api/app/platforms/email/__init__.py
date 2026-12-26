"""Sending email. A platform file has PLATFORM and `connect(http) -> Sender`."""

from dataclasses import dataclass
from email.message import EmailMessage
from typing import Protocol


@dataclass(frozen=True)
class Email:
    sender: str
    to: str
    subject: str
    text: str


class Sender(Protocol):
    async def send(self, email: Email) -> None:
        """Raises PlatformError when the platform did not accept the email."""
        ...


def to_message(email: Email) -> EmailMessage:
    message = EmailMessage()
    message["From"] = email.sender
    message["To"] = email.to
    message["Subject"] = email.subject
    message.set_content(email.text)
    return message
