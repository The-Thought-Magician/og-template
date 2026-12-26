"""Sending email. A platform file has PLATFORM and `connect(http) -> Sender`."""

from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import parseaddr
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


def mailbox(sender: str, address: str, name: str) -> dict[str, str]:
    """Split "Name <a@b.c>" into the keys one platform uses. The name is left out when empty."""
    display, bare = parseaddr(sender)
    fields = {address: bare}
    if display:
        fields[name] = display
    return fields
