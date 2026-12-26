"""Sending email. A platform file has PLATFORM and `connect(http) -> Sender`."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    text: str


class Sender(Protocol):
    async def send(self, email: Email) -> None:
        """Raises PlatformError when the platform did not accept the email."""
        ...
