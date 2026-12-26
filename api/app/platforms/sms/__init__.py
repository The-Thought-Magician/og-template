"""Sending SMS. A platform file has PLATFORM and `connect(http) -> Texter`."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Sms:
    to: str  # E.164, such as +15551234567. A platform that wants no plus sign removes it itself.
    text: str


class Texter(Protocol):
    async def send(self, sms: Sms) -> None:
        """Raises PlatformError when the platform did not accept the message."""
        ...
