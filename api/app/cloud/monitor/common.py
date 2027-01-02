"""Shared pieces of the monitor base: the refusal the base raises, the reply shape and the
retention rule. Parts import these; this module imports nothing from the monitor package."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

# Rows one list or lookup reads at most, so a read cannot run without end.
LIST_LIMIT = 1000

# The kinds of refusal the base raises. Each part names every kind in its own cloud's words, in
# its NAMES table: kind -> (error name, HTTP status).
KINDS = ("missing", "exists", "invalid", "too_large", "limit", "denied", "too_much")


# Google's status names for the HTTP statuses the parts use, in JSON error bodies and over gRPC.
STATUS_NAMES = {
    400: "INVALID_ARGUMENT",
    403: "PERMISSION_DENIED",
    404: "NOT_FOUND",
    409: "ALREADY_EXISTS",
    413: "INVALID_ARGUMENT",
    429: "RESOURCE_EXHAUSTED",
    500: "INTERNAL",
    501: "UNIMPLEMENTED",
    503: "UNAVAILABLE",
}


class Problem(Exception):
    """A refusal raised by the base. The server turns it into the part's error for `kind`."""

    def __init__(self, kind: str, message: str) -> None:
        if kind not in KINDS:
            raise ValueError(f"unknown refusal kind: {kind}")
        super().__init__(kind, message)
        self.kind = kind
        self.message = message


@dataclass(frozen=True)
class Reply:
    """An answer that is not a plain 200 JSON object: another status, headers, or raw bytes."""

    status: int = 200
    # A JSON object, or bytes sent as they are. None sends an empty body.
    body: Any = None
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Stream:
    """An answer that keeps the connection open. The status and headers go out first; then the
    chunks are made one by one. The chunks run after the call's transaction has ended, so they
    open their own sessions. A failure inside them can no longer change the status."""

    status: int
    headers: dict[str, str]
    media_type: str
    chunks: AsyncIterator[bytes]


@dataclass(frozen=True)
class Rule:
    """How one cloud keeps points. The first rule whose `period_below` is larger than a point's
    period applies to it. Points older than `keep` are removed. With `coarsen_to` (seconds), points
    older than `coarsen_after` are first merged into periods of that length."""

    cloud: str
    period_below: int
    keep: timedelta
    coarsen_to: int = 0
    coarsen_after: timedelta = timedelta(0)
