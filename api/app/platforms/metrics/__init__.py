"""Sending measurements. A platform file has PLATFORM and `connect(http) -> Meter`.

A batch holds every series the process has, so a platform that replaces a group loses nothing.
Names and label names are plain lowercase words with underscores. A label never holds user data.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

SERVICE = "og-template"


@dataclass(frozen=True)
class Point:
    name: str
    kind: Literal["counter", "gauge"]
    # A gauge's value, or a counter's total since `started`.
    value: float
    # A counter's increase since the last batch, or a gauge's value.
    change: float
    time: datetime
    started: datetime
    labels: dict[str, str] = field(default_factory=dict[str, str])


class Meter(Protocol):
    async def send(self, points: Sequence[Point]) -> None:
        """Raises PlatformError when the platform did not take every point."""
        ...


def milliseconds(time: datetime) -> int:
    return int(time.timestamp() * 1000)


def exposition(points: Sequence[Point], *, timed: bool) -> str:
    """The Prometheus text format."""
    lines: list[str] = []
    for point in points:
        labels = ",".join(f'{name}="{_quoted(value)}"' for name, value in point.labels.items())
        stamp = f" {milliseconds(point.time)}" if timed else ""
        lines.append(f"{point.name}{{{labels}}} {point.value}{stamp}\n")
    return "".join(lines)


def _quoted(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
