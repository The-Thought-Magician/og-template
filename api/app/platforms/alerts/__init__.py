"""Raising alerts. A platform file has PLATFORM and `connect(http) -> Alerter`.

A platform that can close an alert by its key also has `resolve`, which makes it a `Resolver`.
"""

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

Severity = Literal["critical", "error", "warning", "info"]


@dataclass(frozen=True)
class Alert:
    # The same key names the same problem, to group repeats and to resolve.
    key: str
    title: str
    # Never user data: it leaves the app.
    text: str
    severity: Severity = "error"

    @property
    def line(self) -> str:
        """Title and text as one message, for chats that have no fields for them."""
        return f"[{self.severity}] {self.title}\n{self.text}"


class Alerter(Protocol):
    async def raise_alert(self, alert: Alert) -> None:
        """Raises PlatformError when the platform did not accept the alert."""
        ...


@runtime_checkable
class Resolver(Protocol):
    async def resolve(self, key: str) -> None: ...
