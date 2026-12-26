"""Shipping log lines. A platform file has PLATFORM and `connect(http) -> Shipper`.

The lines are already cleaned of keys and personal data, see app/redact.py.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

SERVICE = "og-template"
Level = Literal["debug", "info", "warning", "error", "critical"]


@dataclass(frozen=True)
class Line:
    time: datetime
    level: Level
    logger: str
    message: str
    fields: dict[str, str] = field(default_factory=dict[str, str])

    @property
    def document(self) -> dict[str, str]:
        """The line as one flat object. A field cannot replace one of the fixed names."""
        fixed = {
            "message": self.message,
            "service": SERVICE,
            "level": self.level,
            "logger": self.logger,
        }
        return fixed | {name: value for name, value in self.fields.items() if name not in fixed}


class Shipper(Protocol):
    async def send(self, lines: Sequence[Line]) -> None:
        """Raises PlatformError when the platform did not take every line."""
        ...
