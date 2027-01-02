"""Limits on one read: rows read, time, and the size of what is kept. A read over a limit raises
Problem("too_much"), which the part answers in its own words, and the transaction is undone."""

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from app.cloud.monitor.common import Problem

MAX_ROWS = 200_000
MAX_SECONDS = 10.0
MAX_BYTES = 32 * 1024 * 1024
# A page of results holds at most this many points or entries.
MAX_PAGE = 10_000


@dataclass
class Budget:
    rows: int = MAX_ROWS
    seconds: float = MAX_SECONDS
    size: int = MAX_BYTES
    # The clock is a parameter, so a test can make time pass without waiting.
    clock: Callable[[], float] = time.monotonic
    read: int = 0
    kept: int = 0
    started: float = field(default=0.0)

    def __post_init__(self) -> None:
        if not self.started:
            self.started = self.clock()

    def read_rows(self, count: int) -> None:
        self.read += count
        if self.read > self.rows:
            raise Problem(
                "too_much",
                "The query reads more rows than it may read. Narrow the time or the filter.",
            )
        self.check_time()

    def check_time(self) -> None:
        if self.clock() - self.started > self.seconds:
            raise Problem(
                "too_much", "The query runs longer than it may. Narrow the time or the filter."
            )

    def left(self) -> float:
        """Seconds still allowed, never below a tenth of a second."""
        return max(0.1, self.seconds - (self.clock() - self.started))

    def keep(self, size: int) -> None:
        self.kept += size
        if self.kept > self.size:
            raise Problem(
                "too_much", "The query keeps more data than it may. Narrow the time or the filter."
            )
