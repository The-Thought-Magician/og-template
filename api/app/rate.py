"""Lets a key through a set number of times in any window of time. Counted in this server
process only: with several processes, each one lets through its own share."""

import time
from collections import deque

MINUTE = 60.0
HOUR = 3600.0


class Window:
    """At most `limit` times in any `seconds`, for each key. The times older than that are dropped,
    and a key with none left is forgotten."""

    def __init__(self, limit: int, seconds: float) -> None:
        self.limit = limit
        self.seconds = seconds
        self.times: dict[str, deque[float]] = {}

    def take(self, key: str) -> bool:
        now = time.monotonic()
        times = self.times.get(key, deque())
        while times and now - times[0] >= self.seconds:
            times.popleft()
        allowed = len(times) < self.limit
        if allowed:
            times.append(now)
        if times:
            self.times[key] = times
        else:
            self.times.pop(key, None)
        return allowed
